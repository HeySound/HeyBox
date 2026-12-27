package service

import (
	"context"
	"encoding/hex"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

// Go uses the upstream test server for login and default catalog.
// A full silent WAV replaces the range-only fixture for /stream.
func TestHeyBoxPost(t *testing.T) {
	upstream := newFakeAPI(t)
	defer upstream.Close()
	waveHeader, err := hex.DecodeString("52494646a40c000057415645666d74201000000001000100803e0000007d00000200100064617461800c0000")
	if err != nil {
		t.Fatal(err)
	}
	silence := append(waveHeader, make([]byte, 3200)...)
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/me/playlists" || r.URL.Path == "/catalog/tracks/by-playlist" {
			requireBearer(t, r)
			if r.Method != http.MethodGet {
				t.Error("expected a read-only playlist request")
			}
			entry := map[string]any{"guid": "playlist-1", "name": "测试歌单"}
			if r.URL.Path == "/catalog/tracks/by-playlist" {
				if r.URL.Query().Get("playlistGUID") != "playlist-1" {
					t.Error("unexpected playlist")
				}
				entry = map[string]any{"guid": "track-1", "title": "测试曲"}
			}
			writeAPIEnvelope(w, true, map[string]any{"list": []any{entry}, "total": 1}, "", "")
			return
		}
		if r.URL.Path == "/media/tracks/track-1/stream" {
			requireBearer(t, r)
			if r.Method != "GET" || r.Header.Get("Range") != "" {
				t.Error("full audio GET required")
			}
			w.Header().Set("Content-Type", "audio/wav")
			w.Write(silence)
			return
		}
		if r.URL.Path == "/search/tracks" && r.URL.Query().Get("q") == "测试曲" {
			requireBearer(t, r)
			w.Header().Set("Content-Type", "application/json")
			writeAPIEnvelope(w, true, map[string]any{"list": []any{map[string]any{"guid": "track-1", "title": "测试曲", "artists": []any{map[string]any{"name": "虚拟乐团", "guid": "artist-2"}}}}, "total": 1}, "", "")
			return
		}
		upstream.Config.Handler.ServeHTTP(w, r)
	}))
	defer api.Close()
	directory := t.TempDir()
	handler, err := NewServer(Config{
		ListenAddr: "127.0.0.1:0", APIBaseURL: api.URL,
		CredentialFile: filepath.Join(directory, "fake.enc"),
		CredentialKey:  filepath.Join(directory, "fake.key"),
		RequestTimeout: 3 * time.Second, EnableSubsonic: true,
	}, log.New(io.Discard, "", 0))
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := handler.auth.loginAndRemember(ctx, "alice", "secret"); err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	counts := map[string]int{}
	bridge := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/rest/ping.view", "/rest/search3.view", "/rest/stream.view",
			"/rest/getPlaylists.view", "/rest/getPlaylist.view", "/rest/getStarred2.view", "/rest/getRandomSongs.view":
		default:
			http.NotFound(w, r)
			return
		}
		if r.Method != "POST" || r.URL.RawQuery != "" || r.Header.Get("Content-Type") != "application/x-www-form-urlencoded" {
			t.Error("expected form POST and no URL query")
			http.Error(w, "bad request", 400)
			return
		}
		mu.Lock()
		counts[r.URL.Path]++
		mu.Unlock()
		handler.ServeHTTP(w, r)
	}))
	defer bridge.Close()
	probe := exec.CommandContext(ctx, os.Getenv("AGREED_PYTHON"), "-IB", "../../../heybox_probe.py", os.Getenv("AGREED_CODE"), bridge.URL)
	probe.Env = []string{"HOME=" + directory, "TMPDIR=" + directory, "PYTHONUTF8=1"}
	out, err := probe.CombinedOutput()
	if err != nil {
		t.Fatalf("probe failed: %v %s", err, out)
	}
	mu.Lock()
	defer mu.Unlock()
	if counts["/rest/ping.view"] != 3 || counts["/rest/search3.view"] != 5 || counts["/rest/stream.view"] != 1 {
		t.Fatal("unexpected request counts", counts)
	}
	t.Logf("%sPOST counts %v", out, counts)
	for _, name := range []string{"getRandomSongs", "getStarred2", "getPlaylists", "getPlaylist"} {
		if counts["/rest/"+name+".view"] != 1 {
			t.Errorf("unexpected call count for %s", name)
		}
	}
}
