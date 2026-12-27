// HeyBox 2026-12-28, AGPL-3.0. All fixtures use synthetic data and temporary endpoints.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

const (
	code      = "fixture-access-only"
	user      = "fixture-user"
	password  = "fixture-password"
	token     = "fixture-music-token/+="
	verify    = "/access_code_verify"
	initRoute = "/music/api/v1/initialization/state"
	login     = "/music/api/v1/user/password-login"
)

type args = map[string]string

type fixture struct{ root, socket string }

func newFixture(t *testing.T) fixture {
	root := t.TempDir()
	return fixture{root, filepath.Join(root, "music.sock")}
}

func (f fixture) request(t *testing.T, op string, parameters args, ok bool) []byte {
	t.Helper()
	raw, _ := json.Marshal(request{op, parameters})
	var result bytes.Buffer
	exit := execute(bytes.NewReader(raw), &result, f.root, f.socket)
	if (exit == 0) != ok {
		t.Fatalf("unexpected exit for %s", op)
	}
	for _, secret := range []string{user, password, token, code, "private-fixture"} {
		if strings.Contains(result.String(), secret) {
			t.Fatal("private fields crossed the process boundary")
		}
	}
	if !ok {
		var body args
		if json.Unmarshal(result.Bytes(), &body) != nil || len(body) != 1 || body["error"] == "" {
			t.Fatal("failure was not a fixed JSON error")
		}
	}
	return result.Bytes()
}

func gateway(t *testing.T, handler http.HandlerFunc) args {
	t.Helper()
	ts := httptest.NewTLSServer(handler)
	t.Cleanup(ts.Close)
	pin := sha256.Sum256(ts.Certificate().RawSubjectPublicKeyInfo)
	_, port, _ := net.SplitHostPort(ts.Listener.Addr().String())
	return args{"port": port, "spki": hex.EncodeToString(pin[:]), "username": user, "password": password, "accessCode": code}
}

func (f fixture) mockSocket(t *testing.T, h http.HandlerFunc) {
	l, err := net.Listen("unix", f.socket)
	if err != nil {
		t.Fatal("cannot start fixture socket; use a shorter TMPDIR")
	}
	srv := http.Server{Handler: h}
	done := make(chan struct{})
	go func() { defer close(done); _ = srv.Serve(l) }()
	t.Cleanup(func() { _ = srv.Close(); <-done })
}

func TestBinding(t *testing.T) {
	for _, withCode := range []bool{true, false} {
		name := "no-code"
		if withCode {
			name = "with-code"
		}
		t.Run(name, func(t *testing.T) {
			f := newFixture(t)
			paths := []string{initRoute, login}
			access := ""
			if withCode {
				paths = append([]string{verify}, paths...)
				access = base64.StdEncoding.EncodeToString([]byte(code))
			}
			var calls atomic.Int32
			cfg := gateway(t, func(w http.ResponseWriter, r *http.Request) {
				i := int(calls.Add(1)) - 1
				if i >= len(paths) || r.RequestURI != paths[i] || r.TLS == nil || r.Header.Get("Cookie") != "" || r.Header.Get("Authorization") != "" {
					t.Error("unexpected gateway request")
					w.WriteHeader(400)
					return
				}
				if r.Header.Get("X-Access-Code") != access || (r.Header.Get("X-Access-Source") == "app") != withCode {
					t.Error("incorrect access code handling")
				}
				w.Header().Set("Content-Type", "application/json")
				if r.URL.Path != verify && r.Header.Get("authx") == "" {
					t.Error("missing upstream signature")
				}
				if r.URL.Path != login && (r.Method != "GET" || r.ContentLength != 0) {
					t.Error("unexpected request before login")
				}
				switch r.URL.Path {
				case verify:
					w.WriteHeader(204)
				case initRoute:
					io.WriteString(w, `{"code":0,"data":{"initialized":true}}`)
				case login:
					var body args
					digest := sha256.Sum256([]byte(password))
					if r.Method != "POST" || json.NewDecoder(r.Body).Decode(&body) != nil || body["username"] != user ||
						body["password"] != hex.EncodeToString(digest[:]) || body["deviceId"] == "" || len(body) != 3 {
						t.Error("unexpected login payload")
					}
					json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": args{"userToken": token, "email": "private-fixture"}})
				}
			})
			if !withCode {
				cfg["accessCode"] = ""
			}
			var observed args
			result := f.request(t, "certificate", args{"port": cfg["port"]}, true)
			if json.Unmarshal(result, &observed) != nil || len(observed) != 1 || observed["spki"] != cfg["spki"] || calls.Load() != 0 {
				t.Fatal("certificate operation sent an HTTP request or returned an incorrect pin")
			}
			if string(f.request(t, "status", nil, true)) != `{"bound":false}` {
				t.Fatal("not initially empty")
			}
			if string(f.request(t, "bind", cfg, true)) != `{"bound":true}` {
				t.Fatal("binding failed")
			}
			if string(f.request(t, "status", nil, true)) != `{"bound":true}` || int(calls.Load()) != len(paths) {
				t.Fatal("unexpected bind or status call count")
			}
			s := newStore(f.root)
			files, err := os.ReadDir(s.dir)
			if err != nil || len(files) != 2 {
				t.Fatal("unexpected persistent files")
			}
			for _, entry := range files {
				info, _ := entry.Info()
				data, err := os.ReadFile(filepath.Join(s.dir, entry.Name()))
				if err != nil || info == nil || info.Mode().Perm() != 0600 {
					t.Fatal("incorrect private file mode")
				}
				for _, sensitive := range []string{code, user, password, token, "private-fixture"} {
					if bytes.Contains(data, []byte(sensitive)) {
						t.Fatal("secret stored in cleartext")
					}
				}
			}
			if got, p := s.load(); got != token || p != "" {
				t.Fatal("only the exact music token may be persisted")
			}
			cfg["spki"] = strings.Repeat("0", 64)
			f.request(t, "bind", cfg, false)
			if got, p := s.load(); got != token || p != "" || int(calls.Load()) != len(paths) {
				t.Fatal("failed rebind modified active session or submitted before pin check")
			}
			if string(f.request(t, "unbind", nil, true)) != `{"bound":false}` {
				t.Fatal("unbind failed")
			}
			if string(f.request(t, "status", nil, true)) != `{"bound":false}` {
				t.Fatal("deleted session still present")
			}
			if files, _ := os.ReadDir(s.dir); len(files) != 0 {
				t.Fatal("unbind left credentials behind")
			}
			f.request(t, "ping", nil, false)
		})
	}
}

func TestRejectBeforeLogin(t *testing.T) {
	f := newFixture(t)
	var unexpected atomic.Int32
	trap := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { unexpected.Add(1) }))
	defer trap.Close()
	for _, tc := range []struct {
		stage  string
		status int
		body   string
	}{
		{verify, 401, "private-fixture"}, {verify, 429, ""}, {verify, 307, ""},
		{verify, 200, `{"ok":false}`}, {verify, 200, `{"code":401,"msg":"private-fixture"}`},
		{initRoute, 200, `{"code":0,"data":{"initialized":false}}`},
		{initRoute, 200, "<html>access_code</html>"}, {initRoute, 302, ""},
		{login, 307, ""}, {login, 200, `{"code":120001,"msg":"private-fixture"}`},
	} {
		var calls atomic.Int32
		cfg := gateway(t, func(w http.ResponseWriter, r *http.Request) {
			calls.Add(1)
			if r.URL.Path == tc.stage {
				w.Header().Set("Location", trap.URL+login)
				w.WriteHeader(tc.status)
				io.WriteString(w, tc.body)
			} else if r.URL.Path == initRoute && tc.stage == login {
				io.WriteString(w, `{"code":0,"data":{"initialized":true}}`)
			} else {
				unexpected.Add(1)
				w.WriteHeader(500)
			}
		})
		if tc.stage != verify {
			delete(cfg, "accessCode")
		}
		f.request(t, "bind", cfg, false)
		want := int32(1)
		if tc.stage == login {
			want = 2
		}
		if calls.Load() != want || unexpected.Load() != 0 {
			t.Fatal("retry, redirect or unexpected credential submission")
		}
	}
	for _, port := range []string{"", "0", "65536", "localhost", "127.0.0.1:1234", "https://example.invalid", "-1"} {
		f.request(t, "certificate", args{"port": port}, false)
	}
	if string(f.request(t, "status", nil, true)) != `{"bound":false}` {
		t.Fatal("failed authentication persisted credentials")
	}
}

func (f fixture) seed(t *testing.T) {
	t.Helper()
	s := newStore(f.root)
	key := bytes.Repeat([]byte{3}, 32)
	ciphertext, err := encrypt(key, []byte(token))
	if err != nil || os.Mkdir(s.dir, 0700) != nil || writeAtomic(s.key, key, 0600) != nil || writeAtomic(s.session, ciphertext, 0600) != nil {
		t.Fatal("cannot seed encrypted fixture")
	}
}

func TestReadOperations(t *testing.T) {
	f := newFixture(t)
	f.seed(t)
	const song = `[{"guid":"track1","title":"测试","artists":[{"name":"甲"},{"title":"乙"}],"audioSpec":{"path":"private-fixture"}}]`
	const list = `[{"guid":"mix","name":"示例","owner":"private-fixture"}]`
	const answer = `[{"artist":"甲 / 乙","id":"track1","title":"测试"}]`
	const media = "RIFF\x24\x00\x00\x00WAVE" + "\x00\x00\x00\x00"
	cases := []struct {
		op                          string
		parameters                  args
		uri, group, key, body, want string
	}{
		{"ping", nil, "/user/me", "", "", `{"name":"private-fixture"}`, ""},
		{"search3", args{"query": "测试 歌", "songCount": "30", "artistCount": "0", "albumCount": "0"}, "/search/track?page=1&q=" + strings.ReplaceAll(url.QueryEscape("测试 歌"), "+", "%20") + "&size=30", "searchResult3", "song", song, answer},
		{"getRandomSongs", args{"size": "30"}, "/track/list?page=1&size=120", "randomSongs", "song", song, answer},
		{"getStarred2", args{"size": "100"}, "/favorite-track/list?page=1&size=100", "starred2", "song", song, answer},
		{"getPlaylists", nil, "/playlist/list", "playlists", "playlist", list, `[{"id":"mix","name":"示例"}]`},
		{"getPlaylist", args{"id": "mix"}, "/track/playlist-detail/list?page=1&playlistGUID=mix&size=100", "playlist", "entry", song, answer},
		{"stream", args{"id": "track1"}, "/track/stream?guid=track1", "", "", media, media},
	}
	var calls atomic.Int32
	f.mockSocket(t, func(w http.ResponseWriter, r *http.Request) {
		i := int(calls.Add(1)) - 1
		if i >= len(cases) {
			t.Error("unexpected extra API request")
			w.WriteHeader(400)
			return
		}
		tc := cases[i]
		if r.Method != "GET" || r.Host != "unix" || r.RequestURI != "/music/api/v1"+tc.uri ||
			r.Header.Get("authx") == "" || r.Header.Get("X-Music-API") != "v1" ||
			r.Header.Get("Cookie") != "music-token="+url.QueryEscape(token) ||
			r.Header.Get("X-Access-Code") != "" || r.Header.Get("Authorization") != "" {
			t.Error("unexpected socket route or identity")
		}
		if tc.op == "stream" {
			w.Header().Set("Content-Type", "audio/wav")
			io.WriteString(w, tc.body)
			return
		}
		io.WriteString(w, `{"code":0,"data":`+tc.body+`}`)
	})
	for _, tc := range cases {
		out := f.request(t, tc.op, tc.parameters, true)
		if tc.op == "stream" {
			if string(out) != tc.want {
				t.Fatal("unexpected media output")
			}
			continue
		}
		var parsed struct {
			Root map[string]json.RawMessage `json:"subsonic-response"`
		}
		if json.Unmarshal(out, &parsed) != nil || string(parsed.Root["status"]) != `"ok"` {
			t.Fatal("invalid OpenSubsonic response")
		}
		if tc.group != "" {
			var group map[string]json.RawMessage
			if json.Unmarshal(parsed.Root[tc.group], &group) != nil || string(group[tc.key]) != tc.want {
				t.Fatalf("unexpected fields for %s", tc.op)
			}
		}
	}
	for _, op := range []string{"deletePlaylist", "login", "stream", "getPlaylist", "search3"} {
		f.request(t, op, nil, false)
	}
	if int(calls.Load()) != len(cases) {
		t.Fatal("unexpected socket call count")
	}
}

func TestExpiredAndMalformed(t *testing.T) {
	f := newFixture(t)
	f.seed(t)
	var calls atomic.Int32
	f.mockSocket(t, func(w http.ResponseWriter, r *http.Request) {
		switch calls.Add(1) {
		case 1:
			w.WriteHeader(401)
		case 2:
			io.WriteString(w, `{"code":120001,"msg":"private-fixture"}`)
		case 3:
			w.Header().Set("Content-Type", "audio/mpeg")
			io.WriteString(w, `{"error":"private-fixture"}`)
		case 4:
			w.Header().Set("Content-Type", "audio/wav")
			w.Header().Set("Content-Length", "999999999")
			w.WriteHeader(200)
		case 5:
			w.Header().Set("Content-Type", "audio/wav")
			w.Header().Set("Content-Length", "100")
			io.WriteString(w, "RIFF")
		}
	})
	for _, op := range []string{"ping", "stream"} {
		if !strings.Contains(string(f.request(t, op, args{"id": "track1"}, false)), "重新绑定") {
			t.Fatal("missing rebind indication")
		}
	}
	for i := 0; i < 3; i++ {
		f.request(t, "stream", args{"id": "track1"}, false)
	}
	if calls.Load() != 5 {
		t.Fatal("retried failed socket request")
	}
	for _, raw := range []string{"", `{"op":"status"}{}`, `{"op":"bind","args":{"port":1234}}`, strings.Repeat(" ", 32769)} {
		if execute(strings.NewReader(raw), io.Discard, f.root, f.socket) == 0 {
			t.Fatal("accepted malformed command")
		}
	}
}
