# Publishing a SiL release

The release version is declared once, as `project.version` in
`python/pyproject.toml`. A release tag must be exactly `vMAJOR.MINOR.PATCH`
with no prefix, suffix, or leading zero component. The tag is the only event
that can publish artifacts; pull requests run the same builds and smoke tests
with publishing disabled.

## Prepare and publish

1. Bump `project.version` and add `docs/releases/v<VERSION>.md`. Copy the
   previous note and state the machine class, determinism boundary, Native ABI,
   Manifest, Step protocol, Recording, runner command line, schema-generation
   tool, and Python API compatibility. List changes to Manifest bytes, Manifest
   hashes, Run behavior, exit-code classification, and Recording bytes
   explicitly; write `none` when there is no change. Keep this version note
   readable in the repository and free of `@PLACEHOLDER@` tokens. The release
   workflow prepends the dynamic identity header from
   `docs/releases/template.md`.
2. Open a pull request. If it changes a release input (the `paths:` list of
   `.github/workflows/release.yml`), the release workflow builds the wheel
   and source distribution, copies the Linux native development prefix from the pinned
   bookworm Docker build stage, archives it, and builds the runtime image
   with the same toolchain. The clean-environment smoke runs on Ubuntu and
   in `debian:bookworm-slim`. The bookworm smoke uses `--check-symbols`
   (requires binutils `objdump`) to check every ELF file in the archive for
   numeric imports above `GLIBC_2.36` or `GLIBCXX_3.4.30`, then exercises the
   installed commands, Runs and diagnostics without the source checkout.
   Non-numeric ABI tags are left to the dynamic loader during the Run smoke.
   It also writes `install.sh` with the release version as its default
   (`tools/release.py stamp-installer`) and installs the new artifacts with
   it from a local mirror of the release layout.
3. After merge, create and push the matching annotated tag:

   ```sh
   git tag -a v<VERSION> -m "SiL <VERSION>" <commit>
   git push origin v<VERSION>
   ```

   Tag a commit on `main`. Before the approval, the `verify` job refuses the
   tag if its commit is not an ancestor of `main`, or if the `ci` run of the
   push to `main` did not succeed on it. Every `ci` job counts, and a pull
   request run of the same commit does not. A merge commit starts `ci` and
   the tag run together, so `verify` waits up to 30 minutes for `ci`; it
   fails if `ci` is still running then. Rerun the release after `ci` passes.

   GitHub runs the release workflow from the tagged revision. Thus the gate
   applies only to a tag on a revision that contains this gate. A tag on an
   older revision runs the older workflow, which does not have the gate. For
   such a tag, the approver of the `release` environment must check by hand
   that the commit is an ancestor of `main` and that its `ci` run on `main`
   is green, before the approval.

   Configure the `release` GitHub environment with required maintainer review.
   The publish job has only `contents: write` and `packages: write`; it checks
   that the tag, Python metadata, runner report, OCI version label, and release
   title all equal `<VERSION>` before it publishes anything.
4. After the job succeeds, download every release asset and verify it:

   ```sh
   sha256sum -c SHA256SUMS
   docker pull ghcr.io/stevie1704/sil@sha256:<digest>
   ```

   Use the digest, not only `ghcr.io/stevie1704/sil:<VERSION>`, in a
   deterministic CI Run. The release notes contain the exact digest and source
   revision used by the bundle.

## Recovery without replacement

Publishing is intentionally fail-closed. A malformed tag, a version mismatch,
an existing GitHub release, or an existing registry version tag stops before
the version can be replaced. Do not delete and recreate a released tag, image,
or GitHub release.

If a job fails after the image was pushed, keep that image digest and inspect
the failed release with `gh release view v<VERSION>`. If the GitHub release was
created with missing assets, upload only the missing files with
`gh release upload v<VERSION> <file> --clobber=false`, then rerun the checksum
and title checks. If the release was not created, rerun the publish job only
after confirming that the image digest is the one recorded by the workflow;
the job must refuse an existing version tag rather than rebuild over it. A
partial release is repaired by adding missing assets, never by overwriting a
published artifact.
