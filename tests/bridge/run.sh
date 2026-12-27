#!/bin/sh
# Use an existing upstream checkout, without executing its install scripts or writing to it.
set -eu
test "$#" = 1 || { echo "Usage: tests/bridge/run.sh /path/to/fn-music-bridge" >&2; exit 2; }
revision=ad9ce203cbb7fdb54f9404a7abb2df605893f388
checkout=$(cd "$1" && pwd)
cd "$(dirname "$0")/../.."
export AGREED_PYTHON="$(command -v python3)" AGREED_CODE="$PWD"
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
git -C "$checkout" archive "$revision" service/go.mod service/internal/service > "$temp/sources.tar"
tar -xf "$temp/sources.tar" -C "$temp"
cp tests/bridge/heybox_test.go "$temp/service/internal/service/"
cp tests/bridge/heybox_probe.py "$temp/"
cd "$temp/service/internal/service"
export GOPROXY=off GOTOOLCHAIN=local GOWORK=off GOTELEMETRY=off CGO_ENABLED=0
export NO_PROXY="*" no_proxy="*"
go test -count=1 -run '^Test(PasswordAndTokenAuthentication|TokenAuthenticationRequiresEnrollment|OpenSubsonicExtensionsArePublic|CatalogAndRangeStreaming|SearchCapsAndFiltersSuccessfulUpstreamResults|HeyBoxPost)$' -timeout=30s -v .
