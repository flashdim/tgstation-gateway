package main

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestLegacyAuthStoreRequiresReset(t *testing.T) {
	for _, withCurrentState := range []bool{false, true} {
		t.Run(map[bool]string{false: "fresh", true: "existing-json"}[withCurrentState], func(t *testing.T) {
			dir := t.TempDir()
			store := &stateStore{path: filepath.Join(dir, "gateway.json")}
			var original []byte
			if withCurrentState {
				if _, _, err := store.issue(); err != nil {
					t.Fatal(err)
				}
				var err error
				original, err = os.ReadFile(store.path)
				if err != nil {
					t.Fatal(err)
				}
			}
			legacy := filepath.Join(dir, "auth.db")
			if err := os.WriteFile(legacy, []byte("legacy"), 0600); err != nil {
				t.Fatal(err)
			}
			if err := store.checkLegacy(); err == nil || !strings.Contains(err.Error(), "reissue keys") {
				t.Fatalf("expected actionable legacy error, got %v", err)
			}
			t.Setenv("GATEWAY_DEPLOYMENT_ID", "test")
			t.Setenv("GATEWAY_PLAY_HOST", "play.example.com")
			t.Setenv("GATEWAY_AUTH_PROXY_IP", "127.0.0.1")
			t.Setenv("GATEWAY_SELKIES_MASTER_SECRET", strings.Repeat("x", 32))
			t.Setenv("GATEWAY_SLOT_COUNT", "1")
			t.Setenv("GATEWAY_AUTH_PORT", "8000")
			t.Setenv("GATEWAY_AUTH_LISTEN", "%")
			for _, command := range []string{"serve", "issue", "rotate", "revoke"} {
				args := []string{command, "--db", store.path}
				if command == "rotate" || command == "revoke" {
					args = append(args, strings.Repeat("a", 22))
				}
				if err := run(args); err == nil || !strings.Contains(err.Error(), "legacy auth store") {
					t.Fatalf("%s did not reject legacy store: %v", command, err)
				}
			}
			if _, _, err := store.issue(); err == nil {
				t.Fatal("issue accepted legacy store")
			}
			if _, err := store.liveSessions(); err == nil {
				t.Fatal("liveSessions accepted legacy store")
			}
			if withCurrentState {
				data, err := os.ReadFile(store.path)
				if err != nil || string(data) != string(original) {
					t.Fatalf("current state changed: %v", err)
				}
			} else if _, err := os.Stat(store.path); !errors.Is(err, os.ErrNotExist) {
				t.Fatalf("unexpected current state: %v", err)
			}
			if err := os.Remove(legacy); err != nil {
				t.Fatal(err)
			}
			if _, _, err := store.issue(); err != nil {
				t.Fatalf("issue after reset: %v", err)
			}
		})
	}
}

func TestLegacyAuthStoreCheckFailsClosed(t *testing.T) {
	dir := t.TempDir()
	store := &stateStore{path: filepath.Join(dir, "gateway.json")}
	if err := os.Symlink(filepath.Join(dir, "missing"), filepath.Join(dir, "auth.db")); err != nil {
		t.Fatal(err)
	}

	if err := store.checkLegacy(); err == nil {
		t.Fatal("dangling legacy symlink was ignored")
	}
	notDir := filepath.Join(dir, "not-a-directory")
	if err := os.WriteFile(notDir, nil, 0600); err != nil {
		t.Fatal(err)
	}
	store.path = filepath.Join(notDir, "gateway.json")
	if err := store.checkLegacy(); err == nil {
		t.Fatal("legacy check failure was ignored")
	}
}

func TestLegacyCLIAcceptsLeadingHyphenClientID(t *testing.T) {
	store := &stateStore{path: filepath.Join(t.TempDir(), "gateway.json")}
	clientID := "-luLqNIS18csNVrZspcYgw"
	key := strings.Repeat("a", 43)
	if err := store.locked(true, func(state *persistentState) error {
		state.Clients[clientID] = clientRecord{KeyHash: tokenHash(key)}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	session, err := store.login(key)
	if err != nil || session == "" {
		t.Fatalf("login failed: %v", err)
	}
	if err := run([]string{"rotate", "--db", store.path, "--", clientID}); err != nil {
		t.Fatal(err)
	}
	if _, ok, err := store.authenticate(session); err != nil || ok {
		t.Fatalf("session survived rotation: ok=%v err=%v", ok, err)
	}
	if err := run([]string{"revoke", "--db", store.path, "--", clientID}); err != nil {
		t.Fatal(err)
	}
	if err := store.locked(false, func(state *persistentState) error {
		if !state.Clients[clientID].Revoked {
			t.Error("client was not revoked")
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
}
