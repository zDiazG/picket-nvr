#!/usr/bin/env bash
# Runs `preflight` and `plan` (and optionally `bootstrap`) inside one test container per
# distribution of the install matrix. Builds and runs only the watchpost-deploy-test-* images
# and removes each container after use. Needs docker and network access to pull base images.
#
#   tests/containers/run-matrix.sh [--bootstrap] [--storage DIR] [DISTRIBUTION...]
#
# --bootstrap  also run `bootstrap --non-interactive` as root in the container, which installs
#              the essential packages for real and checks the package names of that release.
# --storage    checkout of the storage component, mounted read-only as the release source
#              (default: ../watchpost-storage next to this repository).
# Preflight errors for the container itself (no systemd, no media mount, address not assigned)
# are expected; the run fails when the distribution is not recognized, when plan fails or, with
# --bootstrap, when bootstrap fails or leaves a command missing.
set -Eeuo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/../.." && pwd)
storage="$repo/../watchpost-storage"
bootstrap=0
selected=()
while (($#)); do
  case "$1" in
    --bootstrap) bootstrap=1 ;;
    --storage) storage=$2; shift ;;
    -*) echo "unknown option $1" >&2; exit 2 ;;
    *) selected+=("$1") ;;
  esac
  shift
done
((${#selected[@]})) || selected=(debian-12 debian-13 ubuntu-24.04 arch)
[[ -d "$storage/src/watchpost_storage" ]] || { echo "storage checkout not found: $storage" >&2; exit 2; }
command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }

failed=0
for dist in "${selected[@]}"; do
  file="$here/Dockerfile.$dist"
  [[ -f "$file" ]] || { echo "no Dockerfile for $dist" >&2; exit 2; }
  image="watchpost-deploy-test-$dist"
  echo "== $dist: build"
  docker build -q -f "$file" -t "$image" "$here" >/dev/null
  inner='set -u
tool="python3 /repo/tools/watchpost-deploy"
d=/repo/tests/containers/host.toml
mkdir -p /srv/watchpost-media
echo "-- preflight"; $tool preflight -d $d || true
echo "-- plan"; $tool plan -d $d
if [ "${BOOTSTRAP:-0}" = 1 ]; then
  echo "-- bootstrap"; $tool bootstrap -d $d --non-interactive --state-dir /tmp/wp-state --helper /repo/tools/deploy/watchpost-root-helper
  for c in python3 ffmpeg ffprobe openssl; do command -v $c >/dev/null || { echo "missing after bootstrap: $c"; exit 1; }; done
fi'
  out=$(docker run --rm --name "$image-run" -e BOOTSTRAP=$bootstrap \
        -v "$repo:/repo:ro" -v "$storage:/storage:ro" "$image" bash -c "$inner" 2>&1) || { echo "$out"; echo "FAIL $dist"; failed=1; continue; }
  echo "$out"
  if grep -q "distribution .*not a validated\|distribution .*unknown" <<<"$out"; then echo "FAIL $dist: not recognized"; failed=1; else echo "OK $dist"; fi
done
exit $failed
