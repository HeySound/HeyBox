// Read-only subset of fn-music-bridge api/internal/api/{upstream,routes,response}.go
// and service/internal/service/{server,mapper,values}.go. AGPL-3.0, 2026-12-28.
package api

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"math/rand/v2"
	"mime"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"
)

const (
	mediaLimit         = 64 << 20
	jsonLimit          = 8 << 20
	badSearch  Problem = "搜索条件无效"
	tooLarge   Problem = "飞牛音乐返回的内容过大"
)

func noRedirect(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }

func sign(req *http.Request, body []byte) {
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Accept-Language", "zh-CN")
	req.Header.Set("authx", NewSigner(defaultSigningPrefix, defaultClientKey).Header(req.Method, req.URL.Path, req.URL.Query(), body, false))
}

func read(resp *http.Response, limit int64) ([]byte, Problem) {
	if resp.ContentLength > limit {
		return nil, tooLarge
	}
	if coding := resp.Header.Get("Content-Encoding"); coding != "" && coding != "identity" {
		return nil, unavailable
	}
	// Most tracks have a declared size. Avoid repeated buffer growth while
	// still withholding stdout until the complete response is validated.
	if resp.ContentLength > 0 {
		data := make([]byte, resp.ContentLength)
		if _, err := io.ReadFull(resp.Body, data); err != nil {
			return nil, unavailable
		}
		return data, ""
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil || len(data) == 0 || (resp.ContentLength >= 0 && int64(len(data)) != resp.ContentLength) {
		return nil, unavailable
	}
	if int64(len(data)) > limit {
		return nil, tooLarge
	}
	return data, ""
}

func envelope(resp *http.Response) (json.RawMessage, Problem) {
	if resp.StatusCode == 401 || resp.StatusCode == 403 {
		return nil, expired
	}
	if resp.StatusCode >= 300 && resp.StatusCode < 400 {
		return nil, unavailable
	}
	raw, problem := read(resp, jsonLimit)
	if problem != "" {
		return nil, problem
	}
	var result struct {
		Code json.RawMessage
		Data json.RawMessage
	}
	if json.Unmarshal(raw, &result) != nil {
		return nil, unavailable
	}
	switch string(result.Code) {
	case "401", "\"401\"", "120001", "\"120001\"":
		return nil, expired
	case "100002", "\"100002\"":
		return nil, badSearch
	case "0", "\"0\"", "200", "\"200\"":
		if resp.StatusCode == 200 && len(result.Data) > 0 && string(result.Data) != "null" {
			return result.Data, ""
		}
	}
	return nil, unavailable
}

func media(resp *http.Response) ([]byte, Problem) {
	kind, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if resp.StatusCode != 200 || !(strings.HasPrefix(kind, "audio/") || kind == "application/ogg" || kind == "application/octet-stream") {
		_, problem := envelope(resp)
		if problem == expired {
			return nil, expired
		}
		return nil, unavailable
	}
	raw, problem := read(resp, mediaLimit)
	if problem != "" {
		return nil, problem
	}
	start := bytes.TrimSpace(raw)
	if len(start) == 0 || bytes.ContainsAny(start[:1], "{<[") {
		return nil, unavailable
	}
	return raw, ""
}

func count(value string, n int) int {
	if i, err := strconv.Atoi(value); err == nil && i > 0 {
		return min(i, 100)
	}
	return n
}

type row map[string]any

func field(item row, keys ...string) string {
	for _, key := range keys {
		switch v := item[key].(type) {
		case string:
			if text := strings.TrimSpace(v); text != "" {
				return text
			}
		case json.Number:
			return v.String()
		}
	}
	return ""
}

func mapItems(data []byte, playlists, shuffle bool, limit int, filter string) ([]row, Problem) {
	var value any
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	if dec.Decode(&value) != nil {
		return nil, unavailable
	}
	if object, ok := value.(map[string]any); ok {
		for _, key := range []string{"list", "items", "tracks", "playlists"} {
			if v, exists := object[key]; exists && v == nil {
				return []row{}, ""
			}
			if list, ok := object[key].([]any); ok {
				value = list
				break
			}
		}
	}
	items, ok := value.([]any)
	if !ok {
		return nil, unavailable
	}
	if shuffle {
		rand.Shuffle(len(items), func(i, j int) { items[i], items[j] = items[j], items[i] })
	}
	result := []row{}
	for _, item := range items {
		track, _ := item.(map[string]any)
		id := field(track, "guid", "id", "trackGUID", "trackGuid", "songId")
		if id == "" {
			continue
		}
		if playlists {
			if name := field(track, "name", "title"); name != "" {
				result = append(result, row{"id": id, "name": name})
			}
		} else {
			title := field(track, "title", "name")
			if title == "" {
				continue
			}
			artists, _ := track["artists"].([]any)
			var names []string
			for _, artist := range artists {
				who, _ := artist.(map[string]any)
				if name := field(who, "name", "title"); name != "" {
					names = append(names, name)
				}
			}
			artist := strings.Join(names, " / ")
			if artist == "" {
				artist = field(track, "artist")
			}
			if filter != "" && !strings.Contains(strings.ToLower(title+" "+artist), strings.ToLower(filter)) {
				continue
			}
			result = append(result, row{"id": id, "title": title, "artist": artist})
		}
		if len(result) >= limit {
			break
		}
	}
	return result, ""
}

func page(size int) url.Values { return url.Values{"page": {"1"}, "size": {strconv.Itoa(size)}} }

// Read cannot use a TCP gateway. Neither the socket nor a route can be
// supplied by the input document. One short-lived client per operation.
func Read(ctx context.Context, socket, token, op string, args map[string]string) ([]byte, Problem) {
	if !ValidToken(token) {
		return nil, expired
	}
	tr := &http.Transport{
		DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
			d := net.Dialer{Timeout: 2 * time.Second}
			return d.DialContext(ctx, "unix", socket)
		},
		DisableCompression: true, DisableKeepAlives: true, MaxResponseHeaderBytes: 64 << 10,
	}
	client := &http.Client{Transport: tr, CheckRedirect: noRedirect}
	defer client.CloseIdleConnections()
	get := func(path string, query url.Values) ([]byte, Problem) {
		req, err := http.NewRequestWithContext(ctx, "GET", "http://unix/music/api/v1"+path, nil)
		if err != nil {
			return nil, unavailable
		}
		req.URL.RawQuery = canonicalQuery(query)
		sign(req, nil)
		req.Header.Set("X-Music-API", "v1")
		req.Header.Set("Cookie", "music-token="+url.QueryEscape(token))
		resp, err := client.Do(req)
		if err != nil {
			return nil, "无法连接本机飞牛音乐，请检查应用和套接字权限"
		}
		defer resp.Body.Close()
		if path == "/track/stream" {
			return media(resp)
		}
		return envelope(resp)
	}

	var path, group, filter string
	key, limit := "song", 100
	var params url.Values
	id := strings.TrimSpace(args["id"])
	if (op == "getPlaylist" || op == "stream") && (id == "" || len(id) > 512) {
		return nil, Invalid
	}
	switch op {
	case "ping":
		path = "/user/me"
	case "search3":
		limit = count(args["songCount"], 30)
		path, group, params = "/search/track", "searchResult3", page(limit)
		q := strings.TrimSpace(args["query"])
		if q == "" || len(q) > 1024 {
			return nil, Invalid
		}
		params.Set("q", q)
	case "getRandomSongs":
		limit = count(args["size"], 30)
		path, group, params = "/track/list", "randomSongs", page(max(100, limit*4))
	case "getStarred2":
		limit = count(args["size"], 100)
		path, group, params = "/favorite-track/list", "starred2", page(limit)
	case "getPlaylists":
		path, group, key, limit = "/playlist/list", "playlists", "playlist", 5000
	case "getPlaylist":
		path, group, key, params = "/track/playlist-detail/list", "playlist", "entry", page(limit)
		params.Set("playlistGUID", id)
	case "stream":
		return get("/track/stream", url.Values{"guid": {id}})
	default:
		return nil, Invalid
	}
	data, problem := get(path, params)
	if op == "search3" && problem == badSearch {
		filter = params.Get("q")
		data, problem = get("/track/list", page(5000))
	}
	if problem != "" {
		return nil, problem
	}
	root := row{"status": "ok", "version": "1.16.1"}
	if group != "" {
		items, problem := mapItems(data, op == "getPlaylists", op == "getRandomSongs", limit, filter)
		if problem != "" {
			return nil, problem
		}
		root[group] = row{key: items}
	}
	result, err := json.Marshal(row{"subsonic-response": root})
	if err != nil || len(result) > 1<<20 {
		return nil, tooLarge
	}
	return result, ""
}
