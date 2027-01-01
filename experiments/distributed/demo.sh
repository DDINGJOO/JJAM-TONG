#!/bin/sh
set -eu
umask 077

selected="${1:-2}"
case "$selected" in
    1|2) ;;
    *) echo "Usage: sh experiments/distributed/demo.sh [1|2]" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
    echo "Usage: sh experiments/distributed/demo.sh [1|2]" >&2
    exit 2
fi

: "${JAVA_HOME:?Set JAVA_HOME to a trusted JDK 17 or 21}"
root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd -P)
sdk="$root/jjamtong/sdk/java/http-trace/src/main/java/io/jjamtong/httptrace"
fixtures="$root/experiments/distributed"
out=$(mktemp -d "${TMPDIR:-/tmp}/jjamtong-distributed.XXXXXXXX")
cd "$out"
out=$(pwd -P)
printf 'Workspace: %s\n' "$out"

mkdir classes
"$JAVA_HOME/bin/javac" --release 17 --add-modules jdk.httpserver \
    -d classes "$sdk/HttpTrace.java" "$fixtures/Frontend.java"
"$JAVA_HOME/bin/jar" --create --file front.jar --main-class demo.Frontend -C classes .
rustc --edition=2021 "$fixtures/backend.rs" -o edge

approval_sha=$(python3 - <<'PY'
import hashlib
import json
from pathlib import Path

def build(build_id, path, route):
    return dict(buildId=build_id, sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                route=route)

# The demo approves only the two artifacts it just built from its own fixtures.
approval = json.dumps(dict(format="distributed-http-v1", java=build("front-demo", "front.jar", "/entry"),
                           rust=build("edge-demo", "edge", "/health/detail"))).encode()
Path("approved.json").write_bytes(approval)
print(hashlib.sha256(approval).hexdigest())
PY
)
status=0
PYTHONPATH="$root" PYTHONDONTWRITEBYTECODE=1 python3 -m jjamtong.collectors.trace_ingest.distributed \
    --approval approved.json --sha256 "$approval_sha" --jar front.jar --rust edge \
    --select "$selected" --report result.html > result.json || status=$?
cat result.json
printf 'JSON: %s/result.json\nHTML: %s/result.html\n' "$out" "$out"
exit "$status"
