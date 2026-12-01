package main

import (
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
	"time"
)

const sessionLifetime = 24 * time.Hour

var opaqueID = regexp.MustCompile(`^[A-Za-z0-9_-]{22}$`)

type clientRecord struct {
	KeyHash string `json:"key_hash"`
	Revoked bool   `json:"revoked"`
}

type sessionRecord struct {
	ID        string `json:"id"`
	ClientID  string `json:"client_id"`
	ExpiresAt int64  `json:"expires_at"`
	Guest     bool   `json:"guest,omitempty"`
}

type persistentState struct {
	Clients  map[string]clientRecord  `json:"clients"`
	Sessions map[string]sessionRecord `json:"sessions"`
}

type stateStore struct {
	path string
}

func randomToken(size int) (string, error) {
	value := make([]byte, size)
	if _, err := rand.Read(value); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(value), nil
}

func tokenHash(value string) string {
	sum := sha256.Sum256([]byte(value))
	return hex.EncodeToString(sum[:])
}

func (s *stateStore) checkLegacy() error {
	legacyPath := filepath.Join(filepath.Dir(s.path), "auth.db")
	_, err := os.Lstat(legacyPath)
	if err == nil {
		return fmt.Errorf("legacy auth store %s detected; reset auth data and reissue keys as documented in README", legacyPath)
	}
	if !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("cannot check for legacy auth store %s: %w", legacyPath, err)
	}
	return nil
}

func (s *stateStore) locked(update bool, fn func(*persistentState) error) error {
	if err := os.MkdirAll(filepath.Dir(s.path), 0700); err != nil {
		return err
	}
	lock, err := os.OpenFile(s.path+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := lock.Chmod(0600); err != nil {
		return err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); err != nil {
		return err
	}
	defer syscall.Flock(int(lock.Fd()), syscall.LOCK_UN) //nolint:errcheck

	if err := s.checkLegacy(); err != nil {
		return err
	}
	state := persistentState{
		Clients:  make(map[string]clientRecord),
		Sessions: make(map[string]sessionRecord),
	}
	data, err := os.ReadFile(s.path)
	if err == nil {
		info, statErr := os.Lstat(s.path)
		if statErr != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 {
			return errors.New("auth state must be a private regular file")
		}
		if err := json.Unmarshal(data, &state); err != nil {
			return fmt.Errorf("invalid auth state: %w", err)
		}
		if state.Clients == nil || state.Sessions == nil {
			return errors.New("invalid auth state")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if err := fn(&state); err != nil {
		return err
	}
	if !update {
		return nil
	}

	data, err = json.Marshal(state)
	if err != nil {
		return err
	}
	temp, err := os.CreateTemp(filepath.Dir(s.path), ".gateway-state-*")
	if err != nil {
		return err
	}
	tempName := temp.Name()
	defer os.Remove(tempName)
	if err := temp.Chmod(0600); err != nil {
		temp.Close()
		return err
	}
	if _, err := temp.Write(data); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Sync(); err != nil {
		temp.Close()
		return err
	}
	if err := temp.Close(); err != nil {
		return err
	}
	if err := os.Rename(tempName, s.path); err != nil {
		return err
	}
	dir, err := os.Open(filepath.Dir(s.path))
	if err != nil {
		return err
	}
	defer dir.Close()
	return dir.Sync()
}

func (s *stateStore) issue() (string, string, error) {
	clientID, err := randomToken(16)
	if err != nil {
		return "", "", err
	}
	key, err := randomToken(32)
	if err != nil {
		return "", "", err
	}
	err = s.locked(true, func(state *persistentState) error {
		state.Clients[clientID] = clientRecord{KeyHash: tokenHash(key)}
		return nil
	})
	return clientID, key, err
}

func (s *stateStore) change(clientID string, rotate bool) (string, error) {
	if !opaqueID.MatchString(clientID) {
		return "", errors.New("invalid client ID")
	}
	var key string
	var err error
	if rotate {
		key, err = randomToken(32)
		if err != nil {
			return "", err
		}
	}
	err = s.locked(true, func(state *persistentState) error {
		client, ok := state.Clients[clientID]
		if !ok || client.Revoked {
			return errors.New("client not found or revoked")
		}
		if rotate {
			client.KeyHash = tokenHash(key)
			state.Clients[clientID] = client
		} else {
			client.Revoked = true
			state.Clients[clientID] = client
		}
		for hash, session := range state.Sessions {
			if session.ClientID == clientID {
				delete(state.Sessions, hash)
			}
		}
		return nil
	})
	return key, err
}

func (s *stateStore) login(key string) (string, error) {
	if len(key) != 43 {
		return "", nil
	}
	session, err := randomToken(32)
	if err != nil {
		return "", err
	}
	sessionID, err := randomToken(16)
	if err != nil {
		return "", err
	}
	found := false
	err = s.locked(true, func(state *persistentState) error {
		now := time.Now().Unix()
		for hash, record := range state.Sessions {
			if record.ExpiresAt <= now {
				delete(state.Sessions, hash)
			}
		}
		keyHash, _ := hex.DecodeString(tokenHash(key))
		for clientID, client := range state.Clients {
			storedHash, decodeErr := hex.DecodeString(client.KeyHash)
			if !client.Revoked && decodeErr == nil && len(storedHash) == sha256.Size &&
				subtle.ConstantTimeCompare(storedHash, keyHash) == 1 {
				state.Sessions[tokenHash(session)] = sessionRecord{
					ID:        sessionID,
					ClientID:  clientID,
					ExpiresAt: time.Now().Add(sessionLifetime).Unix(),
				}
				found = true
				break
			}
		}
		return nil
	})
	if err != nil || !found {
		return "", err
	}
	return session, nil
}

func (s *stateStore) initGuest() (string, error) {
	token, err := randomToken(32)
	if err != nil {
		return "", err
	}
	id, err := randomToken(16)
	if err != nil {
		return "", err
	}
	err = s.locked(true, func(state *persistentState) error {
		for hash, record := range state.Sessions {
			if record.ExpiresAt <= time.Now().Unix() {
				delete(state.Sessions, hash)
			}
		}
		state.Sessions[tokenHash(token)] = sessionRecord{
			ID: id, ClientID: id, Guest: true,
			ExpiresAt: time.Now().Add(sessionLifetime).Unix(),
		}
		return nil
	})
	return token, err
}

func (state *persistentState) live(record sessionRecord) bool {
	if record.ExpiresAt <= time.Now().Unix() {
		return false
	}
	if record.Guest {
		return record.ID == record.ClientID && opaqueID.MatchString(record.ID)
	}
	client, ok := state.Clients[record.ClientID]
	return ok && !client.Revoked
}

func (s *stateStore) authenticate(session string) (sessionRecord, bool, error) {
	if len(session) != 43 {
		return sessionRecord{}, false, nil
	}
	var result sessionRecord
	found := false
	err := s.locked(false, func(state *persistentState) error {
		record, ok := state.Sessions[tokenHash(session)]
		if !ok || !state.live(record) {
			return nil
		}
		result, found = record, true
		return nil
	})
	return result, found, err
}

func (s *stateStore) withLiveSession(id, clientID string, fn func() error) (bool, error) {
	found := false
	err := s.locked(false, func(state *persistentState) error {
		for _, record := range state.Sessions {
			if record.ID == id && record.ClientID == clientID && state.live(record) {
				found = true
				return fn()
			}
		}
		return nil
	})
	return found, err
}

func (s *stateStore) liveSessions() (map[string]bool, error) {
	live := make(map[string]bool)
	err := s.locked(false, func(state *persistentState) error {
		for hash, record := range state.Sessions {
			if state.live(record) {
				live[record.ID] = true
			} else {
				delete(state.Sessions, hash)
			}
		}
		return nil
	})
	return live, err
}

func (s *stateStore) logout(session string) error {
	if len(session) != 43 {
		return nil
	}
	return s.locked(true, func(state *persistentState) error {
		delete(state.Sessions, tokenHash(session))
		return nil
	})
}
