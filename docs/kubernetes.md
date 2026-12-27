# Kubernetes Jobs

[Documentation index](README.md) · [Container deployment](container.md)

This guide is the contract between a platform service and a SiL Run in a
Kubernetes Job. The platform service selects the inputs and starts the Job.
The Job fetches the inputs, runs `sil-run`, and uploads the outputs. SiL does
only the Run.

SiL has no storage client. It reads local files and writes local files. The
fetch and upload steps use a storage tool of your choice. The examples use
[rclone](https://rclone.org), which reads S3, S3-compatible stores, Azure Blob
Storage and HTTPS.

## Responsibilities

| Component | Does | Does not |
| --- | --- | --- |
| Platform service (can run in another cluster) | Finds the inputs in its catalog. Writes the input list with the SHA-256 of each file, the Manifest included. Starts the Job. Selects a completed attempt and publishes the accepted result. Decides about retries of a failed Run. | Mount files into the Job. A volume belongs to one cluster. |
| `fetch` init container | Copies each input from storage into `/workspace/in`. Checks each SHA-256. | Change an input. |
| `run` init container (SiL image, or an image derived from it) | Runs `sil-run` on local files. Writes the exit code to a file for Run outcomes (`0`, `1` or `2`). | Write to `/workspace/in`. |
| `upload` container | Writes the output digests, uploads the outputs of this attempt, and publishes its completion record last. | Write the accepted result. |

## Trust model

This guide assumes that the Participants are trusted code of the adopter,
for example the vECUs under test. The layout below stops an accidental write
to the inputs. It is not a sandbox. If Participants are not trusted, read
[Credentials](#credentials) and put the Run into a pod that has no storage
identity.

## Determinism

SiL gives bit-identical Recordings for the same artifacts on the same
machine class ([SUPPORT.md](../SUPPORT.md)):

- **Same artifacts:** the same `sil-run`, Participant binaries, Manifest bytes
  and dependency versions. The image digest pins `sil-run`, the dependencies
  and the Participants that you put into a derived image. The input SHA-256
  values pin the fetched files.
- **Same machine class:** the same OS, CPU architecture and libc. Pin the
  platform digest of the image, not the index digest
  ([Container deployment](container.md)), and select nodes with
  `kubernetes.io/arch`.

Wall-clock limits are not deterministic. A Participant that misses
`--participant-timeout-ms` on a busy node can pass on another node
([Resources](#resources)).

## Workspace contract

All containers share one `emptyDir` volume. Each container mounts only the
parts that it needs:

| Path | Written by | Mounted in `run` | Content |
| --- | --- | --- | --- |
| `/workspace/in/manifest.json` | `fetch` | Read-only | The Manifest, byte for byte. Its hash is the SHA-256 of these bytes. |
| `/workspace/in/…` | `fetch` | Read-only | Recordings, FMU archives, Native libraries, participant files |
| `/workspace/out/out.mcap` | `run` | Read-write | The Recording, if opened |
| `/workspace/out/out.mcap.provenance.json` | `run` | Read-write | The [provenance side-car](provenance.md), if the Manifest loaded |
| `/workspace/out/out.mcap.failure.json` | `run` | Read-write | The [failure report](failure-report.md), only after exit `1` or `2` |
| `/workspace/out/exit-code` | `run` | Read-write | The exit code of `sil-run` |
| `/workspace/out/SHA256SUMS` | `upload` | Not mounted | The SHA-256 of each `out.mcap*` file |

Rules for the platform service:

- The Manifest is always one entry of the input list, at `manifest.json`.
- Use paths relative to the Manifest directory, for example `lead.mcap`. A
  relative path resolves against the Manifest directory, so the same Manifest
  runs in the Job and on a workstation.
- Give the SHA-256 of each Replay Recording as `recording_hash` in the
  Manifest. The kernel checks it when the Run starts, also with
  `--provenance-mode external`.
- Put Process executables and Native libraries that are built for the node
  into an image that you derive from the SiL image
  ([Container deployment](container.md)). A fetched file has no execute bit,
  and the image digest then pins these artifacts.
- For a fetched Python script at `/workspace/in/adapter.py`, set the Process
  participant's Manifest `command` to `["python3", "./adapter.py"]`. The
  slash tells `sil-run` to resolve the existing script beside
  `/workspace/in/manifest.json`. A bare `adapter.py` is passed as written,
  so Python looks for it in the Participant's own working directory. See the
  [Process command path rules](step-protocol.md#command-path-decision).
- A Replay participant reads only SiL Recordings (`sil_pod` encoding). Cut a
  window with `sil recording window` ([Replay](replay.md)) before the Run.
  Convert other logs before the Run.

## Input list

The platform service writes one line for each input: the SHA-256, the path
below `/workspace/in`, and the rclone source.

```text
5d0e…a4  manifest.json    s3:runs/exec-0001/manifest.json
3f2a…e1  lead.mcap        s3:lake/raw/2026/11/drive-0815.mcap
9b1c…07  EgoMotion.fmu    az:fmus/acc/EgoMotion-1.4.fmu
```

The service gives the list to the Job in a ConfigMap. A path must be relative
and must not contain `..`.

## Result layout

Each attempt of the Job uploads below its own pod UID. The `upload` container
publishes its own `completion.json` last. The platform service publishes
the shared `result.json`:

```text
s3:results/exec-0001/
  attempts/<pod-uid>/out.mcap                  (if opened)
  attempts/<pod-uid>/out.mcap.provenance.json  (if the Manifest loaded)
  attempts/<pod-uid>/out.mcap.failure.json     (after exit 1 or 2)
  attempts/<pod-uid>/exit-code
  attempts/<pod-uid>/SHA256SUMS
  attempts/<pod-uid>/completion.json
  result.json
```

Both records use the same format:

```json
{"sil_job_result": 1, "attempt": "<pod-uid>", "exit_code": 0,
 "sha256sums_sha256": "<SHA-256 of attempts/<pod-uid>/SHA256SUMS>"}
```

The platform service verifies each attempt before accepting it.

1. Check that the UID in `completion.json` matches the attempt path and
   that `exit_code` matches `exit-code`. Accept only `0`, `1` or `2`.
2. Require the Recording and provenance side-car for exit `0`. For exit
   `1` or `2`, require the failure report. Reject empty required files.
   A failed Run can also leave a partial Recording or a side-car.
3. Check the digest of `SHA256SUMS` against `sha256sums_sha256`. Require
   exactly one complete checksum line for each required file and every other
   `out.mcap*` file in the attempt. Reject any other paths and verify each
   file digest.
   `sha256sum -c` alone can pass a truncated list that ends on a line boundary.

The service copies one verified attempt's `completion.json` into `result.json`
using the store's atomic create-if-absent operation, such as S3
`PutObject` with `If-None-Match: *`. If another service worker already created
the result, use the stored record. After an uncertain write, read the
result and retry the conditional create if it is still absent. Give the Job
write access only below `attempts/` and reserve writes to `result.json` for
the service.

Consumers treat only `result.json` as completion. After all pods have
stopped and the service has accepted a result or closed the execution as
an infrastructure failure, the service can delete unselected or incomplete
attempts. Keep the accepted attempt's files for as long as its result is
retained.

## Example Job

The example uses three containers in sequence. `run` is an init container, so
`upload` starts only after the Run ends with exit `0`, `1` or `2`. For these
statuses, `run` writes the exit code and exits `0`, so a failed Run still
uploads its failure report. Any other runner status, such as a shell status
from SIGKILL, fails the init container with exit `70` before publication.

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: sil-run-exec-0001
spec:
  backoffLimit: 2
  podFailurePolicy:
    rules:
      # A Run result. The service decides about a new Run.
      - action: FailJob
        onExitCodes:
          containerName: upload
          operator: In
          values: [1, 2]
      # The node went away. Retry without a count.
      - action: Ignore
        onPodConditions:
          - type: DisruptionTarget
  template:
    metadata:
      annotations:
        # IRSA: give no credentials to the Run (see Credentials).
        eks.amazonaws.com/skip-containers: run
    spec:
      restartPolicy: Never
      serviceAccountName: sil-job        # storage identity for fetch and upload
      nodeSelector:
        kubernetes.io/arch: amd64        # agrees with the platform digest of the image
      securityContext:
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        runAsNonRoot: true
        seccompProfile:
          type: RuntimeDefault
      volumes:
        - name: workspace
          emptyDir:
            sizeLimit: 20Gi
        - name: request
          configMap:
            name: sil-run-exec-0001      # inputs.txt
      initContainers:
        - name: fetch
          image: rclone/rclone@sha256:<digest>
          envFrom:
            - configMapRef:
                name: sil-storage        # rclone remotes, see below
          command: ["/bin/sh", "-c"]
          args:
            - |
              set -eu
              mkdir -p /workspace/in /workspace/out
              while read -r sha path source || [ -n "$sha" ]; do
                case "$path" in /*|*..*) echo "bad path: $path" >&2; exit 64;; esac
                rclone copyto "$source" "/workspace/in/$path"
                echo "$sha  /workspace/in/$path" | sha256sum -c -
              done < /request/inputs.txt
              test -f /workspace/in/manifest.json
          volumeMounts:
            - {name: workspace, mountPath: /workspace}
            - {name: request, mountPath: /request, readOnly: true}
        - name: run
          image: ghcr.io/stevie1704/sil@sha256:<amd64-platform-digest>
          command: ["/bin/sh", "-c"]
          args:
            - |
              code=0
              sil-run /workspace/in/manifest.json \
                -o /workspace/out/out.mcap \
                --provenance-mode external \
                --participant-timeout-ms 60000 || code=$?
              case "$code" in
                0|1|2) printf '%s\n' "$code" > /workspace/out/exit-code ;;
                *) echo "unexpected sil-run exit status: $code" >&2; exit 70 ;;
              esac
          resources:
            requests: {cpu: "2", memory: 4Gi, ephemeral-storage: 20Gi}
            limits: {memory: 4Gi}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: [ALL]
          volumeMounts:
            - {name: workspace, mountPath: /workspace/in, subPath: in, readOnly: true}
            - {name: workspace, mountPath: /workspace/out, subPath: out}
      containers:
        - name: upload
          image: rclone/rclone@sha256:<digest>
          envFrom:
            - configMapRef:
                name: sil-storage
          env:
            - name: RESULT
              value: s3:results/exec-0001
            - name: POD_UID
              valueFrom:
                fieldRef:
                  fieldPath: metadata.uid
          command: ["/bin/sh", "-c"]
          args:
            - |
              # Every failure of this script exits 70, so that the Job
              # never reads an upload failure as a Run result (1 or 2).
              fail() { echo "upload failed: $1" >&2; exit 70; }
              cd /workspace/out || fail "workspace"
              code=$(cat exit-code) || fail "no exit code"
              case "$code" in
                0) test -s out.mcap && test -s out.mcap.provenance.json ||
                     fail "missing Run outputs" ;;
                1|2) test -s out.mcap.failure.json || fail "missing failure report" ;;
                *) fail "invalid exit code: $code" ;;
              esac
              sha256sum ./out.mcap* > SHA256SUMS || fail "checksums"
              # BusyBox can report success after a short write on a full volume.
              for file in ./out.mcap*; do
                read -r digest path || fail "incomplete checksums"
                [ "${#digest}" -eq 64 ] && [ "$path" = "$file" ] ||
                  fail "bad checksum for $file"
              done < SHA256SUMS || fail "read checksums"
              attempt="$RESULT/attempts/$POD_UID"
              rclone copy . "$attempt" --include '/out.mcap*' \
                --include '/exit-code' --include '/SHA256SUMS' || fail "outputs"
              sums=$(sha256sum SHA256SUMS) || fail "checksum digest"
              printf '{"sil_job_result": 1, "attempt": "%s", "exit_code": %s, "sha256sums_sha256": "%s"}\n' \
                "$POD_UID" "$code" "${sums%% *}" > /tmp/completion.json || fail "record"
              rclone copyto /tmp/completion.json "$attempt/completion.json" || fail "record"
              exit "$code"
          volumeMounts:
            - {name: workspace, mountPath: /workspace/out, subPath: out}
```

The rclone remotes come from environment variables. With `env_auth`, rclone
uses the workload identity of the pod. The Job needs no storage secret:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: sil-storage
data:
  RCLONE_CONFIG_S3_TYPE: s3
  RCLONE_CONFIG_S3_PROVIDER: AWS           # or Minio, Ceph, ...; add RCLONE_CONFIG_S3_ENDPOINT
  RCLONE_CONFIG_S3_ENV_AUTH: "true"
  RCLONE_CONFIG_AZ_TYPE: azureblob
  RCLONE_CONFIG_AZ_ACCOUNT: simstore
  RCLONE_CONFIG_AZ_ENV_AUTH: "true"
```

## Credentials

`serviceAccountName` applies to the whole pod. Not giving the `run` container
the rclone configuration does not keep credentials away from it. What
reaches the `run` container depends on the provider:

| Provider identity | How the credential reaches a container | Keep it away from `run` |
| --- | --- | --- |
| EKS IAM roles for service accounts (IRSA) | A webhook injects a token file and environment variables into each container. | The pod annotation `eks.amazonaws.com/skip-containers: run`, a comma-separated list (example above). |
| Azure Workload Identity | A webhook adds a token file to each container of a pod with the label `azure.workload.identity/use: "true"`. | The pod annotation `azure.workload.identity/skip-containers: run` (a semicolon-separated list). |
| EKS Pod Identity | An agent on the node serves credentials, with a token that is injected into the containers. The network of the pod is shared by all its containers. | Not possible for one container. Use a separate pod for the Run. |
| Node or instance identity | Every container on the node can read it. | Do not give the node access to the stores. |

Verify the result on your cluster: start a pod and look in the `run`
container for the token file and the `AWS_*` or `AZURE_*` variables.

If the provider cannot keep credentials away from one container, and the
Participants are not trusted, split the Job. A first pod fetches into a
volume that the cluster shares, the Run pod has no storage identity, and a
last pod uploads. That needs a volume that more than one pod can mount, for
example a `ReadWriteMany` volume.

## Network

`sil-run` does no network I/O. A NetworkPolicy applies to the whole pod, so
the pod needs egress to the stores for `fetch` and `upload`. A Participant
can use the network of the pod. If that is not permitted, use the split Job
from [Credentials](#credentials) with a deny-all egress policy on the Run pod.

## Outcome and retries

The service reads the accepted Run outcome from `result.json`. Kubernetes
reports Job status from pod exits. With overlapping pods or a pod that dies
after uploading its completion record, Job status can differ from the
accepted result. Reconcile available completion records even when the Job
fails. If the Job is terminal and all its pods have stopped, close the
execution as an infrastructure failure only if no valid result can be
accepted.

| Attempt outcome | Meaning | Kubernetes behavior |
| --- | --- | --- |
| `exit_code: 0` | The Run passed. | `upload` exits `0` after publication. |
| `exit_code: 1` | The Run failed. Read `category` in `out.mcap.failure.json`. | `upload` exits `1`; `PodFailurePolicy` fails the Job. |
| `exit_code: 2` | Manifest error. No Participant was stepped. | `upload` exits `2`; `PodFailurePolicy` fails the Job. |
| No completion record | Fetch or upload failed, or the pod was killed before publication. A wrong input SHA-256 or a bad input path also fails `fetch`. | Kubernetes retries up to the backoff limit. Disrupted pods are ignored by the failure policy. |

Once `upload` reports exit `1` or `2`, the policy stops Kubernetes retries.
The service decides whether to retry the accepted Run using the `category`
of the [failure report](failure-report.md):

| `category` | Same inputs give the same result? | Service action |
| --- | --- | --- |
| `participant`, `protocol`, `guard`, `manifest` | Yes | Report the failure. Do not retry. |
| `exit`, `spawn` | Usually. A signal from outside the Run, such as the out-of-memory killer, is not. | Read `message` and `signal`. Retry only for an outside cause. |
| `timeout` | No. It depends on wall-clock time and the load of the node. | Retry once. If it repeats, increase the timeout or the CPU. |
| `interrupted` | No. `sil-run` received a termination signal. | Retry. |
| `run` | Not always. A full subscriber route is deterministic; a failed system call is not. | Read `message`. Retry only for a system call failure. |

For a retry, start a new Job with a new result prefix.

## Provenance

`sil-run` prints the Manifest hash on success. An invalid Manifest such as
`{}` fails to load. In that case, `sil-run` exits `2` and writes only the
failure report. The service still has the Manifest hash from the input list.

With `--provenance-mode external`, SiL hashes no artifact and no output; the
side-car shows `omitted`. The platform service owns artifact identity
([platform responsibility](provenance.md#platform-responsibility-in-external-mode)).
It binds these values to its execution record:

- the SHA-256 of each input, the Manifest included, from the input list;
- the platform digest of the Run image;
- if the Run wrote a side-car, its `manifest_hash`, which must equal the
  SHA-256 of `manifest.json`;
- `result.json`, and through it `SHA256SUMS`.

The `run` container mounts the inputs read-only, so the bytes that the Run
used are the bytes that `fetch` checked. Use the default `full` mode if SiL
must hash the artifacts itself.

## Resources

- **CPU.** `--participant-timeout-ms` is a wall-clock limit. A CPU limit
  throttles a container when it uses its limit, also when the request equals
  the limit, and a throttled Participant can miss its deadline. Use one of
  these:
  - No CPU limit, as in the example. The Run can use free CPU of the node.
  - Guaranteed QoS with whole CPUs and the `static` CPU manager policy of the
    kubelet, which gives the Run dedicated cores. Guaranteed QoS needs
    requests equal to limits for CPU and memory in every container of the
    pod, the init containers included.
- **Disk.** The `emptyDir` is part of the ephemeral storage of the pod. Set the
  `ephemeral-storage` request to the `sizeLimit`, so the scheduler places
  the pod on a node with that space. Size both for the inputs, the unpacked
  FMU archives and the Recording. Recording size grows with the Duration and
  the recorded Channels.
- **Downloads.** Every Job downloads its inputs again. If many Jobs use the
  same large files, put a cache in front of the store, or cut the needed
  windows before the Jobs.
