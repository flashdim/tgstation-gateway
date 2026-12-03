package main

import (
	"crypto/rand"
	"encoding/hex"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const stateMaxAge = 15 * time.Second

// The manager publishes each slot's lifecycle state in the control directory;
// the gateway only ever asks for a resume or marks the slot as in use.
func (g *gateway) slotState(slot *playerSlot) (state, nonce string, fresh bool) {
	path := filepath.Join(g.config.controlDir, "state", slot.name)
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || time.Since(info.ModTime()) > stateMaxAge {
		return "", "", false
	}
	file, err := os.Open(path)
	if err != nil {
		return "", "", false
	}
	defer file.Close()
	buffer := make([]byte, 128)
	n, _ := file.Read(buffer)
	fields := strings.Fields(string(buffer[:n]))
	if len(fields) == 0 {
		return "", "", false
	}
	state = fields[0]
	if len(fields) > 1 {
		nonce = fields[1]
	}
	return state, nonce, true
}

func (g *gateway) slotParked(slot *playerSlot) bool {
	state, _, fresh := g.slotState(slot)
	return fresh && state != "running"
}

// The manager never pauses a slot whose lease is fresh.
func (g *gateway) touchLease(slot *playerSlot) {
	path := filepath.Join(g.config.controlDir, "lease", slot.name)
	file, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY, 0o666)
	if err != nil {
		return
	}
	_ = file.Close()
	now := time.Now()
	_ = os.Chtimes(path, now, now)
}

func (g *gateway) requestWake(slot *playerSlot) (string, error) {
	raw := make([]byte, 16)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	nonce := hex.EncodeToString(raw)
	directory := filepath.Join(g.config.controlDir, "wake")
	temporary := filepath.Join(directory, slot.name+".tmp")
	if err := os.WriteFile(temporary, []byte(nonce), 0o644); err != nil {
		return "", err
	}
	if err := os.Chmod(temporary, 0o644); err != nil {
		_ = os.Remove(temporary)
		return "", err
	}
	if err := os.Rename(temporary, filepath.Join(directory, slot.name)); err != nil {
		_ = os.Remove(temporary)
		return "", err
	}
	return nonce, nil
}

// wakeLocked runs for an authenticated play request on an unowned slot with
// slot.mu held. A zero status means the join may continue.
func (g *gateway) wakeLocked(slot *playerSlot) (map[string]string, int) {
	// Touch before reading the state so the manager's pause check and this
	// read cannot both miss each other.
	g.touchLease(slot)
	state, nonce, fresh := g.slotState(slot)
	if slot.wakeNonce != "" {
		switch {
		case fresh && state == "running" && !slot.quarantined:
			slot.wakeNonce = ""
			return nil, 0
		case fresh && nonce == slot.wakeNonce && (state == "failed" || state == "limit"):
			slot.wakeNonce = ""
			return map[string]string{"state": state}, http.StatusServiceUnavailable
		case time.Since(slot.wakeStarted) > g.config.wakeTimeout:
			slot.wakeNonce = ""
			return map[string]string{"state": "timeout"}, http.StatusServiceUnavailable
		default:
			return g.wakePending(slot), http.StatusAccepted
		}
	}
	if !fresh {
		return map[string]string{"state": "failed"}, http.StatusServiceUnavailable
	}
	if !slot.quarantined && state == "running" {
		return nil, 0
	}
	nonce, err := g.requestWake(slot)
	if err != nil {
		return map[string]string{"state": "failed"}, http.StatusServiceUnavailable
	}
	slot.wakeNonce, slot.wakeStarted = nonce, time.Now()
	return g.wakePending(slot), http.StatusAccepted
}

func (g *gateway) wakePending(slot *playerSlot) map[string]string {
	return map[string]string{
		"state":         "starting",
		"wake_deadline": strconv.FormatInt(slot.wakeStarted.Add(g.config.wakeTimeout).UnixMilli(), 10),
		"server_time":   strconv.FormatInt(time.Now().UnixMilli(), 10),
	}
}
