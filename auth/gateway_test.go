package main

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

type fakeSelkies struct {
	mu                 sync.Mutex
	secret             []byte
	deploy             string
	tables             map[string]map[string]map[string]any
	sessions           map[string]bool
	nextID             int
	apiRoles           []string
	failTokenProvision bool
	sessionResponses   map[string]string
}

func testSelkiesOrigin(r *http.Request) bool {
	return r.Header.Get("Origin") == "https://gateway.test"
}

func newFakeSelkies(secret []byte, deployment string) *fakeSelkies {
	return &fakeSelkies{
		secret: secret, deploy: deployment,
		tables:           make(map[string]map[string]map[string]any),
		sessions:         make(map[string]bool),
		sessionResponses: make(map[string]string),
	}
}

func (f *fakeSelkies) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	slot := ""
	if len(parts) > 0 {
		slot = parts[0]
	}
	if r.URL.Path == "/LGplayer01/api/tokens" || r.URL.Path == "/LGplayer02/api/tokens" {
		slot = strings.Split(strings.Trim(r.URL.Path, "/"), "/")[0]
		if r.Header.Get("Authorization") != "Bearer "+deriveMaster(f.secret, f.deploy, slot) {
			http.Error(w, "bad master token", http.StatusUnauthorized)
			return
		}
		var table map[string]map[string]any
		if json.NewDecoder(r.Body).Decode(&table) != nil {
			http.Error(w, "bad token table", http.StatusBadRequest)
			return
		}
		f.mu.Lock()
		if f.failTokenProvision {
			f.mu.Unlock()
			http.Error(w, "provision failed", http.StatusServiceUnavailable)
			return
		}
		f.tables[slot] = table
		f.mu.Unlock()
		w.WriteHeader(http.StatusOK)
		return
	}
	if strings.HasSuffix(r.URL.Path, "/api/websockets") {
		if r.URL.Query().Get("token") != "" || r.URL.Query().Get("selkies_token") != "" {
			http.Error(w, "URL token forwarded", http.StatusBadRequest)
			return
		}
		var token string
		for _, protocol := range websocket.Subprotocols(r) {
			if encoded, ok := strings.CutPrefix(protocol, "selkies.token."); ok {
				raw, err := base64.RawURLEncoding.DecodeString(encoded)
				if err != nil {
					http.Error(w, "bad token protocol", http.StatusBadRequest)
					return
				}
				token = string(raw)
			}
		}
		f.mu.Lock()
		role := ""
		for _, entry := range f.tables[slot] {
			if entryToken, ok := entry["token"].(string); ok && entryToken == token {
				role, _ = entry["role"].(string)
			}
		}
		if role == "" {
			for tokenValue, entry := range f.tables[slot] {
				if tokenValue == token {
					role, _ = entry["role"].(string)
				}
			}
		}
		f.mu.Unlock()
		if role == "" {
			http.Error(w, "invalid token", http.StatusUnauthorized)
			return
		}
		upgrader := websocket.Upgrader{Subprotocols: []string{"selkies"}, CheckOrigin: testSelkiesOrigin}
		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			return
		}
		f.mu.Lock()
		f.nextID++
		sessionID := fmt.Sprint(f.nextID)
		f.sessions[sessionID] = true
		f.mu.Unlock()
		defer func() {
			_ = conn.Close()
			f.mu.Lock()
			delete(f.sessions, sessionID)
			f.mu.Unlock()
		}()
		verdict, _ := json.Marshal(map[string]string{"role": role, "slot": ""})
		if err := conn.WriteMessage(websocket.TextMessage, append([]byte("AUTH_SUCCESS,"), verdict...)); err != nil {
			_ = conn.Close()
			return
		}
		for {
			_, message, err := conn.ReadMessage()
			if err != nil {
				return
			}
			f.mu.Lock()
			f.apiRoles = append(f.apiRoles, role+":"+string(message))
			f.mu.Unlock()
		}
	}
	if strings.HasSuffix(r.URL.Path, "/api/sessions") {
		if r.URL.Query().Get("token") != "" || r.URL.Query().Get("selkies_token") != "" {
			http.Error(w, "URL token forwarded", http.StatusBadRequest)
			return
		}
		role := ""
		token := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		f.mu.Lock()
		for _, entry := range f.tables[slot] {
			if entryToken, ok := entry["token"].(string); ok && entryToken == token {
				role, _ = entry["role"].(string)
			}
		}
		for tokenValue, entry := range f.tables[slot] {
			if tokenValue == token {
				role, _ = entry["role"].(string)
			}
		}
		f.apiRoles = append(f.apiRoles, role+":api")
		isMaster := r.Header.Get("Authorization") == "Bearer "+deriveMaster(f.secret, f.deploy, slot)
		override, hasOverride := f.sessionResponses[slot]
		sessions := make([]map[string]string, 0, len(f.sessions))
		for sessionID := range f.sessions {
			sessions = append(sessions, map[string]string{"id": sessionID})
		}
		f.mu.Unlock()
		if role == "" && !isMaster {
			http.Error(w, "no role token", http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		if hasOverride {
			_, _ = io.WriteString(w, override)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"sessions": sessions})
		return
	}
	http.NotFound(w, r)
}

type gatewayFixture struct {
	gateway *gateway
	store   *stateStore
	server  *httptest.Server
	fake    *fakeSelkies
	secret  []byte
}

func newGatewayFixture(t *testing.T, slots int) *gatewayFixture {
	t.Helper()
	secret := []byte(strings.Repeat("secret", 8))
	fake := newFakeSelkies(secret, "test")
	upstream := httptest.NewServer(fake)
	t.Cleanup(upstream.Close)
	store := &stateStore{path: t.TempDir() + "/gateway.json"}
	g, err := newGateway(config{
		deployment: "test", host: "gateway.test", origin: "https://gateway.test",
		listen: "127.0.0.1", port: 8000, statePath: store.path,
		proxyIP: net.ParseIP("127.0.0.1"), masterKey: secret, slotCount: slots,
	})
	if err != nil {
		t.Fatal(err)
	}
	upstreamURL, _ := url.Parse(upstream.URL)
	for _, slot := range g.slots {
		slot.upstream = upstreamURL
		slot.mu.Lock()
		if err := g.provisionLocked(slot); err != nil {
			t.Fatal(err)
		}
		slot.quarantined = false
		slot.mu.Unlock()
	}
	server := httptest.NewServer(g.handler())
	t.Cleanup(server.Close)
	return &gatewayFixture{gateway: g, store: store, server: server, fake: fake, secret: secret}
}

func (f *gatewayFixture) client(t *testing.T, key string) (*http.Client, string) {
	t.Helper()
	client := &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	form := url.Values{"key": {key}}
	request, _ := http.NewRequest(http.MethodPost, f.server.URL+"/_gateway/login", strings.NewReader(form.Encode()))
	request.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	request.Header.Set("Origin", "https://gateway.test")
	request.Header.Set("X-Forwarded-Proto", "https")
	response, err := client.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("login status %d", response.StatusCode)
	}
	return client, response.Cookies()[0].String()
}

func (f *gatewayFixture) request(t *testing.T, client *http.Client, cookie, method, route string, body io.Reader) *http.Response {
	t.Helper()
	request, _ := http.NewRequest(method, f.server.URL+route, body)
	request.Header.Set("X-Forwarded-Proto", "https")
	request.Header.Set("Origin", "https://gateway.test")
	request.Header.Set("Cookie", cookie)
	if body != nil {
		request.Header.Set("Content-Type", "application/json")
	}
	response, err := client.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	return response
}

func (f *gatewayFixture) join(t *testing.T, client *http.Client, cookie, slot, intent string) (int, map[string]string) {
	t.Helper()
	body := strings.NewReader(fmt.Sprintf(`{"intent":%q}`, intent))
	response := f.request(t, client, cookie, http.MethodPost, "/_gateway/slots/"+slot+"/join", body)
	defer response.Body.Close()
	var result map[string]string
	_ = json.NewDecoder(response.Body).Decode(&result)
	return response.StatusCode, result
}

func TestOccupancyReportsOnlyAuthenticatedBoundedObservations(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	_, key, err := fixture.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	client, cookie := fixture.client(t, key)
	request := func(cookie, method string) *http.Response {
		t.Helper()
		return fixture.request(t, client, cookie, method, "/_gateway/occupancy", nil)
	}
	response := request("", http.MethodGet)
	response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("unauthenticated occupancy returned %d", response.StatusCode)
	}
	response = request(cookie, http.MethodPost)
	response.Body.Close()
	if response.StatusCode != http.StatusMethodNotAllowed {
		t.Fatalf("POST occupancy returned %d", response.StatusCode)
	}
	check := func(want string) {
		t.Helper()
		response := request(cookie, http.MethodGet)
		defer response.Body.Close()
		body, err := io.ReadAll(response.Body)
		if err != nil || response.StatusCode != http.StatusOK || strings.TrimSpace(string(body)) != want {
			t.Fatalf("occupancy: status=%d body=%s err=%v", response.StatusCode, body, err)
		}
		if response.Header.Get("Cache-Control") != "no-store" {
			t.Fatal("occupancy response must not be cached")
		}
	}
	check(`{"LGplayer01":null,"LGplayer02":null}`)
	fixture.fake.mu.Lock()
	fixture.fake.sessionResponses["LGplayer01"] = `{"sessions":[{"id":"private"}]}`
	fixture.fake.sessionResponses["LGplayer02"] = `{"sessions":[]}`
	fixture.fake.mu.Unlock()
	fixture.gateway.refreshOccupancy()
	check(`{"LGplayer01":true,"LGplayer02":false}`)
	fixture.fake.mu.Lock()
	fixture.fake.sessionResponses["LGplayer01"] = `{"sessions":[null]}`
	fixture.fake.mu.Unlock()
	fixture.gateway.refreshOccupancy()
	check(`{"LGplayer01":null,"LGplayer02":false}`)
	slot := fixture.gateway.slots["LGplayer02"]
	slot.occupancyMu.Lock()
	slot.occupancyUpdated = time.Now().Add(-occupancyMaxAge - time.Second)
	slot.occupancyMu.Unlock()
	check(`{"LGplayer01":null,"LGplayer02":null}`)
	for _, slot := range fixture.gateway.slots {
		slot.mu.Lock()
		if slot.owner != "" || len(slot.grants) != 0 {
			slot.mu.Unlock()
			t.Fatal("occupancy claimed a slot or issued a grant")
		}
		slot.mu.Unlock()
	}
}

func TestOwnershipReportsReconnectCountdownOnlyToItsOwner(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	ownerID, ownerKey, err := fixture.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	_, viewerKey, err := fixture.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	ownerClient, ownerCookie := fixture.client(t, ownerKey)
	viewerClient, viewerCookie := fixture.client(t, viewerKey)
	if status, _ := fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("owner join returned %d", status)
	}
	slot := fixture.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	if slot.owner != ownerID {
		slot.mu.Unlock()
		t.Fatal("slot owner mismatch")
	}
	slot.connectUntil = time.Now().Add(25 * time.Second)
	slot.mu.Unlock()

	type ownershipResponse struct {
		Ownership   map[string]string `json:"ownership"`
		IdleSeconds map[string]*int   `json:"idle_seconds"`
	}
	read := func(client *http.Client, cookie string) ownershipResponse {
		t.Helper()
		response := fixture.request(t, client, cookie, http.MethodGet, "/_gateway/ownership", nil)
		defer response.Body.Close()
		var result ownershipResponse
		if response.StatusCode != http.StatusOK || json.NewDecoder(response.Body).Decode(&result) != nil {
			t.Fatalf("ownership response status %d", response.StatusCode)
		}
		if response.Header.Get("Cache-Control") != "no-store" {
			t.Fatal("ownership response must not be cached")
		}
		return result
	}

	owner := read(ownerClient, ownerCookie)
	if owner.Ownership["LGplayer01"] != "yours" || owner.Ownership["LGplayer02"] != "free" ||
		owner.IdleSeconds["LGplayer01"] == nil || *owner.IdleSeconds["LGplayer01"] < 1 ||
		*owner.IdleSeconds["LGplayer01"] > 25 || owner.IdleSeconds["LGplayer02"] != nil {
		t.Fatalf("unexpected owner status: %#v", owner)
	}
	viewer := read(viewerClient, viewerCookie)
	if viewer.Ownership["LGplayer01"] != "occupied" || viewer.IdleSeconds["LGplayer01"] != nil {
		t.Fatalf("owner countdown leaked to viewer: %#v", viewer)
	}
}

func TestJoinAssignsControllerAndViewerGrantsBySession(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	ownerID, ownerKey, err := fixture.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	viewerID, viewerKey, err := fixture.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	ownerClient, ownerCookie := fixture.client(t, ownerKey)
	viewerClient, viewerCookie := fixture.client(t, viewerKey)

	status, controller := fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play")
	if status != http.StatusOK || controller["role"] != "controller" || controller["stream_path"] != "/LGplayer01/" {
		t.Fatalf("unexpected controller grant: %d %#v", status, controller)
	}
	status, viewer := fixture.join(t, viewerClient, viewerCookie, "LGplayer01", "watch")
	if status != http.StatusOK || viewer["role"] != "viewer" {
		t.Fatalf("unexpected viewer grant: %d %#v", status, viewer)
	}

	ownerSession, ok := fixture.gateway.identity(requestWithCookie(ownerCookie))
	if !ok || ownerSession.ClientID != ownerID {
		t.Fatal("owner identity mismatch")
	}
	viewerSession, ok := fixture.gateway.identity(requestWithCookie(viewerCookie))
	if !ok || viewerSession.ClientID != viewerID {
		t.Fatal("viewer identity mismatch")
	}
	slot := fixture.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	ownerGrant := slot.grants[ownerSession.ID]
	viewerGrant := slot.grants[viewerSession.ID]
	if ownerGrant.role != "controller" || viewerGrant.role != "viewer" || ownerGrant.token == viewerGrant.token {
		t.Fatal("grant scope or role mismatch")
	}
	slot.mu.Unlock()
	fixture.fake.mu.Lock()
	defer fixture.fake.mu.Unlock()
	for _, want := range []string{ownerGrant.token, viewerGrant.token} {
		if _, ok := fixture.fake.tables["LGplayer01"][want]; !ok {
			t.Fatal("Selkies token table did not contain the grant token")
		}
	}
}

func TestViewerCannotClaimFreeSlotOrUsePrivilegedAPIs(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	_, key, _ := fixture.store.issue()
	client, cookie := fixture.client(t, key)
	if status, _ := fixture.join(t, client, cookie, "LGplayer01", "watch"); status != http.StatusConflict {
		t.Fatalf("watch claimed a free slot: %d", status)
	}
	fixture.join(t, client, cookie, "LGplayer01", "play")
	otherKeyID, otherKey, _ := fixture.store.issue()
	_ = otherKeyID
	viewer, viewerCookie := fixture.client(t, otherKey)
	fixture.join(t, viewer, viewerCookie, "LGplayer01", "watch")
	response := fixture.request(t, viewer, viewerCookie, http.MethodGet, "/LGplayer01/api/files/", nil)
	defer response.Body.Close()
	if response.StatusCode != http.StatusForbidden {
		t.Fatalf("viewer file listing returned %d", response.StatusCode)
	}
	for _, route := range []string{
		"/LGplayer01/api/tokens",
		"/LGplayer01/api/switch",
		"/LGplayer01/../LGplayer01/api/files/",
		"/LGplayer02/api/sessions",
	} {
		response := fixture.request(t, viewer, viewerCookie, http.MethodGet, route, nil)
		response.Body.Close()
		if response.StatusCode == http.StatusOK {
			t.Fatalf("unauthorized API path %s returned success", route)
		}
	}
}

func TestWebSocketRoleCannotBeForgedAndReleaseClosesEstablishedSocket(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	_, ownerKey, _ := fixture.store.issue()
	_, viewerKey, _ := fixture.store.issue()
	ownerClient, ownerCookie := fixture.client(t, ownerKey)
	viewerClient, viewerCookie := fixture.client(t, viewerKey)
	fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play")
	fixture.join(t, viewerClient, viewerCookie, "LGplayer01", "watch")

	dial := func(cookie, forged string) (*websocket.Conn, string, error) {
		header := http.Header{
			"Origin":            []string{"https://gateway.test"},
			"X-Forwarded-Proto": []string{"https"},
			"Cookie":            []string{cookie},
			"X-Gateway-Role":    []string{"controller"},
			"Authorization":     []string{"******"},
		}
		dialer := websocket.Dialer{Subprotocols: []string{"selkies", "selkies.token." + base64.RawURLEncoding.EncodeToString([]byte(forged))}}
		conn, response, err := dialer.Dial("ws"+strings.TrimPrefix(fixture.server.URL, "http")+"/LGplayer01/api/websockets?token=forged&selkies_token=forged", header)
		if err != nil && response != nil && response.Body != nil {
			body, _ := io.ReadAll(response.Body)
			return conn, fmt.Sprintf("%d %s", response.StatusCode, body), err
		}
		if response != nil && response.Body != nil {
			response.Body.Close()
		}
		return conn, "", err
	}
	viewerConn, detail, err := dial(viewerCookie, "forged-token")
	if err != nil {
		t.Fatalf("viewer should be able to watch: %v (%s)", err, detail)
	}
	defer viewerConn.Close()
	_, message, err := viewerConn.ReadMessage()
	if err != nil || !authRoleMatches(message, "viewer") {
		t.Fatalf("Selkies role was not viewer: %q, %v", message, err)
	}
	controllerConn, _, err := dial(ownerCookie, "forged-token")
	if err != nil {
		t.Fatalf("controller WebSocket failed: %v", err)
	}
	defer controllerConn.Close()
	_, message, err = controllerConn.ReadMessage()
	if err != nil || !authRoleMatches(message, "controller") {
		t.Fatalf("Selkies role was not controller: %q, %v", message, err)
	}
	if err := controllerConn.WriteMessage(websocket.TextMessage, []byte("controller-input")); err != nil {
		t.Fatal(err)
	}
	waitFor(t, func() bool {
		fixture.fake.mu.Lock()
		defer fixture.fake.mu.Unlock()
		for _, message := range fixture.fake.apiRoles {
			if message == "controller:controller-input" {
				return true
			}
		}
		return false
	})
	response := fixture.request(t, ownerClient, ownerCookie, http.MethodPost, "/slots/LGplayer01/release", strings.NewReader("{}"))
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("release returned %d", response.StatusCode)
	}
	assertWebSocketClosed(t, controllerConn, 2*time.Second, "established controller socket survived release")
	assertWebSocketClosed(t, viewerConn, 2*time.Second, "established viewer socket survived release")
	slot := fixture.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if slot.owner != "" || slot.quarantined {
		t.Fatal("slot was not safely released after stream teardown")
	}
}

func TestFailedControllerGrantProvisioningClosesViewerStreams(t *testing.T) {
	fixture := newGatewayFixture(t, 1)
	_, ownerKey, _ := fixture.store.issue()
	_, viewerKey, _ := fixture.store.issue()
	ownerClient, ownerCookie := fixture.client(t, ownerKey)
	viewerClient, viewerCookie := fixture.client(t, viewerKey)
	fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play")
	fixture.join(t, viewerClient, viewerCookie, "LGplayer01", "watch")

	viewerSession, ok := fixture.gateway.identity(requestWithCookie(viewerCookie))
	if !ok {
		t.Fatal("viewer session was not valid")
	}
	slot := fixture.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	viewerToken := slot.grants[viewerSession.ID].token
	slot.mu.Unlock()
	header := http.Header{
		"Origin":            []string{"https://gateway.test"},
		"Cookie":            []string{viewerCookie},
		"X-Forwarded-Proto": []string{"https"},
	}
	dialer := websocket.Dialer{Subprotocols: []string{
		"selkies",
		"selkies.token." + base64.RawURLEncoding.EncodeToString([]byte(viewerToken)),
	}}
	viewerConn, _, err := dialer.Dial(
		"ws"+strings.TrimPrefix(fixture.server.URL, "http")+"/LGplayer01/api/websockets",
		header,
	)
	if err != nil {
		t.Fatalf("viewer WebSocket failed: %v", err)
	}
	defer viewerConn.Close()
	if _, _, err := viewerConn.ReadMessage(); err != nil {
		t.Fatalf("viewer did not receive Selkies role verdict: %v", err)
	}

	fixture.fake.mu.Lock()
	fixture.fake.failTokenProvision = true
	fixture.fake.mu.Unlock()
	if status, _ := fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play"); status != http.StatusServiceUnavailable {
		t.Fatalf("failed controller grant provisioning returned %d", status)
	}
	slot.mu.Lock()
	quarantined, grants := slot.quarantined, len(slot.grants)
	slot.mu.Unlock()
	if !quarantined || grants != 0 {
		t.Fatalf("failed provisioning left slot accessible: quarantined=%t grants=%d", quarantined, grants)
	}
	assertWebSocketClosed(t, viewerConn, 2*time.Second, "viewer stream survived failed controller grant provisioning")
}

func TestModifiedPathsAndForgedHeadersDoNotGrantAccess(t *testing.T) {
	fixture := newGatewayFixture(t, 2)
	_, ownerKey, _ := fixture.store.issue()
	_, otherKey, _ := fixture.store.issue()
	ownerClient, ownerCookie := fixture.client(t, ownerKey)
	otherClient, otherCookie := fixture.client(t, otherKey)
	fixture.join(t, ownerClient, ownerCookie, "LGplayer01", "play")
	response := fixture.request(t, otherClient, otherCookie, http.MethodGet, "/LGplayer01/api/sessions?token=forged", nil)
	response.Body.Close()
	if response.StatusCode != http.StatusForbidden {
		t.Fatalf("forged query token granted access: %d", response.StatusCode)
	}
	response = fixture.request(t, ownerClient, ownerCookie, http.MethodGet, "/LGplayer01/api/sessions?token=forged&selkies_token=forged", nil)
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("owner API request with forged URL tokens returned %d", response.StatusCode)
	}
	response = fixture.request(t, otherClient, "", http.MethodGet, "/LGplayer01/api/sessions", nil)
	response.Body.Close()
	if response.StatusCode != http.StatusUnauthorized {
		t.Fatalf("forged identity headers bypassed authentication: %d", response.StatusCode)
	}
}

func TestRevokedSessionCannotMintGrantAndLogoutFailsClosed(t *testing.T) {
	fixture := newGatewayFixture(t, 1)
	_, key, _ := fixture.store.issue()
	client, cookie := fixture.client(t, key)
	session, ok := fixture.gateway.identity(requestWithCookie(cookie))
	if !ok {
		t.Fatal("login session was not valid")
	}
	response := fixture.request(t, client, cookie, http.MethodPost, "/_gateway/logout", nil)
	response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Fatalf("logout returned %d", response.StatusCode)
	}
	if _, status := fixture.gateway.join(fixture.gateway.slots["LGplayer01"], session, "play"); status != http.StatusUnauthorized {
		t.Fatalf("revoked session minted a grant: %d", status)
	}

	_, key, _ = fixture.store.issue()
	_, cookie = fixture.client(t, key)
	fixture.gateway.store.path = t.TempDir()
	response = fixture.request(t, client, cookie, http.MethodPost, "/_gateway/logout", nil)
	response.Body.Close()
	if response.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("logout reported success while state was unavailable: %d", response.StatusCode)
	}
}

func TestAuthorizationStoreFailureFencesStreamsAndQuarantinesSlots(t *testing.T) {
	fixture := newGatewayFixture(t, 1)
	_, key, _ := fixture.store.issue()
	client, cookie := fixture.client(t, key)
	if status, _ := fixture.join(t, client, cookie, "LGplayer01", "play"); status != http.StatusOK {
		t.Fatalf("controller join returned %d", status)
	}
	header := http.Header{
		"Origin": []string{"https://gateway.test"},
		"Cookie": []string{cookie},
	}
	streamURL := "ws" + strings.TrimPrefix(fixture.server.URL, "http") + "/LGplayer01/api/websockets"
	connection, _, err := (&websocket.Dialer{Subprotocols: []string{"selkies"}}).Dial(streamURL, header)
	if err != nil {
		t.Fatalf("controller WebSocket failed: %v", err)
	}
	defer connection.Close()
	if _, message, err := connection.ReadMessage(); err != nil || !authRoleMatches(message, "controller") {
		t.Fatalf("controller role was not confirmed: %q, %v", message, err)
	}

	statePath := fixture.gateway.store.path
	fixture.gateway.store.path = t.TempDir()
	fixture.gateway.sweepOnce()
	assertWebSocketClosed(t, connection, time.Second, "established stream remained open while authorization state was unavailable")
	slot := fixture.gateway.slots["LGplayer01"]
	slot.mu.Lock()
	if !slot.quarantined || len(slot.grants) != 0 || len(slot.connections) != 0 {
		details := fmt.Sprintf("owner=%q quarantine=%t grants=%d connections=%d pending=%d",
			slot.owner, slot.quarantined, len(slot.grants), len(slot.connections), len(slot.pendingTokens))
		slot.mu.Unlock()
		fixture.fake.mu.Lock()
		sessions := fmt.Sprint(fixture.fake.sessions)
		apiRoles := fmt.Sprint(fixture.fake.apiRoles)
		fixture.fake.mu.Unlock()
		t.Fatalf("authorization failure did not fence and quarantine the slot: %s sessions=%s api=%s",
			details, sessions, apiRoles)
	}
	slot.mu.Unlock()
	fixture.fake.mu.Lock()
	tokenCount := len(fixture.fake.tables["LGplayer01"])
	fixture.fake.mu.Unlock()
	if tokenCount != 0 {
		t.Fatalf("Selkies still had %d authorized tokens", tokenCount)
	}

	fixture.gateway.store.path = statePath
	fixture.gateway.sweepOnce()
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if slot.quarantined {
		t.Fatal("slot remained quarantined after authorization state recovered and fencing succeeded")
	}
}

func assertWebSocketClosed(t *testing.T, conn *websocket.Conn, timeout time.Duration, message string) {
	t.Helper()
	if err := conn.SetReadDeadline(time.Now().Add(timeout)); err != nil {
		t.Fatalf("setting WebSocket read deadline: %v", err)
	}
	_, _, err := conn.ReadMessage()
	var netErr net.Error
	if err == nil || (errors.As(err, &netErr) && netErr.Timeout()) {
		t.Fatalf("%s: %v", message, err)
	}
}

func requestWithCookie(value string) *http.Request {
	request, _ := http.NewRequest(http.MethodGet, "https://gateway.test/", nil)
	request.Header.Set("Cookie", value)
	return request
}

func waitFor(t *testing.T, predicate func() bool) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if predicate() {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("condition was not met before deadline")
}
