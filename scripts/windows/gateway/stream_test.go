package main

import (
	"bufio"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
	"time"
)

var streamPrompt = strings.Replace(prompt, `"messages"`, `"stream":true,"messages"`, 1)

const done = "data: [DONE]\n\n"

func delta(text string) string {
	quoted, _ := json.Marshal(text)
	return `data: {"model":"qwen3:4b","id":"private","choices":[{"index":0,"delta":{"content":` + string(quoted) + `,"reasoning":"private"}}]}` + "\n\n"
}

func TestStreamFilter(t *testing.T) {
	for _, text := range []string{
		delta("答复"),
		delta("private") + delta("</thinking>答复"),
		delta("<thi") + delta("nk>private<analysis>nested</analysis></thi") + delta("nk>答复"),
		delta("答") + delta("<REASONING x='x'>private</REASONING>复"),
	} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			var in chatRequest
			if r.Method != "POST" || r.RequestURI != chatPath || r.Host != "127.0.0.1:11434" ||
				r.Header.Get("Authorization") != "" || r.Header.Get("Cookie") != "" || r.Header.Get("X-Forwarded-For") != "" ||
				r.Header.Get("Accept") != "text/event-stream" || json.NewDecoder(r.Body).Decode(&in) != nil ||
				!in.Stream || in.Model != model || len(in.Messages) != 4 {
				t.Error("unsafe request or missing stream flag")
			}
			w.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
			w.Header().Set("Set-Cookie", "private")
			io.WriteString(w, ": private\r\n\r\n")
			io.WriteString(w, `data: {"choices":[{"delta":{"role":"assistant","reasoning_content":"private"}}]}`+"\r\n\r\n")
			io.WriteString(w, text)
			io.WriteString(w, `data: {"choices":[{"delta":{},"finish_reason":"stop"}]}`+"\n\n")
			io.WriteString(w, `data: {"choices":[],"usage":{"ignored":"private"}}`+"\n\n"+done)
		})
		out := send(t, g, request("POST", chatPath, streamPrompt), 200)
		if !strings.HasSuffix(out, done) || strings.Count(out, "data: ") != 3 ||
			!strings.Contains(out, `"content":"答复"`) || !strings.Contains(out, `"finish_reason":"stop"`) ||
			!strings.Contains(out, `"role":"assistant"`) || !strings.Contains(out, `"model":"qwen3:4b"`) ||
			strings.Contains(out, "nested") || strings.Contains(out, "reasoning") {
			t.Error("did not strictly reconstruct the SSE answer")
		}
	}
}

func TestInvalidStream(t *testing.T) {
	for _, body := range []string{
		"event: error\ndata: private\n\n", "data: private\n\n",
		`data: {"error":"private"}` + "\n\n",
		`data: {"choices":[{"delta":{"tool_calls":[{}]}}]}` + "\n\n",
		`data: {"choices":[{"delta":{"role":"system","content":"private"}}]}` + "\n\n",
		`data: {"choices":[{"delta":{"content":"private"},"finish_reason":"length"}]}` + "\n\n",
		strings.Replace(delta("private"), model, "other", 1),
		delta("<think>private"), delta(strings.Repeat("x", maxText+1)),
		":" + strings.Repeat("x", 64<<10) + "\n\n",
		strings.Repeat(":"+strings.Repeat("x", 30000)+"\n\n", 36),
	} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, body+done)
		})
		send(t, g, request("POST", chatPath, streamPrompt), 502)
	}
	for _, code := range []int{200, 307, 500} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			if r.RequestURI != chatPath {
				t.Error("followed an upstream redirect")
			}
			w.Header().Set("Content-Type", "application/json")
			w.Header().Set("Location", "/private")
			w.WriteHeader(code)
			io.WriteString(w, delta("private")+done)
		})
		send(t, g, request("POST", chatPath, streamPrompt), 502)
	}
}

func TestComparisonInStream(t *testing.T) {
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, delta("1 <")+delta(" 2。")+done)
	})
	out := send(t, g, request("POST", chatPath, streamPrompt), 200)
	if !strings.Contains(out, `1 \u003c 2。`) || !strings.HasSuffix(out, done) {
		t.Fatal("comparison was mistaken for an incomplete private tag")
	}
}

func TestInterruptedStream(t *testing.T) {
	for _, tail := range []string{"", "event: error\ndata: private\n\n" + done, "data: [DONE]\n"} {
		g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Type", "text/event-stream")
			io.WriteString(w, delta("第一句。")+tail)
		})
		out := send(t, g, request("POST", chatPath, streamPrompt), 200)
		if !strings.Contains(out, "第一句。") || strings.Contains(out, "[DONE]") || strings.Contains(out, `"stop"`) {
			t.Error("incomplete answer must terminate without a success event")
		}
	}
}

func TestStreamingCancel(t *testing.T) {
	disconnected := make(chan struct{})
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, delta("第一句。"))
		w.(http.Flusher).Flush()
		select {
		case <-r.Context().Done():
			close(disconnected)
		case <-time.After(3 * time.Second):
			t.Error("gateway kept upstream alive after cancellation")
		}
	})
	g.nas = netip.MustParseAddr("127.0.0.1")
	server := httptest.NewServer(g)
	defer server.Close()
	client := http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{Proxy: nil}}
	defer client.CloseIdleConnections()
	resp, err := client.Post(server.URL+chatPath, "application/json", strings.NewReader(streamPrompt))
	if err != nil {
		t.Fatal(err)
	}
	first, err := bufio.NewReader(resp.Body).ReadString('\n')
	resp.Body.Close()
	if err != nil || !strings.Contains(first, "第一句。") || resp.StatusCode != 200 ||
		!strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatal("first sentence was not delivered before completion")
	}
	select {
	case <-disconnected:
	case <-time.After(1500 * time.Millisecond):
		t.Error("NAS disconnect was not propagated")
	}
}

func TestStreamingTimeout(t *testing.T) {
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		io.Copy(io.Discard, r.Body)
		w.Header().Set("Content-Type", "text/event-stream")
		w.(http.Flusher).Flush()
		select {
		case <-r.Context().Done():
		case <-time.After(2 * time.Second):
			t.Error("upstream did not time out")
		}
	})
	g.client.Timeout = 200 * time.Millisecond
	send(t, g, request("POST", chatPath, streamPrompt), 502)
}
