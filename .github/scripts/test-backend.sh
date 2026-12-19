#!/usr/bin/env bash
# Run each requested scenario once. Never mix writable study directories.
set -euo pipefail

check_group() {
    local group=$1
    shift
    # Errors from Julia HTTP clients may include the weather API key.
    docker run --rm "$@" -m tests.backend_full "$group" 2>&1 |
        sed -uE "s/(api_key=)[^&\"[:space:]]+/\\1[redacted]/g; s/^/[$group] /"
}

# Pin both containers to the image under test. Bound their combined memory
# so each REopt process pool sees only its share in _get_available_memory_bytes.
image=$(docker image inspect mguim --format '{{.Id}}')
memory_mb=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
share_mb=$(( (memory_mb - 2048) / 2 ))
if (( share_mb < 3072 )); then
    echo 'Less than 8 GiB of RAM. Running both groups serially.'
    check_group all --init "$image"
    exit 0
fi
prefix="mgu-test-$$"
trap 'docker rm -f "$prefix-lehigh" "$prefix-mackelroy" >/dev/null 2>&1 || true; exit 1' INT TERM
echo "Testing $image on $(nproc) CPUs with $share_mb MiB per group"
timed_group() {
    local group=$1 started=$SECONDS status=0
    check_group "$group" --init --name "$prefix-$group" --memory "${share_mb}m" "$image" || status=$?
    echo "$group took $((SECONDS - started)) s (exit $status)." | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
    return "$status"
}

started=$SECONDS
timed_group lehigh &
lehigh=$!
timed_group mackelroy &
mackelroy=$!
status=0
wait "$lehigh" || status=$?
wait "$mackelroy" || status=$?
echo "Parallel backend wall time was $((SECONDS - started)) s (exit $status)." | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
exit "$status"
