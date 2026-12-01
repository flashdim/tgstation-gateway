package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestPlayerAssetsRequireAuthentication(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	client, cookie := f.client(t, key)
	for _, path := range []string{"/LGplayer01/index.html", "/LGplayer01/app.js", "/LGplayer01/api/health", "/LGplayer01/api/status"} {
		for _, session := range []string{"", cookie} {
			response := f.request(t, client, session, http.MethodGet, path, nil)
			_ = response.Body.Close()
			if session == "" && response.StatusCode != http.StatusUnauthorized {
				t.Fatalf("%s without session: %d", path, response.StatusCode)
			}
			if session != "" && response.StatusCode == http.StatusUnauthorized {
				t.Fatalf("%s rejected a valid session", path)
			}
		}
	}
	if err := os.Remove(f.store.path); err != nil {
		t.Fatal(err)
	}
	response := f.request(t, client, cookie, http.MethodGet, "/LGplayer01/api/status", nil)
	defer response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("unavailable store: %d", response.StatusCode)
	}
}

func TestPendingStreamCancelledByGrant(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}

	client, cookie := f.client(t, key)
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("join: %d", status)
	}
	connected := make(chan struct{})
	closed := make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := (&websocket.Upgrader{CheckOrigin: testSelkiesOrigin}).Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		close(connected)
		_, _, _ = conn.ReadMessage()
		close(closed)
	}))
	defer upstream.Close()
	slot := f.gateway.slots["LGplayer01"]
	target, _ := url.Parse(upstream.URL)
	slot.mu.Lock()
	slot.upstream = target
	var grant *streamGrant
	for _, grant = range slot.grants {
		break
	}
	slot.mu.Unlock()
	done := make(chan struct{})
	go func() {
		defer close(done)
		headers := http.Header{"Origin": {"https://gateway.test"}, "Cookie": {cookie}}
		conn, response, _ := websocket.DefaultDialer.DialContext(context.Background(), "ws"+strings.TrimPrefix(f.server.URL, "http")+"/LGplayer01/api/websockets", headers)
		if conn != nil {
			_ = conn.Close()
		}
		if response != nil {
			_ = response.Body.Close()
		}
	}()
	select {
	case <-connected:
	case <-time.After(2 * time.Second):
		t.Fatal("upstream not connected")
	}
	grant.cancel()
	for _, signal := range []<-chan struct{}{closed, done} {
		select {
		case <-signal:
		case <-time.After(2 * time.Second):
			t.Fatal("pending stream did not terminate")
		}
	}
}

func TestPendingStreamCancelledByRequest(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	client, cookie := f.client(t, key)
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("join: %d", status)
	}
	connected := make(chan struct{})
	closed := make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := (&websocket.Upgrader{CheckOrigin: testSelkiesOrigin}).Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		close(connected)
		_, _, _ = conn.ReadMessage()
		close(closed)
	}))
	defer upstream.Close()
	slot := f.gateway.slots["LGplayer01"]
	target, _ := url.Parse(upstream.URL)
	slot.mu.Lock()
	slot.upstream = target
	slot.mu.Unlock()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	request := httptest.NewRequest(http.MethodGet, slot.prefix+"api/websockets", nil).WithContext(ctx)
	request.Header.Set("Connection", "Upgrade")
	request.Header.Set("Upgrade", "websocket")
	request.Header.Set("Origin", "https://gateway.test")
	request.Header.Set("Cookie", cookie)
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.gateway.stream(httptest.NewRecorder(), request, slot)
	}()
	select {
	case <-connected:
	case <-time.After(2 * time.Second):
		t.Fatal("upstream not connected")
	}
	cancel()
	for _, signal := range []<-chan struct{}{closed, done} {
		select {
		case <-signal:
		case <-time.After(2 * time.Second):
			t.Fatal("cancelled request left pending stream open")
		}
	}
}

func TestPendingStreamVerdictTimesOut(t *testing.T) {
	f := newGatewayFixture(t, 1)
	_, key, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	client, cookie := f.client(t, key)
	if status, _ := f.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("join: %d", status)
	}
	closed := make(chan struct{})
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := (&websocket.Upgrader{CheckOrigin: testSelkiesOrigin}).Upgrade(w, r, nil)
		if err != nil {
			return
		}
		defer conn.Close()
		_, _, _ = conn.ReadMessage()
		close(closed)
	}))
	defer upstream.Close()
	slot := f.gateway.slots["LGplayer01"]
	target, _ := url.Parse(upstream.URL)
	slot.mu.Lock()
	slot.upstream = target
	slot.mu.Unlock()
	request := httptest.NewRequest(http.MethodGet, slot.prefix+"api/websockets", nil)
	request.Header.Set("Connection", "Upgrade")
	request.Header.Set("Upgrade", "websocket")
	request.Header.Set("Origin", "https://gateway.test")
	request.Header.Set("Cookie", cookie)
	done := make(chan struct{})
	go func() {
		defer close(done)
		f.gateway.stream(httptest.NewRecorder(), request, slot)
	}()
	for _, signal := range []<-chan struct{}{done, closed} {
		select {
		case <-signal:
		case <-time.After(7 * time.Second):
			t.Fatal("unresponsive upstream was not closed")
		}
	}
}
