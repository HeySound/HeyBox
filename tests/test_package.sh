#!/bin/sh
# Run the real fnOS entry point and control panel without loading hardware libraries.
set -eu
work=$(mktemp -d /tmp/heybox-package.XXXXXXXX)
cd "$(dirname "$0")/../dist/package"
export TRIM_PKGETC="$work/etc" TRIM_PKGTMP="$work/tmp" TRIM_PKGVAR="$work/var"
export TRIM_APPDEST="$work/app" TRIM_TEMP_LOGFILE="$work/err"
mkdir "$TRIM_APPDEST" "$TRIM_PKGETC" "$TRIM_PKGTMP" "$TRIM_PKGVAR"
cp -R app/heybox app/lifecycle.py app/notices "$TRIM_APPDEST/"
test -x app/bin/heybox-music
test -x app/bin/heybox-mili
test -s app/models/mili/mili-tts-zh/mili-tts-zh-luchuan-q8_0.gguf
test -s app/models/mili/mili-yomi-zh/mili-yomi-zh-q8_0.gguf
test -s app/notices/mili/weights-NOTICE.txt
python3 -c 'import zipfile; z=zipfile.ZipFile("app/notices/heybox-mili-source.zip"); assert z.testzip() is None and {"native/mili/Cargo.lock", "native/mili/src/main.rs", "scripts/build_voice.py", "rust/COPYRIGHT-library.html"} <= set(z.namelist())'
mkdir -p "$TRIM_APPDEST/bin" "$TRIM_APPDEST/models"
cp app/bin/heybox-mili "$TRIM_APPDEST/bin/"
cp -R app/models/mili "$TRIM_APPDEST/models/"
python3 -c 'import zipfile; z=zipfile.ZipFile("app/notices/heybox-music-source.zip"); assert z.testzip() is None and {"bridge/LICENSE", "bridge/go.mod", "bridge/cmd/heybox-music/main.go", "scripts/build_music.py"} <= set(z.namelist())'
mkdir -p "$TRIM_APPDEST/vendor" "$TRIM_APPDEST/models/kws"
cp -R app/vendor/pypinyin "$TRIM_APPDEST/vendor/"
cp app/models/kws/tokens.txt "$TRIM_APPDEST/models/kws/"
test -s app/vendor/pypinyin-*.dist-info/licenses/LICENSE.txt
test -s app/vendor/pywebrtc_audio-*.dist-info/licenses/NOTICE
test -s app/vendor/websockets-*.dist-info/licenses/LICENSE
test -s app/notices/onnxruntime-ThirdPartyNotices.txt
test -s app/notices/pywebrtc-components.txt
test -s "$TRIM_APPDEST/heybox/hermes-satellite-LICENSE.txt"
test -s "$TRIM_APPDEST/heybox/LICENSE.ios27.txt"
test -s "$TRIM_APPDEST/heybox/cities.txt"
test -s "$TRIM_APPDEST/heybox/commands.txt"
python3 -c 'import json; cfg=json.load(open("app/ui/config"))[".url"]["heybox.main"]; assert cfg["feature"]["app"]["navigationStyle"] == "default" and not cfg["allUsers"]'
cleanup() {
    ./cmd/main stop || :
    rm -rf "$work"
}
trap cleanup EXIT
./cmd/main start
./cmd/main start
./cmd/main status
url=http://localhost/app/heybox
request() { curl -fsS --unix-socket "$TRIM_APPDEST/app.sock" -H 'X-Trim-Userid: 1' -H 'X-Trim-Isadmin: true' "$@"; }
request "$url" > "$work/page"
grep -q '<title>HeyBox' "$work/page"
grep -q "HeyBox $(sed -n 's/^version=//p' manifest)" "$work/page"
grep -q '基础模式' "$work/page"
grep -q 'AI 模式' "$work/page"
grep -q '天气预报' "$work/page"
grep -q '全双工语音对话' "$work/page"
grep -q '麦克风自检' "$work/page"
test -s "$TRIM_APPDEST/heybox/mic_check.py"
test -s "$TRIM_APPDEST/heybox/mixer.py"
request "$url/settings" | python3 -c 'import json,sys; assert json.load(sys.stdin)["settings"]["wake_boost"] is False'
request "$url/settings" | python3 -c 'import json,sys; c=json.load(sys.stdin)["settings"]; assert c["duplex"] and c["aec"] and not any(c["stream_"+k] for k in ("asr","chat","tts"))'
request "$url/settings" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert not d["settings"]["weather_city"] and "广州" in d["cities"]'
request "$url/settings" | python3 -c 'import json,sys; cfg=json.load(sys.stdin)["settings"]; assert cfg["dialog"] == "off" and cfg["local_asr"] and cfg["local_tts"]'
request "$url/app.css" >/dev/null
request "$url/app.js" >/dev/null
request "$url/music-source" | cmp - app/notices/heybox-music-source.zip
request "$url/settings" | python3 -c 'import json,sys; assert json.load(sys.stdin)["settings"]["music_mode"]=="builtin"'
request "$url/state" | python3 -c 'import json,sys; assert json.load(sys.stdin)["running"] is False'
request "$url/network" | python3 -c 'import json,sys; assert isinstance(json.load(sys.stdin),dict)'
request "$url/settings" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["mili_available"] and d["settings"]["local_voice"] == "vits" and not d["settings"]["autorun"]'
request "$url/settings" | python3 -c 'import json,sys; assert json.load(sys.stdin)["settings"]["wake"] == ["你好小飞", "小飞小飞"]'
request "$url/save" -H 'X-HeyBox: 1' -H 'Content-Type: application/json' -d '{"volume":25,"local_voice":"luchuan","dialog":"off","wake":["你好小星"],"asr_url":"http://gpu.local:8000/v1","chat_url":"http://192.168.1.20:11434/v1","tts_url":"http://localhost:8091/v1"}' >/dev/null
./cmd/main stop
test ! -e "$TRIM_APPDEST/app.sock"
./cmd/main start
request "$url/settings" | python3 -c 'import json,sys; cfg=json.load(sys.stdin)["settings"]; assert cfg["volume"] == 25 and cfg["local_voice"] == "luchuan" and cfg["dialog"] == "off"
assert cfg["asr_url"] == "http://gpu.local:8000/v1" and cfg["chat_url"] == "http://192.168.1.20:11434/v1" and cfg["tts_url"] == "http://localhost:8091/v1"'
request "$url/settings" | python3 -c 'import json,sys; assert json.load(sys.stdin)["settings"]["wake"] == ["你好小星"]'
./cmd/main stop
echo "HeyBox panel + lifecycle OK"
