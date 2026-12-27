// HeyBox music helper. AGPL-3.0, 2026-12-28. A single stdin request,
// a single stdout result, no network listener or background process.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"time"
	"unicode/utf8"

	"yinqiao/api/internal/api"
)

const musicSocket = "/var/run/trim_music.socket"

type request struct {
	Op   string            `json:"op"`
	Args map[string]string `json:"args"`
}

func state(bound bool) []byte {
	b, _ := json.Marshal(map[string]bool{"bound": bound})
	return b
}

func run(in io.Reader, root, socket string) ([]byte, api.Problem) {
	raw, err := io.ReadAll(io.LimitReader(in, 32769))
	if err != nil || len(raw) > 32768 || !utf8.Valid(raw) || !json.Valid(raw) {
		return nil, api.Invalid
	}
	var req request
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if d.Decode(&req) != nil {
		return nil, api.Invalid
	}
	for _, value := range req.Args {
		if len(value) > 8192 {
			return nil, api.Invalid
		}
	}

	timeout := 8 * time.Second
	switch req.Op {
	case "stream":
		timeout = 30 * time.Second
	case "bind":
		timeout = 20 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if req.Op == "certificate" {
		if len(req.Args) != 1 {
			return nil, api.Invalid
		}
		pin, problem := api.Certificate(ctx, req.Args["port"])
		if problem != "" {
			return nil, problem
		}
		out, _ := json.Marshal(map[string]string{"spki": pin})
		return out, ""
	}
	if !filepath.IsAbs(root) || filepath.Clean(root) == "/" {
		return nil, storageError
	}
	vault := newStore(root)
	switch req.Op {
	case "bind", "unbind":
		bind := req.Op == "bind"
		if problem := vault.change(ctx, bind, req.Args); problem != "" {
			return nil, problem
		}
		return state(bind), ""
	case "status", "ping", "search3", "getRandomSongs", "getStarred2", "getPlaylists", "getPlaylist", "stream":
	default:
		return nil, api.Invalid
	}
	token, problem := vault.load()
	if problem != "" {
		return nil, problem
	}
	if req.Op == "status" {
		return state(token != ""), ""
	}
	if token == "" {
		return nil, "请先绑定飞牛音乐"
	}
	data, problem := api.Read(ctx, socket, token, req.Op, req.Args)
	if problem != "" && ctx.Err() == context.DeadlineExceeded {
		return nil, "音乐读取超时"
	}
	return data, problem
}

func execute(in io.Reader, out io.Writer, root, socket string) (code int) {
	defer func() {
		if recover() != nil {
			io.WriteString(out, `{"error":"音乐服务异常"}`)
			code = 1
		}
	}()
	data, problem := run(in, root, socket)
	if problem != "" {
		data, _ = json.Marshal(map[string]api.Problem{"error": problem})
		code = 1
	}
	if _, err := out.Write(data); err != nil {
		return 1
	}
	return code
}

func main() {
	os.Exit(execute(os.Stdin, os.Stdout, os.Getenv("TRIM_PKGETC"), musicSocket))
}
