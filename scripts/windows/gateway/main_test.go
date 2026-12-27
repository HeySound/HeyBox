package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const (
	nasIP  = "192.168.1.10"
	prompt = `{"model":"qwen3:4b","messages":[{"role":"system","content":"简短回答"},{"role":"user","content":"你好"},{"role":"assistant","content":"我在"},{"role":"user","content":"现在呢？"}]}`
)

func TestAddresses(t *testing.T) {
	for _, ip := range []string{"10.0.0.1", "172.16.0.1", "172.31.255.3", "192.168.1.20"} {
		bind, nas, err := addresses(ip, nasIP)
		if err != nil || bind.String() != ip+":11435" || nas.String() != nasIP {
			t.Errorf("unexpected config: %v %v %v", bind, nas, err)
		}
	}
	for _, ip := range []string{"", "localhost", "0.0.0.0", "127.0.0.1", "100.64.0.1", "172.15.0.2",
		"172.32.1.1", "169.254.0.2", "10.1", "192.168.01.1", "fd00::1", "::ffff:10.0.0.1", nasIP} {
		if _, _, err := addresses(ip, nasIP); err == nil {
			t.Errorf("accepted bind IP %q", ip)
		}
		if _, _, err := addresses(nasIP, ip); err == nil {
			t.Errorf("accepted NAS IP %q", ip)
		}
	}
}

// Replace the dial target, never the URL. Tests cannot contact a real Ollama.
func mockGateway(t *testing.T, handler http.HandlerFunc) *gateway {
	t.Helper()
	s := httptest.NewServer(handler)
	t.Cleanup(s.Close)
	g := newGateway(netip.MustParseAddr(nasIP))
	t.Cleanup(g.client.CloseIdleConnections)
	transport := g.client.Transport.(*http.Transport)
	if transport.Proxy != nil {
		t.Fatal("must not use the system proxy")
	}
	transport.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
		if addr != "127.0.0.1:11434" {
			t.Errorf("unexpected destination: %s", addr)
		}
		return (&net.Dialer{}).DialContext(ctx, "tcp4", s.Listener.Addr().String())
	}
	return g
}

func request(method, path, body string) *http.Request {
	r := httptest.NewRequest(method, path, strings.NewReader(body))
	r.RemoteAddr = nasIP + ":43001"
	r.Header.Set("Content-Type", "application/json; charset=utf-8")
	r.Header.Set("Authorization", "Bearer private")
	r.Header.Set("Cookie", "session=private")
	r.Header.Set("X-Forwarded-For", nasIP)
	return r
}

func send(t *testing.T, g *gateway, r *http.Request, status int) string {
	t.Helper()
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	if w.Code != status || strings.Contains(w.Body.String(), "private") ||
		w.Header().Get("Set-Cookie") != "" || w.Header().Get("Location") != "" {
		t.Errorf("%s %s: unexpected response %d %v %s", r.Method, r.RequestURI, w.Code, w.Header(), w.Body)
	}
	return w.Body.String()
}

func TestModelFiltering(t *testing.T) {
	for _, found := range []bool{true, false} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			if r.Method != "GET" || r.RequestURI != modelsPath || r.Header.Get("Authorization") != "" {
				t.Error("unexpected model discovery request")
			}
			list := []any{map[string]string{"id": "private"}}
			if found {
				m := map[string]string{"id": model, "owner": "private"}
				list = append(list, m, m)
			}
			json.NewEncoder(w).Encode(map[string]any{"data": list})
		})
		out := send(t, g, request("GET", modelsPath, ""), 200)
		var list struct{ Data []struct{ ID string } }
		if json.Unmarshal([]byte(out), &list) != nil || list.Data == nil ||
			(found && (len(list.Data) != 1 || list.Data[0].ID != model)) || (!found && len(list.Data) != 0) {
			t.Errorf("unexpected directory: %s", out)
		}
	}
}

func TestChatRebuiltInBothDirections(t *testing.T) {
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "POST" || r.RequestURI != chatPath || r.Host != "127.0.0.1:11434" ||
			r.Header.Get("Content-Type") != "application/json" || r.Header.Get("Authorization") != "" ||
			r.Header.Get("Cookie") != "" || r.Header.Get("X-Forwarded-For") != "" {
			t.Error("unexpected upstream headers or target")
		}
		var got, want any
		if json.NewDecoder(r.Body).Decode(&got) != nil || json.Unmarshal([]byte(prompt), &want) != nil || !reflect.DeepEqual(got, want) {
			t.Error("history not preserved")
		}
		w.Header().Set("Set-Cookie", "private")
		io.WriteString(w, `{"model":"qwen3:4b","choices":[{"message":{"content":"还在","reasoning":"private"}},{"message":{"content":"private"}}]}`)
	})
	out := send(t, g, request("POST", chatPath, prompt), 200)
	var reply struct{ Choices []struct{ Message message } }
	if json.Unmarshal([]byte(out), &reply) != nil || len(reply.Choices) != 1 ||
		reply.Choices[0].Message != (message{"assistant", "还在"}) {
		t.Fatal("missing assistant answer")
	}
}

func TestRejectBeforeDial(t *testing.T) {
	g := mockGateway(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected upstream request") })
	for _, peer := range []string{"", "192.168.1.11:43121", "127.0.0.1:80", "[::ffff:192.168.1.10]:43121"} {
		r := request("GET", modelsPath, "")
		r.RemoteAddr = peer // Spoofed forwarding header must never grant access.
		send(t, g, r, 403)
	}
	for _, path := range []string{"/api/tags", "/api/pull", "/v1/models?", "/v1/%6dodels", "/v1/../models", chatPath} {
		send(t, g, request("GET", path, ""), 404)
	}
	send(t, g, request("POST", modelsPath, prompt), 404)
	send(t, g, request("OPTIONS", chatPath, ""), 404)
	send(t, g, request("GET", modelsPath, "body"), 400)
	r := request("POST", chatPath, prompt)
	r.Header.Set("Content-Type", "text/plain")
	send(t, g, r, 415)
	send(t, g, request("POST", chatPath, strings.Repeat("x", maxRequest+1)), 413)
	for _, raw := range []string{
		prompt + "{}", prompt[:20], strings.Replace(prompt, model, "other", 1),
		strings.Replace(prompt, "assistant", "tool", 1), strings.Replace(prompt, "你好", " ", 1),
		strings.Replace(prompt, `"你好"`, `[{"type":"image"}]`, 1),
		strings.Replace(prompt, "你好", strings.Repeat("x", maxText+1), 1),
		strings.Replace(prompt, `"messages"`, `"stream":"true","messages"`, 1),
		strings.Replace(prompt, `"messages"`, `"stream":null,"messages"`, 1),
		strings.Replace(prompt, `"messages"`, `"stream":true,"options":{},"messages"`, 1),
		strings.Replace(prompt, `"role"`, `"tool_calls":[],"role"`, 1),
		`{"model":"qwen3:4b","messages":[]}`,
		`{"model":"qwen3:4b","messages":[` + strings.Repeat(`{"role":"user","content":"a"},`, 10) + `{"role":"user","content":"b"}]}`,
	} {
		send(t, g, request("POST", chatPath, raw), 400)
	}
}

func TestUpstreamFailures(t *testing.T) {
	for _, code := range []int{307, 500} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			if r.RequestURI != chatPath {
				t.Error("followed redirect")
			}
			w.Header().Set("Location", "/private")
			http.Error(w, "private", code)
		})
		send(t, g, request("POST", chatPath, prompt), 502)
	}
	for _, body := range []string{"private", `{"choices":[]}`, `{"choices":[{"message":{"content":"  "}}]}`,
		`{"model":"other","choices":[{"message":{"content":"private"}}]}`, strings.Repeat("x", maxResponse+1)} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, body) })
		send(t, g, request("POST", chatPath, prompt), 502)
	}
}

func TestConcurrencyAndTimeout(t *testing.T) {
	var calls atomic.Int32
	started := make(chan struct{})
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		if calls.Add(1) == 1 {
			close(started)
			<-r.Context().Done()
			return
		}
		fmt.Fprint(w, `{"data":[]}`)
	})
	g.client.Timeout = 500 * time.Millisecond
	done := make(chan struct{})
	go func() {
		defer close(done)
		send(t, g, request("GET", modelsPath, ""), 502)
	}()
	select {
	case <-started:
		send(t, g, request("POST", chatPath, prompt), 429)
	case <-time.After(2 * time.Second):
		t.Fatal("mock server was not reached")
	}
	<-done
	send(t, g, request("GET", modelsPath, ""), 200)
	if calls.Load() != 2 {
		t.Error("unexpected retries")
	}
}
