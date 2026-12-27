// Serve just the two OpenAI-compatible operations used by HeyBox.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"mime"
	"net"
	"net/http"
	"net/netip"
	"os"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf8"
)

const (
	upstream    = "http://127.0.0.1:11434"
	model       = "qwen3:4b"
	modelsPath  = "/v1/models"
	chatPath    = "/v1/chat/completions"
	maxRequest  = 64 << 10
	maxResponse = 1 << 20
	maxText     = 8 << 10
)

func addresses(windows, nas string) (netip.AddrPort, netip.Addr, error) {
	local, err1 := netip.ParseAddr(windows)
	peer, err2 := netip.ParseAddr(nas)
	if err1 != nil || err2 != nil || !local.Is4() || !peer.Is4() ||
		!local.IsPrivate() || !peer.IsPrivate() || local == peer {
		return netip.AddrPort{}, netip.Addr{}, errors.New("set HEYBOX_WINDOWS_IP and HEYBOX_NAS_IP to distinct private IPv4 addresses")
	}
	return netip.AddrPortFrom(local, 11435), peer, nil
}

type gateway struct {
	nas    netip.Addr
	client *http.Client
	busy   atomic.Bool
}

func newGateway(nas netip.Addr) *gateway {
	return &gateway{nas: nas, client: &http.Client{
		Transport: &http.Transport{
			Proxy:                  nil,
			DialContext:            (&net.Dialer{Timeout: 2 * time.Second}).DialContext,
			DisableCompression:     true,
			MaxResponseHeaderBytes: 16 << 10,
			IdleConnTimeout:        30 * time.Second,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Timeout:       55 * time.Second,
	}}
}

type message struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

type chatRequest struct {
	Model    string     `json:"model"`
	Messages []message  `json:"messages"`
	Stream   streamFlag `json:"stream,omitempty"`
}

func validText(text string) bool {
	return len(text) <= maxText && strings.TrimSpace(text) != ""
}

func chatBody(w http.ResponseWriter, r *http.Request) (chatRequest, int) {
	contentType, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || contentType != "application/json" || r.Header.Get("Content-Encoding") != "" {
		return chatRequest{}, http.StatusUnsupportedMediaType
	}
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxRequest))
	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		return chatRequest{}, http.StatusRequestEntityTooLarge
	}
	if err != nil || !utf8.Valid(raw) || !json.Valid(raw) {
		return chatRequest{}, http.StatusBadRequest
	}
	var chat chatRequest
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	// HeyBox sends the system prompt, at most four previous turns and a question.
	if decoder.Decode(&chat) != nil || chat.Model != model || len(chat.Messages) < 1 || len(chat.Messages) > 10 {
		return chatRequest{}, http.StatusBadRequest
	}
	for _, m := range chat.Messages {
		if (m.Role != "system" && m.Role != "user" && m.Role != "assistant") || !validText(m.Content) {
			return chatRequest{}, http.StatusBadRequest
		}
	}
	return chat, 0
}

// Construct a new request. Never forward a caller's credentials, headers or URL.
func (g *gateway) open(ctx context.Context, method, path string, body []byte, stream bool) *http.Response {
	req, err := http.NewRequestWithContext(ctx, method, upstream+path, bytes.NewReader(body))
	if err != nil {
		return nil
	}
	req.Header.Set("Content-Type", "application/json")
	if stream {
		req.Header.Set("Accept", "text/event-stream")
	}
	resp, err := g.client.Do(req)
	if err != nil {
		return nil
	}
	if resp.StatusCode != http.StatusOK || resp.ContentLength > maxResponse || resp.Header.Get("Content-Encoding") != "" {
		resp.Body.Close()
		return nil
	}
	return resp
}

func (g *gateway) fetch(ctx context.Context, method, path string, body []byte, out any) bool {
	resp := g.open(ctx, method, path, body, false)
	if resp == nil {
		return false
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxResponse+1))
	return err == nil && len(raw) <= maxResponse && utf8.Valid(raw) && json.Unmarshal(raw, out) == nil
}

func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Type", "application/json")
	peer, err := netip.ParseAddrPort(r.RemoteAddr)
	if err != nil || peer.Addr() != g.nas {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	// No path cleaning, encoded aliases, query parameters or absolute-form URLs.
	list := r.Method == http.MethodGet && r.RequestURI == modelsPath
	if !list && !(r.Method == http.MethodPost && r.RequestURI == chatPath) {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	if !g.busy.CompareAndSwap(false, true) {
		w.WriteHeader(http.StatusTooManyRequests)
		return
	}
	defer g.busy.Store(false)
	if list {
		if r.ContentLength != 0 || len(r.TransferEncoding) != 0 {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()
		var available struct {
			Data []struct{ ID string } `json:"data"`
		}
		if !g.fetch(ctx, http.MethodGet, modelsPath, nil, &available) || available.Data == nil {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		data := []map[string]string{}
		for _, entry := range available.Data {
			if entry.ID == model {
				data = append(data, map[string]string{"id": model, "object": "model"})
				break
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"object": "list", "data": data})
		return
	}
	chat, status := chatBody(w, r)
	if status != 0 {
		w.WriteHeader(status)
		return
	}
	body, _ := json.Marshal(chat)
	if chat.Stream {
		g.stream(w, r, body)
		return
	}
	var reply struct {
		Model   string
		Choices []struct{ Message message }
	}
	if !g.fetch(r.Context(), http.MethodPost, chatPath, body, &reply) ||
		(reply.Model != "" && reply.Model != model) || len(reply.Choices) == 0 ||
		!validText(reply.Choices[0].Message.Content) {
		w.WriteHeader(http.StatusBadGateway)
		return
	}
	answer := visible(reply.Choices[0].Message.Content)
	if !validText(answer) {
		w.WriteHeader(http.StatusBadGateway)
		return
	}
	json.NewEncoder(w).Encode(map[string]any{
		"model": model, "object": "chat.completion",
		"choices": []map[string]any{{"index": 0, "message": message{"assistant", answer}}},
	})
}

func main() {
	local, nas, err := addresses(os.Getenv("HEYBOX_WINDOWS_IP"), os.Getenv("HEYBOX_NAS_IP"))
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
	listener, err := net.Listen("tcp4", local.String())
	if err != nil {
		fmt.Fprintln(os.Stderr, "Unable to bind the configured Windows IPv4 on TCP 11435.")
		os.Exit(1)
	}
	server := &http.Server{
		Handler:                      newGateway(nas),
		DisableGeneralOptionsHandler: true,
		ReadHeaderTimeout:            3 * time.Second,
		ReadTimeout:                  8 * time.Second,
		WriteTimeout:                 65 * time.Second,
		IdleTimeout:                  10 * time.Second,
		MaxHeaderBytes:               8 << 10,
		ErrorLog:                     log.New(io.Discard, "", 0),
	}
	if err := server.Serve(listener); err != nil && !errors.Is(err, http.ErrServerClosed) {
		fmt.Fprintln(os.Stderr, "HeyBox gateway stopped.")
		os.Exit(1)
	}
}
