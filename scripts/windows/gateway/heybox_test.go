package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"
)

// Exercise the actual Python speaker client, HTTP framing and short-term memory.
// Only this test uses a loopback NAS peer. Both HTTP servers use ephemeral ports.
func TestHeyBoxClient(t *testing.T) {
	python := os.Getenv("HEYBOX_TEST_PYTHON")
	if python == "" {
		t.Skip("set HEYBOX_TEST_PYTHON to a Python 3.12 executable to include client integration")
	}
	var calls atomic.Int32
	g := mockGateway(t, func(w http.ResponseWriter, r *http.Request) {
		call := calls.Add(1)
		if call == 1 && r.Method == http.MethodGet && r.RequestURI == modelsPath {
			io.WriteString(w, `{"data":[{"id":"qwen3:4b"}]}`)
			return
		}
		var in chatRequest
		if r.Method != http.MethodPost || r.RequestURI != chatPath ||
			json.NewDecoder(r.Body).Decode(&in) != nil || in.Model != model ||
			len(in.Messages) != int(call-1)*2 || in.Messages[0].Role != "system" ||
			in.Messages[1] != (message{"user", "我的小猫叫栗子。"}) {
			t.Error("unexpected chat request")
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		if call == 2 {
			io.WriteString(w, `{"choices":[{"message":{"content":"记住了。"}}]}`)
			return
		}
		if call != 3 || in.Messages[2] != (message{"assistant", "记住了。"}) ||
			in.Messages[3] != (message{"user", "小猫叫什么？"}) {
			t.Error("missing history or unexpected follow-up")
		}
		io.WriteString(w, `{"choices":[{"message":{"content":"栗子。"}}]}`)
	})
	g.nas = netip.MustParseAddr("127.0.0.1")
	server := httptest.NewServer(g)
	defer server.Close()
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, python, "-IBS", "-c", `
import json, sys
sys.path.insert(0, sys.argv[1])
from heybox.models import Endpoint, Models
e = Endpoint(sys.argv[2] + "/v1", "qwen3:4b")
assert [m["id"] for m in json.loads(e.list_models())["data"]] == [e.model]
client = Models(e, e, e, "")
try:
    assert client.reply("我的小猫叫栗子。") == "记住了。"
    assert client.reply("小猫叫什么？") == "栗子。"
finally:
    client.reset()
`, root, server.URL)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("HeyBox client: %v, %s", err, out)
	}
	if calls.Load() != 3 {
		t.Fatalf("unexpected call count: %d", calls.Load())
	}
}
