package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"regexp"
	"strings"
	"unicode/utf8"
)

// Null, numbers and strings must not silently turn streaming on or off.
type streamFlag bool

func (flag *streamFlag) UnmarshalJSON(data []byte) error {
	switch string(data) {
	case "true":
		*flag = true
	case "false":
		*flag = false
	default:
		return errors.New("invalid stream option")
	}
	return nil
}

// Match the speaker's filter for inline reasoning in the content field.
// Dedicated reasoning and tool fields never enter the reconstructed response.
var privateTag = regexp.MustCompile(`(?i)<\s*(/?)\s*(?:think(?:ing)?|analysis|reasoning)\b[^<>]*>`)

func visible(raw string) string {
	var out strings.Builder
	start, depth := 0, 0
	for _, loc := range privateTag.FindAllStringSubmatchIndex(raw, -1) {
		if loc[2] != loc[3] {
			if depth > 0 {
				depth--
			}
			start = loc[1]
		} else {
			if depth == 0 {
				out.WriteString(raw[start:loc[0]])
			}
			depth++
		}
	}
	if depth == 0 {
		out.WriteString(raw[start:])
	}
	return out.String()
}

type chunk struct {
	Model   string
	Error   json.RawMessage
	Usage   json.RawMessage
	Choices []struct {
		Index  int
		Finish string `json:"finish_reason"`
		Delta  *struct {
			Role, Content string
			Tools         json.RawMessage `json:"tool_calls"`
			Function      json.RawMessage `json:"function_call"`
		}
	}
}

// Buffer an incomplete tag across events. Feed only validated deltas to the NAS.
type outputStream struct {
	writer    http.ResponseWriter
	raw, sent string
	finished  bool
	written   int
}

func (s *outputStream) write(data string) bool {
	s.written += len(data)
	if s.written > maxResponse {
		return false
	}
	s.writer.Header().Set("Content-Type", "text/event-stream; charset=utf-8")
	if _, err := io.WriteString(s.writer, data); err != nil {
		return false
	}
	return http.NewResponseController(s.writer).Flush() == nil
}

func (s *outputStream) emit(text string, end bool) bool {
	delta := map[string]string{}
	var finish any
	if end {
		finish = "stop"
	} else {
		delta["content"] = text
		if s.sent == "" {
			delta["role"] = "assistant"
		}
	}
	packet, _ := json.Marshal(map[string]any{
		"model": model, "object": "chat.completion.chunk",
		"choices": []any{map[string]any{"index": 0, "delta": delta, "finish_reason": finish}},
	})
	return s.write("data: " + string(packet) + "\n\n")
}

func (s *outputStream) add(data []byte) bool {
	var event chunk
	if !utf8.Valid(data) || json.Unmarshal(data, &event) != nil || event.Error != nil ||
		(event.Model != "" && event.Model != model) {
		return false
	}
	if len(event.Choices) == 0 {
		return event.Usage != nil
	}
	first := event.Choices[0]
	d := first.Delta
	if s.finished || first.Index != 0 || d == nil ||
		(d.Role != "" && d.Role != "assistant") || (first.Finish != "" && first.Finish != "stop") ||
		d.Tools != nil || d.Function != nil || len(s.raw)+len(d.Content) > maxText {
		return false
	}
	s.finished = first.Finish == "stop"
	if d.Content == "" {
		return true
	}
	s.raw += d.Content
	return s.flush(false)
}

func (s *outputStream) flush(final bool) bool {
	complete := s.raw
	if i := strings.LastIndexByte(complete, '<'); i > strings.LastIndexByte(complete, '>') {
		// Preserve ordinary comparisons such as 1 < 2.
		tail := strings.ToLower(strings.TrimSpace(strings.TrimPrefix(strings.TrimSpace(complete[i+1:]), "/")))
		for _, tag := range []string{"think", "thinking", "analysis", "reasoning"} {
			if strings.HasPrefix(tag, tail) || strings.HasPrefix(tail, tag) {
				complete = complete[:i]
				break
			}
		}
	}
	text := visible(complete)
	// Some servers omit the initial opening tag. Hold the first bare
	// prefix until a sentence boundary, closing tag or end of stream.
	if !final && s.sent == "" && !strings.ContainsAny(text, "。！？!?；;") &&
		!strings.Contains(text, ". ") && !strings.Contains(complete, "</") {
		return true
	}
	if !strings.HasPrefix(text, s.sent) {
		return false
	}
	if len(text) > len(s.sent) && strings.TrimSpace(text) != "" {
		if !s.emit(text[len(s.sent):], false) {
			return false
		}
		s.sent = text
	}
	return true
}

func (s *outputStream) forward(body io.Reader) bool {
	limited := &io.LimitedReader{R: body, N: maxResponse + 1}
	scan := bufio.NewScanner(limited)
	var payload []byte
	size := 0
	for scan.Scan() {
		line := scan.Bytes()
		size += len(line) + 1
		if limited.N <= 0 || size > 64<<10 || !utf8.Valid(line) {
			return false
		}
		if len(line) != 0 {
			key, value, _ := bytes.Cut(line, []byte(":"))
			switch string(key) {
			case "data":
				if len(payload) != 0 {
					payload = append(payload, '\n')
				}
				payload = append(payload, bytes.TrimPrefix(value, []byte(" "))...)
			case "event":
				if string(bytes.TrimSpace(value)) == "error" {
					return false
				}
			}
			continue
		}
		size = 0
		if len(payload) == 0 {
			continue
		}
		if string(bytes.TrimSpace(payload)) == "[DONE]" {
			return s.flush(true) && validText(s.sent) && s.emit("", true) && s.write("data: [DONE]\n\n")
		}
		if !s.add(payload) {
			return false
		}
		payload = payload[:0]
	}
	// EOF, timeout or a partial event must never look like a completed answer.
	return false
}

func (g *gateway) stream(w http.ResponseWriter, r *http.Request, body []byte) {
	resp := g.open(r.Context(), http.MethodPost, chatPath, body, true)
	if resp == nil {
		w.WriteHeader(http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	content, _, err := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	s := outputStream{writer: w}
	if err != nil || content != "text/event-stream" || !s.forward(resp.Body) {
		if s.written == 0 && r.Context().Err() == nil {
			w.WriteHeader(http.StatusBadGateway)
		}
		// After a flush the status is immutable. Closing without [DONE] is a
		// failed turn to HeyBox; never forward the upstream error or retry it.
	}
}
