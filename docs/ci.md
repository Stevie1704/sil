# Run regression bundles in CI

[Documentation index](README.md) · [Regression bundles](regression-bundles.md) ·
[Container deployment](container.md)

This page shows one GitHub Actions job that runs a sealed
[regression matrix](regression-bundles.md#regression-matrix) in the pinned
SiL runtime image. The job:

1. pulls the runtime image by its platform digest;
2. builds the example targets against the glibc of that image;
3. prepares and seals the `library` and `fmu-replay` example bundles in the
   image, at their final path;
4. runs `sil bundle matrix` offline in the image;
5. keeps `junit.xml`, `summary.json` and the case logs, also when the
   matrix fails.

For a C/vECU or your own native library, prepare the bundle as in
[First Run](first-run.md#seal-a-bundle), at its final path in the image.

The host runner needs Docker only. It needs no SiL installation, no Python
and no SiL source checkout.

## The job

Copy [`examples/ci/sil-ci.sh`](../examples/ci/sil-ci.sh) to `ci/sil-ci.sh`
in your repository and make it executable. Then add this job as
`.github/workflows/sil-regression.yml`. The same file is
[`examples/ci/github-actions.yml`](../examples/ci/github-actions.yml).

```yaml
name: sil-regression

on:
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  regression:
    runs-on: ubuntu-26.04
    timeout-minutes: 30
    env:
      # SiL 0.4.0, linux/amd64 platform digest. Not the index digest.
      SIL_IMAGE: ghcr.io/stevie1704/sil@sha256:2235c51e8b7ee95cf230234b9992bebc48a74734be6c82377a8550badc81443c
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0

      - name: Pull the pinned runtime image
        run: docker pull "$SIL_IMAGE"

      - name: Build, prepare and seal the bundles in the image
        run: ci/sil-ci.sh prepare "$SIL_IMAGE" "$RUNNER_TEMP/bundles"

      - name: Run the regression matrix
        run: ci/sil-ci.sh matrix "$SIL_IMAGE" "$RUNNER_TEMP/bundles/cases.json" matrix

      - name: Keep the matrix results
        if: always()
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: sil-matrix
          path: |
            matrix/junit.xml
            matrix/summary.json
            matrix/logs/
```

`sil-ci.sh` has two commands:

| Command | What it does |
| --- | --- |
| `prepare IMAGE BUNDLES` | Exports the examples with `sil examples --dir`, builds the two targets, runs `examples/bundle/prepare.py` and `sil bundle seal` in `IMAGE`, and writes `BUNDLES/cases.json` with the lock digests that `seal` printed. |
| `matrix IMAGE CASES OUT` | Runs `sil bundle matrix CASES -o OUT --jobs <CPUs>` in `IMAGE` with `--network none`, as the host user and group. `CASES` must be in `BUNDLES`. |

To run your own bundles, replace the example targets and the
`prepare.py` calls in `sil-ci.sh` with your own preparation. Keep the rules
below.

## Pin the platform digest

Pin the image with the digest of one platform, `linux/amd64` for an x86-64
runner. Two sources give this digest for each release:

- the "Runtime image" table in the release notes;
- `image_platforms` in `sil-release-<VERSION>.json`.

Do not pin the version tag or the OCI index digest. Both select the platform
of the host, so a different machine class can run the job without an error.
Recordings are bit-identical only in one machine class
([container deployment](container.md#run-one-manifest-in-a-linux-container)).

## Seal at the final bundle path

An authored Manifest names its Recordings, FMU archives and libraries by
absolute path. Thus, a bundle that moves after `seal` is refused (exit 2).
`sil-ci.sh` mounts `BUNDLES` at `/bundles` for preparation, for `seal` and
for the matrix. Do not prepare a bundle in `$GITHUB_WORKSPACE` and run it at
another path.

Seal in the pinned image, not on the runner. Then the lock records the
interpreter, the Python modules and the runner of the image
([what the seal closes](regression-bundles.md#what-the-seal-closes-and-what-it-does-not)).
The matrix mounts the bundles read-only.

## Build targets against the image's glibc

The runtime image is Debian bookworm (glibc 2.36). An `ubuntu-26.04` runner
has a newer glibc. A library built on the runner can need symbol versions
that the image does not have, and then it does not load in the Run.

The runtime image contains no compiler, and a bundle refuses a reachable
compiler. Thus, `sil-ci.sh` builds the targets in a separate, temporary
container of the same image, with `gcc` added. The targets then link against
the glibc that loads them in the Run. A target that you get from a supplier
must also be built for bookworm or an older glibc.

## Keep the lock digest outside the bundle

The lock `bundle.lock.json` is in the bundle. A person who changes the bundle
can seal it again. `expect_lock` in the case list holds the digest that
`seal` printed, so the matrix refuses a bundle that was changed and sealed
again.

The example prepares, seals and runs in one job, so the case list only
detects a change between `seal` and the matrix. To detect a change between
jobs, seal once and keep `cases.json` with its digests under version
control. Keep the sealed bundles at the same path.

## Exit codes

The `matrix` step returns the exit code of `sil bundle matrix` unchanged:

| Exit | Meaning | Job result |
| --- | --- | --- |
| `0` | Every required case passed. | pass |
| `1` | A required case did not pass. | fail |
| `2` | The case list or the output directory was refused. | fail |
| `130` | The matrix was interrupted, for example when the job was cancelled. | fail |

A case with `"required": false` is reported in `junit.xml`, but it does not
change the exit code.

## Parallel cases

`--jobs` sets how many cases run at the same time. `sil-ci.sh` gives the
number of CPUs of the runner. Each case is a separate `sil bundle run` with
its own guard `timeout_s`. The case order and `--jobs` do not change the
Recording of a case.

## JUnit mapping

`junit.xml` has one `testcase` for each case, in the order of the case list:

| Matrix status | JUnit element |
| --- | --- |
| `pass` | none |
| `behavioral-failure`, `determinism-violation` | `failure` |
| `manifest-error`, `timeout` | `error` |
| `skipped` | `skipped` |

The message of a case that is not required ends with `(optional case)`.
`summary.json` and `logs/<case>.log` give the cause. Most CI systems show
`junit.xml` directly. The example keeps it as a job artifact.

## How this repository tests the example

`.github/workflows/adopter-ci-example.yml` builds the runtime image from the
checkout and runs `sil-ci.sh` with it. It adds one case with a wrong
`expect_lock` and `"required": false`. The workflow then checks that the
matrix exits 0 and that `junit.xml` reports two passing cases and an error
for that case.
