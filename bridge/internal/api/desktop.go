// Adapted for HeyBox from the local desktop.go gateway and fn-music-bridge
// service/api.go. AGPL-3.0, 2026-12-28. No listener, probing or login retry.
package api

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"
)

type Problem string

const (
	Invalid      Problem = "音乐请求参数无效"
	gatewayError Problem = "无法连接飞牛 HTTPS 网关，请检查端口"
	certError    Problem = "网关证书无效或已变化，请重新核对指纹"
	accessError  Problem = "请检查飞牛设备访问码"
	limited      Problem = "尝试过于频繁，请稍后再试"
	loginError   Problem = "飞牛音乐登录失败，请检查账号和密码"
	unavailable  Problem = "无法读取飞牛音乐，请检查服务和曲库权限"
	expired      Problem = "音乐授权已失效，请重新绑定"
)
const (
	verifyPath = "/access_code_verify"
	initPath   = "/music/api/v1/initialization/state"
	loginPath  = "/music/api/v1/user/password-login"
)

var errCertificate = errors.New("certificate mismatch")

func address(port string) string {
	n, err := strconv.Atoi(port)
	if err != nil || n < 1 || n > 65535 || strconv.Itoa(n) != port {
		return ""
	}
	return "127.0.0.1:" + port
}

// An empty pin is reserved for Certificate's TLS-only inspection. A request
// carrying any user input requires an independently confirmed nonempty pin.
func tlsConfig(pin string) (*tls.Config, *string) {
	var observed string
	return &tls.Config{
		MinVersion:         tls.VersionTLS12,
		InsecureSkipVerify: true, // local name may differ; verify validity and pinned SPKI below.
		VerifyConnection: func(state tls.ConnectionState) error {
			if len(state.PeerCertificates) == 0 {
				return errCertificate
			}
			cert := state.PeerCertificates[0]
			hash := sha256.Sum256(cert.RawSubjectPublicKeyInfo)
			spki := hex.EncodeToString(hash[:])
			now := time.Now()
			if now.Before(cert.NotBefore) || now.After(cert.NotAfter) || (pin != "" && pin != spki) {
				return errCertificate
			}
			if pin == "" {
				observed = spki
			}
			return nil
		},
	}, &observed
}

func gatewayFailure(err error) Problem {
	if errors.Is(err, errCertificate) {
		return certError
	}
	return gatewayError
}

func Certificate(ctx context.Context, port string) (string, Problem) {
	addr := address(port)
	if addr == "" {
		return "", Invalid
	}
	cfg, observed := tlsConfig("")
	d := tls.Dialer{Config: cfg, NetDialer: &net.Dialer{Timeout: 5 * time.Second}}
	conn, err := d.DialContext(ctx, "tcp4", addr)
	if err != nil {
		return "", gatewayFailure(err)
	}
	conn.Close()
	return *observed, ""
}

func Login(ctx context.Context, args map[string]string, deviceID string) (string, Problem) {
	addr, pin := address(args["port"]), args["spki"]
	user, password, code := strings.TrimSpace(args["username"]), args["password"], args["accessCode"]
	if addr == "" || len(pin) != 64 || user == "" || password == "" || len(code) > 1024 {
		return "", Invalid
	}
	if _, err := hex.DecodeString(pin); err != nil || strings.ToLower(pin) != pin {
		return "", Invalid
	}
	cfg, _ := tlsConfig(pin)
	tr := &http.Transport{TLSClientConfig: cfg, DisableKeepAlives: true, DisableCompression: true, MaxResponseHeaderBytes: 64 << 10}
	client := &http.Client{Transport: tr, Timeout: 6 * time.Second, CheckRedirect: noRedirect}
	defer client.CloseIdleConnections()

	// Keep endpoints private to this operation. No caller-controlled URLs,
	// headers, path aliases, cookies, upstream proxies or automatic discovery.
	call := func(path string, body []byte) (json.RawMessage, Problem) {
		method := http.MethodGet
		if path == loginPath {
			method = http.MethodPost
		}
		req, err := http.NewRequestWithContext(ctx, method, "https://"+addr+path, bytes.NewReader(body))
		if err != nil {
			return nil, gatewayError
		}
		if code != "" {
			req.Header.Set("X-Access-Code", base64.StdEncoding.EncodeToString([]byte(code)))
			req.Header.Set("X-Access-Source", "app")
		}
		if path != verifyPath {
			sign(req, body)
		}
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		resp, err := client.Do(req)
		if err != nil {
			return nil, gatewayFailure(err)
		}
		defer resp.Body.Close()
		if resp.StatusCode == 429 {
			return nil, limited
		}
		if resp.StatusCode >= 300 && resp.StatusCode < 400 {
			return nil, gatewayError
		}
		if strings.Contains(strings.ToLower(resp.Header.Get("Content-Type")), "text/html") {
			return nil, accessError
		}
		if path == verifyPath {
			if resp.StatusCode == 401 || resp.StatusCode == 403 {
				return nil, accessError
			}
			if resp.StatusCode < 200 || resp.StatusCode >= 300 {
				return nil, gatewayError
			}
			// Some gateways return a failure object under HTTP 200. Never
			// continue to password login after an explicit rejection.
			data, err := io.ReadAll(io.LimitReader(resp.Body, 65537))
			if err != nil || len(data) > 65536 {
				return nil, gatewayError
			}
			data = bytes.TrimSpace(data)
			if len(data) > 0 && data[0] == '{' {
				var check struct {
					OK, Success *bool
					Code        json.RawMessage
				}
				if json.Unmarshal(data, &check) != nil || (check.OK != nil && !*check.OK) ||
					(check.Success != nil && !*check.Success) {
					return nil, accessError
				}
				switch string(check.Code) {
				case "", "0", "\"0\"", "200", "\"200\"":
				default:
					return nil, accessError
				}
			}
			return nil, ""
		}
		if path == initPath && (resp.StatusCode == 401 || resp.StatusCode == 403) {
			return nil, accessError
		}
		data, problem := envelope(resp)
		if problem != "" && path == loginPath {
			return nil, loginError
		}
		return data, problem
	}
	if code != "" {
		if _, problem := call(verifyPath, nil); problem != "" {
			return "", problem
		}
	}
	// A code-free gateway must also return a valid initialization envelope.
	data, problem := call(initPath, nil)
	if problem != "" {
		return "", problem
	}
	var init struct{ Initialized *bool }
	if json.Unmarshal(data, &init) != nil || (init.Initialized != nil && !*init.Initialized) {
		return "", unavailable
	}
	digest := sha256.Sum256([]byte(password))
	payload, _ := json.Marshal(map[string]string{"username": user, "password": hex.EncodeToString(digest[:]), "deviceId": deviceID})
	data, problem = call(loginPath, payload)
	if problem != "" {
		return "", problem
	}
	var result struct{ UserToken string }
	if json.Unmarshal(data, &result) != nil || !ValidToken(result.UserToken) {
		return "", loginError
	}
	return result.UserToken, ""
}

func ValidToken(token string) bool {
	return len(token) > 0 && len(token) <= 8192 && !strings.ContainsAny(token, " \t\r\n\x00")
}
