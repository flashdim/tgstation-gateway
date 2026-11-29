package main

import (
	"encoding/base64"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func revocationSession(t *testing.T, f *gatewayFixture, key, slot string) sessionRecord {
	t.Helper()
	client, cookie := f.client(t, key)
	session, ok := f.gateway.identity(requestWithCookie(cookie))
	if !ok {
		t.Fatal("invalid session")
	}
	if status, _ := f.join(t, client, cookie, slot, "play"); status != http.StatusOK {
		t.Fatalf("join: %d", status)
	}
	return session
}

func TestLogoutKeepsOtherControllerSocket(t *testing.T) {
	f := newGatewayFixture(t, 1)
	owner, key, _ := f.store.issue()
	var sessions []sessionRecord
	var sockets []*websocket.Conn
	for i := 0; i < 2; i++ {
		client, cookie := f.client(t, key)
		session, ok := f.gateway.identity(requestWithCookie(cookie))
		if !ok {
			t.Fatal("invalid session")
		}
		if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
			t.Fatalf("join: %d", status)
		}
		header := http.Header{"Origin": {"https://gateway.test"}, "Cookie": {cookie}}
		socket, _, err := (&websocket.Dialer{Subprotocols: []string{"selkies"}}).Dial(
			"ws"+strings.TrimPrefix(f.server.URL, "http")+"/LGplayer01/api/websockets", header)
		if err != nil {
			t.Fatal(err)
		}
		defer socket.Close()
		if _, message, err := socket.ReadMessage(); err != nil || !authRoleMatches(message, "controller") {
			t.Fatalf("controller verdict: %q, %v", message, err)
		}
		sessions = append(sessions, session)
		sockets = append(sockets, socket)
	}
	f.gateway.revokeSession(sessions[0].ID, owner)
	_ = sockets[0].SetReadDeadline(time.Now().Add(time.Second))
	if _, _, err := sockets[0].ReadMessage(); err == nil {
		t.Fatal("revoked socket remained open")
	} else if timeout, ok := err.(interface{ Timeout() bool }); ok && timeout.Timeout() {
		t.Fatal("revoked socket timed out instead of closing")
	}
	if err := sockets[1].WriteMessage(websocket.TextMessage, []byte("still-connected")); err != nil {
		t.Fatalf("remaining controller disconnected: %v", err)
	}
	waitFor(t, func() bool {
		f.fake.mu.Lock()
		defer f.fake.mu.Unlock()
		for _, message := range f.fake.apiRoles {
			if message == "controller:still-connected" {
				return true
			}
		}
		return false
	})
}

func TestRevocationPreservesOtherController(t *testing.T) {
	for _, sweep := range []bool{false, true} {
		t.Run(map[bool]string{false: "logout", true: "sweep"}[sweep], func(t *testing.T) {
			f := newGatewayFixture(t, 1)
			owner, key, err := f.store.issue()
			if err != nil {
				t.Fatal(err)
			}
			first := revocationSession(t, f, key, "LGplayer01")
			second := revocationSession(t, f, key, "LGplayer01")
			slot := f.gateway.slots["LGplayer01"]
			slot.mu.Lock()
			removed, survivor := slot.grants[first.ID], slot.grants[second.ID]
			slot.mu.Unlock()
			if err := f.store.locked(true, func(state *persistentState) error {
				for hash, session := range state.Sessions {
					if session.ID == first.ID {
						delete(state.Sessions, hash)
					}
				}
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			if sweep {
				f.gateway.sweepOnce()
			} else {
				f.gateway.revokeSession(first.ID, owner)
			}
			slot.mu.Lock()
			defer slot.mu.Unlock()
			if slot.quarantined || slot.owner != owner || slot.grants[second.ID] != survivor || slot.grants[first.ID] != nil {
				t.Fatal("revocation lost the surviving controller or its lease")
			}
			select {
			case <-removed.ctx.Done():
			default:
				t.Fatal("revoked controller was not cancelled")
			}
			select {
			case <-survivor.ctx.Done():
				t.Fatal("surviving controller was cancelled")
			default:
			}
			if len(slot.pendingTokens) != 0 {
				t.Fatal("revoked token was not confirmed")
			}
			f.fake.mu.Lock()
			defer f.fake.mu.Unlock()
			table := f.fake.tables[slot.name]
			if _, ok := table[removed.token]; ok {
				t.Fatal("revoked token remains provisioned")
			}
			if _, ok := table[survivor.token]; !ok {
				t.Fatal("surviving token was removed")
			}
		})
	}
}

func TestSweepCancelsOtherSlotsDuringSlowFence(t *testing.T) {
	for _, storeFailure := range []bool{false, true} {
		t.Run(map[bool]string{false: "revoked", true: "store-failure"}[storeFailure], func(t *testing.T) {
			f := newGatewayFixture(t, 2)
			var grants []*streamGrant
			for _, name := range []string{"LGplayer01", "LGplayer02"} {
				_, key, _ := f.store.issue()
				session := revocationSession(t, f, key, name)
				slot := f.gateway.slots[name]
				slot.mu.Lock()
				grants = append(grants, slot.grants[session.ID])
				slot.mu.Unlock()
			}
			started, unblock := make(chan struct{}), make(chan struct{})
			var once sync.Once
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/LGplayer01/api/tokens" {
					once.Do(func() { close(started) })
					select {
					case <-unblock:
					case <-r.Context().Done():
						return
					}
				}
				f.fake.ServeHTTP(w, r)
			}))
			defer server.Close()
			target, _ := url.Parse(server.URL)
			for _, slot := range f.gateway.slots {
				slot.upstream = target
			}
			if storeFailure {
				f.gateway.store.path = t.TempDir()
			} else if err := f.store.locked(true, func(state *persistentState) error {
				clear(state.Sessions)
				return nil
			}); err != nil {
				t.Fatal(err)
			}
			done := make(chan struct{})
			go func() { f.gateway.sweepOnce(); close(done) }()
			select {
			case <-started:
			case <-time.After(2 * time.Second):
				close(unblock)
				t.Fatal("slow fence did not start")
			}
			select {
			case <-grants[1].ctx.Done():
			case <-time.After(time.Second):
				close(unblock)
				t.Fatal("other slot was not promptly cancelled")
			}
			close(unblock)
			select {
			case <-done:
			case <-time.After(6 * time.Second):
				t.Fatal("sweep did not finish")
			}
		})
	}
}

func TestOverlappingSweepsCancelNewRevocations(t *testing.T) {
	f := newGatewayFixture(t, 2)
	var sessions []sessionRecord
	var grants []*streamGrant
	for _, name := range []string{"LGplayer01", "LGplayer02"} {
		_, key, _ := f.store.issue()
		session := revocationSession(t, f, key, name)
		sessions = append(sessions, session)
		slot := f.gateway.slots[name]
		slot.mu.Lock()
		grants = append(grants, slot.grants[session.ID])
		slot.mu.Unlock()
	}
	started, unblock := make(chan struct{}), make(chan struct{})
	var once sync.Once
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/LGplayer01/api/tokens" {
			once.Do(func() { close(started) })
			select {
			case <-unblock:
			case <-r.Context().Done():
				return
			}
		}
		f.fake.ServeHTTP(w, r)
	}))
	defer server.Close()
	target, _ := url.Parse(server.URL)
	for _, slot := range f.gateway.slots {
		slot.upstream = target
	}
	removeSession := func(id string) {
		t.Helper()
		if err := f.store.locked(true, func(state *persistentState) error {
			for hash, session := range state.Sessions {
				if session.ID == id {
					delete(state.Sessions, hash)
				}
			}
			return nil
		}); err != nil {
			t.Fatal(err)
		}
	}
	removeSession(sessions[0].ID)
	done1, done2 := make(chan struct{}), make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(done1) }()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		close(unblock)
		t.Fatal("slow fence did not start")
	}
	removeSession(sessions[1].ID)
	go func() { f.gateway.sweepOnce(); close(done2) }()
	select {
	case <-grants[1].ctx.Done():
	case <-time.After(time.Second):
		close(unblock)
		t.Fatal("overlapping sweep failed to cancel newly revoked grant")
	}
	close(unblock)
	for _, done := range []<-chan struct{}{done1, done2} {
		select {
		case <-done:
		case <-time.After(6 * time.Second):
			t.Fatal("sweep did not finish")
		}
	}
}

func TestSweepConfirmsRemovedControllerToken(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, _ := f.store.issue()
	session := revocationSession(t, f, key, "LGplayer01")
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	grant := slot.grants[session.ID]
	slot.mu.Unlock()
	var reject atomic.Bool
	probed := make(chan struct{})
	var once sync.Once
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/api/websockets") && !reject.Load() {
			once.Do(func() { close(probed) })
			http.Error(w, "not confirmed", http.StatusServiceUnavailable)
			return
		}
		f.fake.ServeHTTP(w, r)
	}))
	defer server.Close()
	target, _ := url.Parse(server.URL)
	slot.upstream = target
	if err := f.store.locked(true, func(state *persistentState) error {
		clear(state.Sessions)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(done) }()
	select {
	case <-probed:
	case <-time.After(2 * time.Second):
		t.Fatal("revoked token was not probed")
	}
	slot.mu.Lock()
	_, pending := slot.pendingTokens[grant.token]
	quarantined := slot.quarantined
	slot.mu.Unlock()
	if !pending || !quarantined {
		t.Fatal("unconfirmed token did not keep slot quarantined")
	}
	reject.Store(true)
	select {
	case <-done:
	case <-time.After(6 * time.Second):
		t.Fatal("fence did not finish")
	}
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if slot.quarantined || len(slot.pendingTokens) != 0 || slot.owner != "" {
		t.Fatal("confirmed fence did not release slot")
	}
}

func TestRecoveryDoesNotResetReadySlot(t *testing.T) {
	f := newGatewayFixture(t, 2)
	_, key, _ := f.store.issue()
	session := revocationSession(t, f, key, "LGplayer01")
	ready, unavailable := f.gateway.slots["LGplayer01"], f.gateway.slots["LGplayer02"]
	unavailable.mu.Lock()
	unavailable.quarantined = true
	unavailable.upstream, _ = url.Parse("http://127.0.0.1:1")
	unavailable.mu.Unlock()
	for i := 0; i < 2; i++ {
		f.gateway.sweepOnce()
	}
	ready.mu.Lock()
	defer ready.mu.Unlock()
	if ready.owner != session.ClientID || ready.grants[session.ID] == nil || ready.quarantined {
		t.Fatal("recovery reset an active slot")
	}
}

func TestUnconfirmedTokenKeepsSlotQuarantined(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, _ := f.store.issue()
	session := revocationSession(t, f, key, "LGplayer01")
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	token := slot.grants[session.ID].token
	slot.mu.Unlock()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/api/websockets") {
			http.Error(w, "unavailable", http.StatusServiceUnavailable)
			return
		}
		f.fake.ServeHTTP(w, r)
	}))
	defer server.Close()
	slot.upstream, _ = url.Parse(server.URL)
	if err := f.store.locked(true, func(state *persistentState) error {
		clear(state.Sessions)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	f.gateway.sweepOnce()
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if _, ok := slot.pendingTokens[token]; !ok || !slot.quarantined || slot.owner != session.ClientID {
		t.Fatal("unconfirmed token did not prevent reassignment")
	}
}

func TestReplacementTokenMustBeRejectedBeforeRelease(t *testing.T) {
	f := newGatewayFixture(t, 1)
	owner, key, _ := f.store.issue()
	client, cookie := f.client(t, key)
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("first join: %d", status)
	}
	session, ok := f.gateway.identity(requestWithCookie(cookie))
	if !ok {
		t.Fatal("invalid session")
	}
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	old := slot.grants[session.ID]
	slot.mu.Unlock()
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("replacement join: %d", status)
	}
	slot.mu.Lock()
	_, queued := slot.pendingTokens[old.token]
	newGrant := slot.grants[session.ID]
	slot.mu.Unlock()
	if !queued || newGrant == old {
		t.Fatal("replaced token was not queued for confirmation")
	}
	select {
	case <-old.ctx.Done():
	default:
		t.Fatal("replaced grant was not cancelled")
	}

	var allowRejection atomic.Bool
	probed := make(chan struct{})
	var once sync.Once
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/api/websockets") {
			encoded := base64.RawURLEncoding.EncodeToString([]byte(old.token))
			for _, protocol := range websocket.Subprotocols(r) {
				if protocol == "selkies.token."+encoded && !allowRejection.Load() {
					once.Do(func() { close(probed) })
					http.Error(w, "not confirmed", http.StatusServiceUnavailable)
					return
				}
			}
		}
		f.fake.ServeHTTP(w, r)
	}))
	defer server.Close()
	slot.upstream, _ = url.Parse(server.URL)
	result := make(chan int, 1)
	go func() { result <- f.gateway.release(slot, owner) }()
	select {
	case <-probed:
	case status := <-result:
		t.Fatalf("release returned %d without probing replaced token", status)
	case <-time.After(2 * time.Second):
		t.Fatal("release did not probe replaced token")
	}
	slot.mu.Lock()
	_, pending := slot.pendingTokens[old.token]
	quarantined := slot.quarantined
	slot.mu.Unlock()
	if !pending || !quarantined {
		t.Fatal("unconfirmed replacement token did not prevent reassignment")
	}
	allowRejection.Store(true)
	select {
	case status := <-result:
		if status != http.StatusOK {
			t.Fatalf("release after confirmed rejection: %d", status)
		}
	case <-time.After(6 * time.Second):
		t.Fatal("release did not finish")
	}
}

func TestStoreFailureCancelsGrantDuringBlockedProvision(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, _ := f.store.issue()
	first := revocationSession(t, f, key, "LGplayer01")
	_, cookie := f.client(t, key)
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	grant := slot.grants[first.ID]
	slot.mu.Unlock()
	started, unblock := make(chan struct{}), make(chan struct{})
	var once sync.Once
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/LGplayer01/api/tokens" {
			once.Do(func() { close(started) })
			select {
			case <-unblock:
			case <-r.Context().Done():
				return
			}
		}
		f.fake.ServeHTTP(w, r)
	}))
	defer server.Close()
	slot.upstream, _ = url.Parse(server.URL)
	joinDone := make(chan int, 1)
	go func() {
		session, ok := f.gateway.identity(requestWithCookie(cookie))
		if !ok {
			joinDone <- 0
			return
		}
		_, status := f.gateway.join(slot, session, "play")
		joinDone <- status
	}()
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		close(unblock)
		t.Fatal("join did not start provisioning")
	}
	f.gateway.store.path = t.TempDir()
	sweepDone := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(sweepDone) }()
	select {
	case <-grant.ctx.Done():
	case <-time.After(time.Second):
		close(unblock)
		t.Fatal("store failure did not cancel grant during blocked provisioning")
	}
	close(unblock)
	select {
	case status := <-joinDone:
		if status != http.StatusServiceUnavailable {
			t.Fatalf("join succeeded after authority was cancelled: %d", status)
		}
	case <-time.After(6 * time.Second):
		t.Fatal("join did not finish")
	}
	select {
	case <-sweepDone:
	case <-time.After(6 * time.Second):
		t.Fatal("sweep did not finish")
	}
}

func TestSweepRechecksStoreWithoutHoldingSlotLock(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, _ := f.store.issue()
	revocationSession(t, f, key, "LGplayer01")
	if err := f.store.locked(true, func(state *persistentState) error {
		clear(state.Sessions)
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	sweepDone := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(sweepDone) }()
	deadline := time.Now().Add(2 * time.Second)
	for {
		f.gateway.sweepReadMu.Lock()
		version := f.gateway.sweepVersion
		f.gateway.sweepReadMu.Unlock()
		if version != 0 {
			break
		}
		if time.Now().After(deadline) {
			slot.mu.Unlock()
			t.Fatal("sweep did not read authorization state")
		}
		time.Sleep(time.Millisecond)
	}
	storeLocked, unblockStore, storeDone := make(chan struct{}), make(chan struct{}), make(chan error, 1)
	go func() {
		storeDone <- f.store.locked(false, func(*persistentState) error {
			close(storeLocked)
			<-unblockStore
			return nil
		})
	}()
	select {
	case <-storeLocked:
	case <-time.After(2 * time.Second):
		slot.mu.Unlock()
		close(unblockStore)
		t.Fatal("store lock was not acquired")
	}
	slot.mu.Unlock()
	observed := make(chan struct{})
	go func() {
		for {
			slot.mu.Lock()
			version := slot.sweepVersion
			slot.mu.Unlock()
			if version != 0 {
				close(observed)
				return
			}
			time.Sleep(time.Millisecond)
		}
	}()
	select {
	case <-observed:
		close(unblockStore)
	case <-time.After(time.Second):
		close(unblockStore)
		<-storeDone
		<-sweepDone
		t.Fatal("store recheck held the slot lock")
	}
	if err := <-storeDone; err != nil {
		t.Fatal(err)
	}
	select {
	case <-sweepDone:
	case <-time.After(6 * time.Second):
		t.Fatal("sweep did not finish")
	}
}

func TestJoinDoesNotHoldStoreWhileWaitingForAnotherSlot(t *testing.T) {
	f := newGatewayFixture(t, 2)
	_, key, _ := f.store.issue()
	_, cookie := f.client(t, key)
	session, ok := f.gateway.identity(requestWithCookie(cookie))
	if !ok {
		t.Fatal("invalid session")
	}
	target, slow := f.gateway.slots["LGplayer01"], f.gateway.slots["LGplayer02"]
	slow.mu.Lock()
	joinDone := make(chan int, 1)
	go func() {
		_, status := f.gateway.join(target, session, "play")
		joinDone <- status
	}()
	deadline := time.Now().Add(2 * time.Second)
	for {
		if !target.mu.TryLock() {
			break
		}
		target.mu.Unlock()
		if time.Now().After(deadline) {
			slow.mu.Unlock()
			t.Fatal("join did not start")
		}
		time.Sleep(time.Millisecond)
	}
	time.Sleep(50 * time.Millisecond)
	storeDone := make(chan error, 1)
	go func() {
		_, err := f.store.liveSessions()
		storeDone <- err
	}()
	select {
	case err := <-storeDone:
		slow.mu.Unlock()
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(time.Second):
		slow.mu.Unlock()
		<-joinDone
		<-storeDone
		t.Fatal("join held the store while waiting for another slot")
	}
	select {
	case status := <-joinDone:
		if status != http.StatusOK {
			t.Fatalf("join returned %d", status)
		}
	case <-time.After(6 * time.Second):
		t.Fatal("join did not finish")
	}
}

func TestFailedSweepPublishesCancellationBeforeNextRead(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, _ := f.store.issue()
	session := revocationSession(t, f, key, "LGplayer01")
	slot := f.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	grant := slot.grants[session.ID]
	slot.mu.Unlock()
	if err := os.Chmod(f.store.path, 0644); err != nil {
		t.Fatal(err)
	}
	slot.authorityMu.Lock()
	done := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(done) }()
	deadline := time.Now().Add(2 * time.Second)
	for {
		if !f.gateway.sweepReadMu.TryLock() {
			break
		}
		f.gateway.sweepReadMu.Unlock()
		if time.Now().After(deadline) {
			slot.authorityMu.Unlock()
			t.Fatal("sweep did not start")
		}
		time.Sleep(time.Millisecond)
	}
	// Give the state read time to finish; authority publication remains blocked.
	time.Sleep(50 * time.Millisecond)
	if f.gateway.sweepReadMu.TryLock() {
		f.gateway.sweepReadMu.Unlock()
		slot.authorityMu.Unlock()
		<-done
		t.Fatal("another sweep could read before failure cancellation was published")
	}
	if err := os.Chmod(f.store.path, 0600); err != nil {
		slot.authorityMu.Unlock()
		<-done
		t.Fatal(err)
	}
	newerDone := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(newerDone) }()
	select {
	case <-newerDone:
	case <-time.After(time.Second):
		slot.authorityMu.Unlock()
		<-done
		t.Fatal("overlapping sweep was not bounded")
	}
	slot.authorityMu.Unlock()
	select {
	case <-grant.ctx.Done():
	case <-time.After(time.Second):
		t.Fatal("observed store failure did not cancel the grant")
	}
	select {
	case <-done:
	case <-time.After(6 * time.Second):
		t.Fatal("failed sweep did not finish")
	}
	f.gateway.sweepOnce()
}

func TestSupersededRecheckFailureCancelsOtherSlots(t *testing.T) {
	f := newGatewayFixture(t, 2)
	_, key1, _ := f.store.issue()
	_, key2, _ := f.store.issue()
	first := revocationSession(t, f, key1, "LGplayer01")
	second := revocationSession(t, f, key2, "LGplayer02")
	slot1, slot2 := f.gateway.slots["LGplayer01"], f.gateway.slots["LGplayer02"]
	slot2.mu.Lock()
	otherGrant := slot2.grants[second.ID]
	slot2.mu.Unlock()
	if err := f.store.locked(true, func(state *persistentState) error {
		for hash, session := range state.Sessions {
			if session.ID == first.ID {
				delete(state.Sessions, hash)
			}
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	slot1.mu.Lock()
	done := make(chan struct{})
	go func() { f.gateway.sweepOnce(); close(done) }()
	deadline := time.Now().Add(2 * time.Second)
	for {
		f.gateway.sweepReadMu.Lock()
		version := f.gateway.sweepVersion
		f.gateway.sweepReadMu.Unlock()
		if version != 0 {
			break
		}
		if time.Now().After(deadline) {
			slot1.mu.Unlock()
			t.Fatal("sweep did not read state")
		}
		time.Sleep(time.Millisecond)
	}
	locked, unblock := make(chan struct{}), make(chan struct{})
	storeDone := make(chan error, 1)
	go func() {
		storeDone <- f.store.locked(false, func(*persistentState) error {
			close(locked)
			<-unblock
			return nil
		})
	}()
	<-locked
	if err := os.Chmod(f.store.path, 0644); err != nil {
		slot1.mu.Unlock()
		close(unblock)
		t.Fatal(err)
	}
	slot1.mu.Unlock()
	deadline = time.Now().Add(2 * time.Second)
	for {
		slot1.mu.Lock()
		version := slot1.sweepVersion
		if version != 0 {
			slot1.sweepVersion++
			slot1.mu.Unlock()
			break
		}
		slot1.mu.Unlock()
		if time.Now().After(deadline) {
			close(unblock)
			t.Fatal("sweep did not start recheck")
		}
		time.Sleep(time.Millisecond)
	}
	close(unblock)
	if err := <-storeDone; err != nil {
		t.Fatal(err)
	}
	select {
	case <-otherGrant.ctx.Done():
	case <-time.After(2 * time.Second):
		t.Fatal("superseded recheck failure did not cancel another slot")
	}
	select {
	case <-done:
	case <-time.After(6 * time.Second):
		t.Fatal("sweep did not finish")
	}
	if err := os.Chmod(f.store.path, 0600); err != nil {
		t.Fatal(err)
	}
}
