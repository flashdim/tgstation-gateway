package main

import (
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func onDemandFixture(t *testing.T, slots int) (*gatewayFixture, string) {
	t.Helper()
	f := newGatewayFixture(t, slots)
	dir := t.TempDir()
	for _, name := range []string{"wake", "state", "lease"} {
		if err := os.Mkdir(filepath.Join(dir, name), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	f.gateway.config.onDemand = true
	f.gateway.config.controlDir = dir
	f.gateway.config.wakeTimeout = time.Minute
	return f, dir
}

func writeState(t *testing.T, dir, slot, value string) {
	t.Helper()
	if err := os.WriteFile(filepath.Join(dir, "state", slot), []byte(value+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
}

func wakeNonce(t *testing.T, dir, slot string) string {
	t.Helper()
	data, err := os.ReadFile(filepath.Join(dir, "wake", slot))
	if err != nil {
		t.Fatalf("no wake request for %s: %v", slot, err)
	}
	return string(data)
}

func TestParkedSlotIsResumedOnlyForAuthenticatedPlayRequests(t *testing.T) {
	f, dir := onDemandFixture(t, 2)
	_, key, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	client, cookie := f.client(t, key)
	writeState(t, dir, "LGplayer01", "paused")

	response := f.request(t, client, "", http.MethodPost, "/_gateway/slots/LGplayer01/join", strings.NewReader(`{"intent":"play"}`))
	_ = response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("unauthenticated join: %d", response.StatusCode)
	}
	if status, _ := f.join(t, client, cookie, "LGplayer01", "watch"); status != http.StatusConflict {
		t.Fatalf("watch join: %d", status)
	}
	if _, err := os.Stat(filepath.Join(dir, "wake", "LGplayer01")); err == nil {
		t.Fatal("unauthenticated or watch request woke a slot")
	}

	status, result := f.join(t, client, cookie, "LGplayer01", "play")
	if status != http.StatusAccepted || result["state"] != "starting" {
		t.Fatalf("first join: %d %v", status, result)
	}
	nonce := wakeNonce(t, dir, "LGplayer01")
	if _, err := os.Stat(filepath.Join(dir, "lease", "LGplayer01")); err != nil {
		t.Fatal("join did not mark the slot in use")
	}
	if _, err := os.Stat(filepath.Join(dir, "wake", "LGplayer02")); err == nil {
		t.Fatal("another slot was woken")
	}

	// A second click while starting must not queue another resume.
	if err := os.Remove(filepath.Join(dir, "wake", "LGplayer01")); err != nil {
		t.Fatal(err)
	}
	writeState(t, dir, "LGplayer01", "starting "+nonce)
	if status, _ = f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusAccepted {
		t.Fatalf("join while starting: %d", status)
	}
	if _, err := os.Stat(filepath.Join(dir, "wake", "LGplayer01")); err == nil {
		t.Fatal("pending resume was requested twice")
	}

	writeState(t, dir, "LGplayer01", "running "+nonce)
	status, result = f.join(t, client, cookie, "LGplayer01", "play")
	if status != http.StatusOK || result["role"] != "controller" {
		t.Fatalf("join after resume: %d %v", status, result)
	}
}

func TestResumeFailuresAreReportedAndRetried(t *testing.T) {
	f, dir := onDemandFixture(t, 1)
	_, key, _ := f.store.issue()
	client, cookie := f.client(t, key)
	for _, outcome := range []string{"failed", "limit"} {
		writeState(t, dir, "LGplayer01", "stopped")
		if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusAccepted {
			t.Fatalf("join: %d", status)
		}
		nonce := wakeNonce(t, dir, "LGplayer01")
		_ = os.Remove(filepath.Join(dir, "wake", "LGplayer01"))
		// A stale result for another request is ignored.
		writeState(t, dir, "LGplayer01", outcome+" "+strings.Repeat("0", 32))
		if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusAccepted {
			t.Fatalf("stale %s: %d", outcome, status)
		}
		writeState(t, dir, "LGplayer01", outcome+" "+nonce)
		status, result := f.join(t, client, cookie, "LGplayer01", "play")
		if status != http.StatusServiceUnavailable || result["state"] != outcome {
			t.Fatalf("%s: %d %v", outcome, status, result)
		}
	}
	writeState(t, dir, "LGplayer01", "stopped")
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusAccepted {
		t.Fatalf("retry: %d", status)
	}
	wakeNonce(t, dir, "LGplayer01")

	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	slot.wakeStarted = time.Now().Add(-time.Hour)
	slot.mu.Unlock()
	status, result := f.join(t, client, cookie, "LGplayer01", "play")
	if status != http.StatusServiceUnavailable || result["state"] != "timeout" {
		t.Fatalf("timeout: %d %v", status, result)
	}
}

func TestParkedOwnershipAndStaleStateAndExistingSlot(t *testing.T) {
	f, dir := onDemandFixture(t, 2)
	_, key, _ := f.store.issue()
	client, cookie := f.client(t, key)
	writeState(t, dir, "LGplayer01", "paused")
	writeState(t, dir, "LGplayer02", "running")
	response := f.request(t, client, cookie, http.MethodGet, "/_gateway/ownership", nil)
	defer response.Body.Close()
	var snapshot struct {
		Ownership map[string]string `json:"ownership"`
	}
	if err := json.NewDecoder(response.Body).Decode(&snapshot); err != nil {
		t.Fatal(err)
	}
	if snapshot.Ownership["LGplayer01"] != "parked" || snapshot.Ownership["LGplayer02"] != "free" {
		t.Fatalf("ownership: %v", snapshot.Ownership)
	}

	// A stale state file does not park a healthy slot.
	old := time.Now().Add(-time.Hour)
	if err := os.Chtimes(filepath.Join(dir, "state", "LGplayer01"), old, old); err != nil {
		t.Fatal(err)
	}
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("join with stale state: %d", status)
	}
	// Holding one slot never wakes another.
	writeState(t, dir, "LGplayer02", "paused")
	if status, _ := f.join(t, client, cookie, "LGplayer02", "play"); status != http.StatusConflict {
		t.Fatalf("second slot: %d", status)
	}
	if _, err := os.Stat(filepath.Join(dir, "wake", "LGplayer02")); err == nil {
		t.Fatal("second slot was woken")
	}

	// The lease is renewed while the slot has an owner.
	lease := filepath.Join(dir, "lease", "LGplayer01")
	if err := os.Chtimes(lease, old, old); err != nil {
		t.Fatal(err)
	}
	f.gateway.sweepOnce()
	info, err := os.Stat(lease)
	if err != nil || time.Since(info.ModTime()) > time.Minute {
		t.Fatalf("lease not renewed: %v", err)
	}
}
