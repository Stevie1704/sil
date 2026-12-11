#!/usr/bin/env bash
# Prepare, seal and run the example regression bundles in a pinned SiL
# runtime image (docs/ci.md). The host needs Docker only.
#
#   sil-ci.sh prepare IMAGE BUNDLES
#       Build the example targets against the glibc of IMAGE, prepare the
#       `library` and `fmu-replay` bundles in IMAGE, seal them there and
#       write BUNDLES/cases.json with the lock digests that seal printed.
#   sil-ci.sh matrix IMAGE CASES OUT
#       Run `sil bundle matrix CASES -o OUT --jobs <CPUs>` in IMAGE, offline,
#       as the host user. CASES must be in BUNDLES, as prepare writes it.
#
# Both steps mount BUNDLES at /bundles. A sealed bundle that the Run finds
# at another path is refused (exit 2).
set -euo pipefail

MOUNT=/bundles
BUNDLES_TO_RUN=(library fmu-replay)
CASE_TIMEOUT_S=300

usage() {
    echo "usage: $0 prepare IMAGE BUNDLES | matrix IMAGE CASES OUT" >&2
    exit 2
}

absolute_dir() {
    mkdir -p "$1" && (cd "$1" && pwd)
}

# Offline, as the host user, so that every file written stays host-owned.
in_image() {
    docker run --rm --network none --user "$(id -u):$(id -g)" "$@"
}

# The runtime image has no compiler. Add gcc to a throwaway container of the
# same image, so that the targets link against the glibc the Runs load them
# with, not the glibc of the CI runner.
build_targets() {
    local image=$1 work=$2
    # shellcheck disable=SC2016  # the script expands in the container
    docker run --rm --user 0:0 --mount "type=bind,src=$work,dst=/work" \
        --entrypoint sh "$image" -c '
        set -eu
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends gcc libc6-dev >/dev/null
        mkdir -p /work/build
        gcc -shared -fPIC -O2 -o /work/build/speed_filter.so \
            /work/examples/library/speed_filter.c
        gcc -shared -fPIC -O2 -o /work/build/EgoMotion.so \
            /work/examples/fmu-replay/ego_motion.c
        chown -R "$1" /work/build' sh "$(id -u):$(id -g)"
}

prepare_bundles() {
    local image=$1 work=$2 bundles=$3
    # shellcheck disable=SC2016  # the script expands in the container
    in_image --mount "type=bind,src=$work,dst=/work" \
        --mount "type=bind,src=$bundles,dst=$MOUNT" \
        --entrypoint sh "$image" -c '
        set -eu
        runtime="--python-bin $(dirname "$(command -v python3)")
                 --sil-bin $(dirname "$(command -v sil-run)")"
        python3 /work/examples/bundle/prepare.py library "$1/library" $runtime \
            --library /work/build/speed_filter.so
        python3 /work/examples/bundle/prepare.py fmu-replay "$1/fmu-replay" $runtime \
            --fmu-binary /work/build/EgoMotion.so' sh "$MOUNT"
}

# Seal in the image at the final path, and print the lock digest.
seal() {
    local image=$1 bundles=$2 name=$3
    in_image --mount "type=bind,src=$bundles,dst=$MOUNT" --entrypoint sil "$image" \
        bundle seal "$MOUNT/$name" | sed -n 's/^lock sha256 //p'
}

write_cases() {
    local image=$1 bundles=$2 separator="" name lock
    {
        printf '{\n  "sil_matrix": 1,\n  "cases": ['
        for name in "${BUNDLES_TO_RUN[@]}"; do
            lock=$(seal "$image" "$bundles" "$name")
            [[ ${#lock} -eq 64 ]] || { echo "seal printed no lock for $name" >&2; exit 2; }
            printf '%s\n    {"name": "%s", "bundle": "%s", "expect_lock": "%s", "timeout_s": %d}' \
                "$separator" "$name" "$name" "$lock" "$CASE_TIMEOUT_S"
            separator=","
        done
        printf '\n  ]\n}\n'
    } > "$bundles/cases.json.tmp"
    mv "$bundles/cases.json.tmp" "$bundles/cases.json"
}

prepare() {
    [[ $# -eq 2 ]] || usage
    local image=$1 bundles work
    bundles=$(absolute_dir "$2")
    # Under BUNDLES, not mktemp: Docker Desktop shares only some host paths.
    work="$bundles/.prepare"
    rm -rf "$work"
    mkdir "$work"
    PREPARE_WORK=$work
    # write_cases can exit before it moves cases.json.tmp into place.
    PREPARE_CASES_TMP="$bundles/cases.json.tmp"
    trap 'rm -rf "$PREPARE_WORK" "$PREPARE_CASES_TMP"' EXIT
    in_image --mount "type=bind,src=$work,dst=/work" --entrypoint sil "$image" \
        examples --dir /work/examples >/dev/null
    build_targets "$image" "$work"
    prepare_bundles "$image" "$work" "$bundles"
    write_cases "$image" "$bundles"
    echo "wrote $bundles/cases.json"
}

matrix() {
    [[ $# -eq 3 ]] || usage
    local image=$1 cases=$2 bundles out
    [[ -f "$cases" ]] || { echo "no case list at $cases" >&2; exit 2; }
    bundles=$(cd "$(dirname "$cases")" && pwd)
    out=$(absolute_dir "$3")
    # The bundles are read-only: a Run must not change them.
    in_image --mount "type=bind,src=$bundles,dst=$MOUNT,readonly" \
        --mount "type=bind,src=$out,dst=/out" --entrypoint sil "$image" \
        bundle matrix "$MOUNT/$(basename "$cases")" -o /out \
        --jobs "$(cpu_count)"
}

# nproc counts only the CPUs this process may use. macOS has no nproc.
cpu_count() {
    nproc 2>/dev/null || getconf _NPROCESSORS_ONLN
}

[[ $# -ge 1 ]] || usage
command=$1
shift
case "$command" in
    prepare) prepare "$@" ;;
    matrix) matrix "$@" ;;
    *) usage ;;
esac
