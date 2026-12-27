// HeyBox token-only storage. Adapted from fn-music-bridge service/internal/service.
// AGPL-3.0, 2026-12-28. All paths are relative to fnOS's private settings root.
package main

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"yinqiao/api/internal/api"
)

const storageError api.Problem = "无法读写音乐授权，请检查应用配置目录权限"

type store struct{ dir, key, session string }

func newStore(root string) store {
	dir := filepath.Join(root, "music")
	return store{dir, filepath.Join(dir, "session.key"), filepath.Join(dir, "session.enc")}
}

func private(path string, max int64) ([]byte, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > max {
		return nil, os.ErrPermission
	}
	return os.ReadFile(path)
}

func (s store) load() (string, api.Problem) {
	if info, err := os.Lstat(s.dir); errors.Is(err, os.ErrNotExist) {
		return "", ""
	} else if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return "", storageError
	}
	encrypted, err := private(s.session, 16384)
	if errors.Is(err, os.ErrNotExist) {
		return "", ""
	}
	if err != nil {
		return "", storageError
	}
	key, err := private(s.key, 32)
	if err != nil || len(key) != 32 {
		return "", storageError
	}
	raw, err := decrypt(key, encrypted)
	if err != nil || !api.ValidToken(string(raw)) {
		return "", "音乐授权不可用，请解绑后重新绑定"
	}
	return string(raw), ""
}

// Only explicit binding or removal can mutate state. Serialize concurrent
// submissions across short-lived helper processes, without a separate lock file.
func (s store) change(ctx context.Context, bind bool, args map[string]string) api.Problem {
	if err := os.Mkdir(s.dir, 0700); err != nil && !errors.Is(err, os.ErrExist) {
		return storageError
	}
	info, err := os.Lstat(s.dir)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return storageError
	}
	dir, err := os.Open(s.dir)
	if err != nil {
		return storageError
	}
	defer dir.Close()
	if syscall.Flock(int(dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		return "音乐绑定正在更新，请稍后再试"
	}
	if !bind {
		for _, name := range []string{s.session, s.key} {
			if err := os.Remove(name); err != nil && !errors.Is(err, os.ErrNotExist) {
				return storageError
			}
		}
		return ""
	}
	key, err := private(s.key, 32)
	fresh := errors.Is(err, os.ErrNotExist)
	if fresh {
		if _, err := os.Lstat(s.session); !errors.Is(err, os.ErrNotExist) {
			return storageError
		}
		key = make([]byte, 32)
		if _, err := rand.Read(key); err != nil {
			return storageError
		}
	} else if err != nil || len(key) != 32 {
		return storageError
	}

	token, problem := api.Login(ctx, args, deviceID(args["username"], key))
	if problem != "" {
		return problem
	}
	data, err := encrypt(key, []byte(token))
	if err != nil {
		return storageError
	}
	if fresh && writeAtomic(s.key, key, 0600) != nil {
		return storageError
	}
	if writeAtomic(s.session, data, 0600) != nil {
		return storageError
	}
	return ""
}

func normalizeUsername(value string) string { return strings.ToLower(strings.TrimSpace(value)) }

func deviceID(username string, installationKey []byte) string {
	digest := hmac.New(sha256.New, installationKey)
	_, _ = digest.Write([]byte("yinqiao-device-v1:" + normalizeUsername(username)))
	return hex.EncodeToString(digest.Sum(nil)[:16])
}
