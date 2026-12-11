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
| Platform service (can run in another cluster) | Finds the inputs in its catalog. Writes the Manifest and the input list with the SHA-256 of each file. Starts the Job. Reads the outcome from the result store. | Mount files into the Job. A volume belongs to one cluster. |
| `fetch` init container | Copies each input from storage into `/workspace`. Checks each SHA-256. | Change an input. |
| `run` init container (SiL image) | Runs `sil-run` on local files. Writes the exit code to a file. | Use the network, or hold storage credentials. |
| `upload` container | Writes the output digests, uploads the outputs, and exits with the exit code of the Run. | Overwrite an existing result. |

The Run is the same Run as on a workstation. The same Manifest and the same
input bytes give byte-identical Recordings
([Run contract](running.md#run-contract)).

## Workspace contract

All containers share one `emptyDir` volume at `/workspace`:

| Path | Written by | Content |
| --- | --- | --- |
| `/workspace/manifest.json` | `fetch` | The Manifest, copied byte for byte. Its hash is the SHA-256 of these bytes. |
| `/workspace/in/` | `fetch` | The inputs: Recordings, FMU archives, Native libraries, participant files |
| `/workspace/out/out.mcap` | `run` | The Recording |
| `/workspace/out/out.mcap.provenance.json` | `run` | The [provenance side-car](provenance.md) |
| `/workspace/out/out.mcap.failure.json` | `run` | The [failure report](failure-report.md), only after exit `1` or `2` |
| `/workspace/out/exit-code` | `run` | The exit code of `sil-run` |
| `/workspace/out/SHA256SUMS` | `upload` | The SHA-256 of each output file |

Rules for the platform service:

- Use paths relative to the Manifest directory, for example
  `in/lead.mcap`. A relative path resolves against the Manifest directory, so
  the same Manifest runs in the Job and on a workstation.
- Give the SHA-256 of each Replay Recording as `recording_hash` in the
  Manifest. The kernel always checks it, also with
  `--provenance-mode external`.
- Build Native libraries and Process executables for the architecture of
  the node, or put them into an image that you derive from the SiL image
  ([Container deployment](container.md)).
- A Replay participant reads only SiL Recordings (`sil_pod` encoding). Cut a
  window with `sil recording window` ([Replay](replay.md)) before the Run.
  Convert other logs before the Run.

## Input list

The platform service writes one line for each input: the SHA-256, the path
below `/workspace`, and the rclone source.

```text
3f2a…e1  in/lead.mcap      s3:lake/raw/2026/11/drive-0815.mcap
9b1c…07  in/EgoMotion.fmu  az:fmus/acc/EgoMotion-1.4.fmu
```

The service puts the input list and the Manifest into a ConfigMap. A
ConfigMap holds at most 1 MiB. For a larger Manifest, give the Manifest as one
more input.

## Example Job

The example uses three containers in sequence. `run` is an init container, so
`upload` starts only after the Run ends. `run` always exits `0` and writes
the Run exit code to a file. So a failed Run still uploads its failure report.
The `upload` container then exits with the exit code of the Run, and the Job
status shows the outcome.

```yaml
apiVersion: batch/v1
kind: Job
metadata:
  name: sil-run-exec-0001
spec:
  backoffLimit: 2
  podFailurePolicy:
    rules:
      # A Run result. The same Run gives the same result, so do not retry.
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
    spec:
      restartPolicy: Never
      serviceAccountName: sil-job        # workload identity for fetch and upload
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
            name: sil-run-exec-0001      # manifest.json and inputs.txt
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
              cp /request/manifest.json /workspace/manifest.json
              while read -r sha path source; do
                rclone copyto "$source" "/workspace/$path"
                echo "$sha  /workspace/$path" | sha256sum -c -
                chmod a-w "/workspace/$path"
              done < /request/inputs.txt
          volumeMounts:
            - {name: workspace, mountPath: /workspace}
            - {name: request, mountPath: /request, readOnly: true}
        - name: run
          image: ghcr.io/stevie1704/sil@sha256:<amd64-platform-digest>
          command: ["/bin/sh", "-c"]
          args:
            - |
              sil-run /workspace/manifest.json \
                -o /workspace/out/out.mcap \
                --provenance-mode external \
                --participant-timeout-ms 60000
              echo $? > /workspace/out/exit-code
          resources:
            requests: {cpu: "2", memory: 4Gi, ephemeral-storage: 1Gi}
            limits: {cpu: "2", memory: 4Gi}
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: [ALL]
          volumeMounts:
            - {name: workspace, mountPath: /workspace}
      containers:
        - name: upload
          image: rclone/rclone@sha256:<digest>
          envFrom:
            - configMapRef:
                name: sil-storage
          env:
            - name: RESULT
              value: s3:results/exec-0001
          command: ["/bin/sh", "-c"]
          args:
            - |
              cd /workspace/out
              sha256sum $(ls | grep -v -x -e SHA256SUMS -e exit-code) > SHA256SUMS
              rclone copy --immutable /workspace/out "$RESULT" || exit 70
              exit "$(cat exit-code)"
          volumeMounts:
            - {name: workspace, mountPath: /workspace}
```

The rclone remotes come from environment variables. With `env_auth`, rclone
uses the workload identity of the pod (EKS IRSA or Pod Identity, Azure
Workload Identity). The Job needs no storage secret:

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

## Outcome

The platform service reads the outcome from the result store:

| Job status | `exit-code` | Meaning | Retry |
| --- | --- | --- | --- |
| Complete | `0` | The Run passed. | No |
| Failed (`PodFailurePolicy`) | `1` | The Run or a Test participant failed. Read `out.mcap.failure.json`. | No. The same inputs give the same result. |
| Failed (`PodFailurePolicy`) | `2` | Manifest error. No Participant was stepped. Read `out.mcap.failure.json`. | No. Correct the Manifest or the inputs. |
| Failed (`BackoffLimitExceeded`) | Not uploaded | Fetch or upload failed (exit `70`), or the pod was killed. | Kubernetes retried up to `backoffLimit`. |

`sil-run` writes the Manifest hash to its log. The side-car also holds it as
`manifest_hash`.

## Determinism and provenance

- **Network.** `sil-run` does no network I/O. A NetworkPolicy applies to the
  whole pod, so the pod needs egress to the stores for `fetch` and `upload`.
  Do not give the `run` container storage credentials.
- **Architecture.** Pin the platform digest of the image, not the index
  digest. Select nodes of the same architecture with `kubernetes.io/arch`.
  See [Container deployment](container.md) and [SUPPORT.md](../SUPPORT.md).
- **Provenance.** With `--provenance-mode external`, SiL hashes no artifact
  and no output; the side-car shows `omitted`. The platform service owns
  artifact identity: it binds the input SHA-256 values, the image digest, the
  Manifest hash and `SHA256SUMS` to its execution record
  ([platform responsibility](provenance.md#platform-responsibility-in-external-mode)).
  Use the default `full` mode if SiL must hash them.
- **Inputs do not change.** `fetch` makes each input read-only. `sil-run` also
  refuses an output path that is a Replay input.
- **Results do not change.** `rclone copy --immutable` refuses to change an
  existing object. Use one result prefix for each execution.

## Resources

- `--participant-timeout-ms` is a wall-clock limit. A CPU limit throttles the
  container, and a throttled Participant can miss its deadline. Then the Run
  fails with `timeout` in the failure report. Set CPU requests equal to
  limits, and give the timeout a margin for the slowest node.
- `ephemeral-storage` and the `emptyDir` `sizeLimit` must hold the inputs,
  the unpacked FMU archives, and the Recording. Recording size grows with
  the Duration and the recorded Channels.
- Every Job downloads its inputs again. If many Jobs use the same large
  files, put a cache in front of the store, or cut the needed windows before
  the Jobs.
