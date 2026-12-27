import io
import sys
import wave
from urllib.parse import urlsplit

source, base = sys.argv[1:]
assert urlsplit(base).hostname in ("127.0.0.1","::1")
sys.path.insert(0, source)
from heybox.music import Music, MusicError, Track

client=Music(base,"alice","secret")
assert client.ping() is None
for invalid,needle in [(Music(base,"alice","bad"),"密码"),(Music(base,"bob","secret"),"绑定")]:
    try:
        invalid.ping()
    except MusicError as exc:
        assert needle in str(exc)
    else:
        raise AssertionError("invalid fake account accepted")
print("ping OK + unbound and invalid credential errors OK")
assert client.search("Song One")==[Track("track-1","Song One","Artist One")]
assert client.search("none found")==[]
assert client.search("Song One","Other Artist")==[]
selected=client.search("虚拟乐团的《测试曲》")
assert selected==[Track("track-1","测试曲","虚拟乐团")]
print("search3 English exact, missing, mismatched artist and Chinese split OK")
assert "track-1" in {t.id for t in client.random_songs()}
assert [t.id for t in client.favorites()] == ["favorite-1"]
assert [t.id for t in client.playlist("测试歌单")] == ["track-1"]
print("random songs, favorites, playlists and entries OK")
data=client.download(selected[0])
with wave.open(io.BytesIO(data)) as wav:
    assert wav.getnframes()==1600 and wav.getframerate()==16000 and wav.getnchannels()==1
    assert wav.readframes(1600)==b"\0"*3200
print("stream 3244 bytes 100 ms PCM silence OK")
