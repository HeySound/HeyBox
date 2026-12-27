#!/bin/sh
# Exercise the packaged entry point in an isolated directory with a local dummy service.
set -eu
umask 077
cd "$(dirname "$0")/.."
main="$PWD/fnos/cmd/main"
work=$(mktemp -d /tmp/heybox-test.XXXXXXXX)
export TRIM_APPDEST="$work/target" TRIM_PKGTMP="$work/tmp" TRIM_PKGVAR="$work/var"
export TRIM_PKGETC="$work/etc" TRIM_TEMP_LOGFILE="$work/messages"
mkdir -p "$TRIM_APPDEST/heybox" "$TRIM_PKGTMP" "$TRIM_PKGVAR" "$TRIM_PKGETC"
cp fnos/app/lifecycle.py "$TRIM_APPDEST/"
pid="$TRIM_PKGTMP/heybox.pid"
socket="$TRIM_APPDEST/app.sock"
cleanup() {
    if [ -f "$work/record" ]; then cp "$work/record" "$pid"; fi
    "$main" stop >/dev/null 2>&1 || :
    rm -rf "$work"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
cat > "$TRIM_APPDEST/heybox/__main__.py" <<'PY'
import http.server
import os
from pathlib import Path
import socketserver
import sys

assert sys.argv[1:] == ["serve"]
assert Path.cwd().samefile(os.environ["TRIM_APPDEST"])
assert os.environ["PYTHONPATH"] == os.environ["TRIM_APPDEST"] + "/vendor"
assert "TRIM_API_TOKEN" not in os.environ


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        assert self.path == "/app/heybox/health"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"error" if Path("bad").exists() else b"ok")

    def log_message(self, *args):
        pass


with socketserver.UnixStreamServer("app.sock", Handler) as server:
    server.serve_forever()
PY

expect() {
    result=0
    "$main" "$2" 2>"$work/error" || result=$?
    if [ "$result" != "$1" ]; then
        cat "$work/error" >&2
        echo "$2 returned $result, expected $1" >&2
        exit 1
    fi
}
expect 3 status
expect 1 invalid
expect 0 stop
(TRIM_PKGETC="$work/missing"; expect 1 start)
ln -s "$work/messages" "$pid"
expect 1 start
[ -L "$pid" ]
rm "$pid"
mv "$TRIM_APPDEST/heybox/__main__.py" "$work/disabled"
expect 1 start
mv "$work/disabled" "$TRIM_APPDEST/heybox/__main__.py"
[ ! -e "$pid" ] && [ ! -e "$socket" ] || exit 1
printf 'keep' > "$socket"
expect 1 start
[ "$(cat "$socket")" = keep ] && [ -s "$TRIM_TEMP_LOGFILE" ] || exit 1
rm "$socket"
expect 0 start
expect 0 status
cp "$pid" "$work/record"
expect 0 start
cmp "$pid" "$work/record"
touch "$TRIM_APPDEST/bad"
expect 3 status
expect 1 start
rm "$TRIM_APPDEST/bad"
expect 0 status
# Simulate an old PID file whose number has since been reused.
printf '%s stale\n' "$(cut -d ' ' -f1 "$work/record")" > "$pid"
expect 3 status
expect 1 stop
mv "$work/record" "$pid"
expect 0 status
expect 0 stop
expect 3 status
expect 0 stop
[ ! -e "$pid" ] && [ ! -e "$socket" ] || exit 1
printf 'HeyBox lifecycle OK\n'
