package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestBearerRejectsAmbiguousCredentials(t *testing.T) {
	f := newGatewayFixture(t, 1)
	token, err := f.store.initGuest()
	if err != nil {
		t.Fatal(err)
	}
	for _, headers := range []http.Header{
		{"Authorization": {"Basic " + token}},
		{"Authorization": {"Bearer"}},
		{"Authorization": {"Bearer " + token, "Bearer " + token}},
		{"Authorization": {"Bearer " + strings.Repeat("x", 43)}},
		{"Connection": {"Upgrade"}, "Upgrade": {"websocket"},
			"Sec-Websocket-Protocol": {"selkies, gateway.token." + token + ", gateway.token." + token}},
	} {
		r := httptest.NewRequest("GET", "/_gateway/ownership", nil)
		r.Header = headers
		r.AddCookie(&http.Cookie{Name: sessionCookie, Value: token})
		if _, ok := f.gateway.identity(r); ok {
			t.Fatalf("ambiguous/invalid credentials fell back to cookie: %v", headers)
		}
	}
}

func TestGuestWebSocketUsesSessionBoundGrant(t *testing.T) {
	f := newGatewayFixture(t, 1)
	token, err := f.store.initGuest()
	if err != nil {
		t.Fatal(err)
	}
	other, err := f.store.initGuest()
	if err != nil {
		t.Fatal(err)
	}
	record, _, _ := f.store.authenticate(token)
	if _, status := f.gateway.join(f.gateway.slots["LGplayer01"], record, "play"); status != 200 {
		t.Fatalf("guest join: %d", status)
	}
	for _, bearer := range []string{token, other} {
		dialer := websocket.Dialer{Subprotocols: []string{"selkies", "gateway.token." + bearer}}
		conn, response, err := dialer.Dial(
			"ws"+strings.TrimPrefix(f.server.URL, "http")+"/LGplayer01/api/websockets",
			http.Header{"Origin": {"https://gateway.test"}})
		if response != nil {
			response.Body.Close()
		}
		if bearer == other {
			if err == nil || response == nil || response.StatusCode != 403 {
				t.Fatal("guest without a grant connected to another guest's stream")
			}
			continue
		}
		if err != nil {
			t.Fatal(err)
		}
		if conn.Subprotocol() != "selkies" {
			t.Fatal("guest token echoed as selected subprotocol")
		}
		_, verdict, err := conn.ReadMessage()
		conn.Close()
		if err != nil || !authRoleMatches(verdict, "controller") {
			t.Fatalf("guest stream role: %s, %v", verdict, err)
		}
	}
}

func TestGuestBrowserFlow(t *testing.T) {
	if os.Getenv("GATEWAY_TEST_BROWSER") == "" {
		t.Skip("Set GATEWAY_TEST_BROWSER to a Chromium executable; requires Python playwright")
	}
	f := newGatewayFixture(t, 1)
	root, err := filepath.Abs("..")
	if err != nil {
		t.Fatal(err)
	}
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/LGplayer01/index.html":
			w.Header().Set("Content-Type", "text/html")
			io.WriteString(w, `<!doctype html><html><head><script src="app.js"></script></head><body>Fixture</body></html>`)
		case "/LGplayer01/app.js":
			w.Header().Set("Content-Type", "text/javascript")
			if r.Header.Get("Range") == "bytes=0-5" {
				w.Header().Set("Content-Range", "bytes 0-5/6")
				w.WriteHeader(http.StatusPartialContent)
				io.WriteString(w, "ranged")
				return
			}
			io.WriteString(w, `
	fetch("api/sessions").then(r => {window.fixtureHTTP = r.status;});
	const xhr = new XMLHttpRequest();
	xhr.open("GET", "api/sessions");
	xhr.onload = () => {window.fixtureXHR = xhr.status;};
	xhr.send();
	const socketURL = location.origin.replace(/^http/, "ws") + location.pathname + "api/websockets";
	const received = (data, protocol) => {
	  window.fixtureRole = JSON.parse(data.split(",").slice(1).join(",")).role;
	  window.fixtureProtocol = protocol;
	};
	if (window.fixtureUseWorker) {
	  const source = 'onmessage = e => { const ws = new WebSocket(e.data.url, e.data.protocols); ' +
	    'ws.onmessage = m => postMessage({data: m.data, protocol: ws.protocol}); };';
	  const worker = new Worker(URL.createObjectURL(new Blob([source], {type: "text/javascript"})));
	  worker.onmessage = event => received(event.data.data, event.data.protocol);
	  worker.postMessage({type: "open", url: socketURL, primary: true, protocols: ["selkies"]});
	} else {
	  const ws = new WebSocket(socketURL, ["selkies"]);
	  ws.onmessage = event => received(event.data, ws.protocol);
	}`)
		default:
			r.Header.Set("Origin", "https://gateway.test")
			f.fake.ServeHTTP(w, r)
		}
	}))
	defer upstream.Close()
	f.gateway.slots["LGplayer01"].upstream, _ = url.Parse(upstream.URL)
	files := http.FileServer(http.Dir(filepath.Join(root, "landing")))
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/slots.js" {
			w.Header().Set("Content-Type", "text/javascript")
			io.WriteString(w, `window.GATEWAY_AUTH_ENABLED = true; window.GATEWAY_SLOTS = [{account:"LGplayer01",url:"/LGplayer01/"}];`)
		} else if strings.HasPrefix(r.URL.Path, "/_gateway/") || strings.HasPrefix(r.URL.Path, "/api/") ||
			strings.HasPrefix(r.URL.Path, "/LGplayer") {
			f.gateway.handler().ServeHTTP(w, r)
		} else {
			files.ServeHTTP(w, r)
		}
	}))
	defer server.Close()
	f.gateway.config.origin = server.URL
	f.gateway.upgrader.CheckOrigin = func(r *http.Request) bool { return r.Header.Get("Origin") == server.URL }
	_, legacyKey, err := f.store.issue()
	if err != nil {
		t.Fatal(err)
	}
	legacyToken, err := f.store.login(legacyKey)
	if err != nil {
		t.Fatal(err)
	}
	script := `
import os
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=os.environ["GATEWAY_TEST_BROWSER"], args=["--no-sandbox"])
    context = browser.new_context()
    first, second = context.new_page(), context.new_page()
    for page in (first, second):
        page.set_default_timeout(10000)
        page.on("pageerror", lambda error: print("Page error:", error, flush=True))
        page.on("console", lambda message: print("Console:", message.text, flush=True) if message.type == "error" else None)
        page.on("response", lambda response: print("HTTP:", response.status, response.url, flush=True) if response.status >= 400 else None)
        page.on("requestfailed", lambda request: print("Failed:", request.url, request.failure, flush=True))
        page.goto(os.environ["GATEWAY_TEST_URL"])
        page.wait_for_function("document.querySelector('.slot')?.disabled === false")
    second.add_init_script("window.fixtureUseWorker = true")
    key = "sessionStorage.getItem('gateway_session_token')"
    assert first.evaluate(key) != second.evaluate(key)
    assert not context.cookies()
    for page, role in ((first, "controller"), (second, "viewer")):
        page.locator(".slot").dispatch_event("click")
        try:
            page.wait_for_function("window.fixtureRole === '" + role + "'")
        except Exception:
            print("Player document:", page.url, page.content(), flush=True)
            raise
        page.wait_for_function("window.fixtureHTTP === 200 && window.fixtureXHR === 200")
        assert page.evaluate("window.fixtureProtocol") == "selkies"
    assert first.evaluate("fetch('app.js', {headers: {Range: 'bytes=0-5'}}).then(async r => [r.status, await r.text()])") == [206, "ranged"]
    cdp = context.new_cdp_session(first)
    cdp.send("ServiceWorker.enable")
    cdp.send("ServiceWorker.stopAllWorkers")
    assert first.evaluate("fetch('api/sessions').then(r => r.status)") == 200
    first.reload()
    first.wait_for_function("window.fixtureRole === 'controller'")
    second.goto(os.environ["GATEWAY_TEST_URL"])
    second.wait_for_function("document.querySelector('.slot-status')?.textContent === 'Slot is [IN USE]'")
    legacy = context.new_page()
    legacy.set_extra_http_headers({"Cookie": os.environ["GATEWAY_TEST_LEGACY_COOKIE"]})
    legacy.goto(os.environ["GATEWAY_TEST_URL"])
    legacy.wait_for_function("document.querySelector('.slot')?.disabled === false")
    legacy.locator(".slot").dispatch_event("click")
    legacy.wait_for_function("window.fixtureRole === 'viewer' && window.fixtureHTTP === 200 && window.fixtureXHR === 200")
    browser.close()
`
	cmd := exec.Command("python3", "-c", script)
	cmd.Env = append(os.Environ(), "GATEWAY_TEST_URL="+server.URL,
		"GATEWAY_TEST_LEGACY_COOKIE="+sessionCookie+"="+legacyToken)
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("browser guest flow: %v\n%s", err, output)
	}
}
func TestGuestTokensPersistAndExpire(t *testing.T) {
	store := &stateStore{path: t.TempDir() + "/gateway.json"}
	first, err := store.initGuest()
	if err != nil {
		t.Fatal(err)
	}
	second, err := store.initGuest()
	if err != nil {
		t.Fatal(err)
	}
	if len(first) != 43 || first == second {
		t.Fatal("guest tokens must be independent 256-bit random values")
	}
	restarted := &stateStore{path: store.path}
	a, ok, err := restarted.authenticate(first)
	if err != nil || !ok || !a.Guest || a.ID != a.ClientID {
		t.Fatalf("guest authentication: %+v, %v, %v", a, ok, err)
	}
	b, ok, err := restarted.authenticate(second)
	if err != nil || !ok || a.ClientID == b.ClientID {
		t.Fatal("guest owners must be distinct")
	}
	data, _ := os.ReadFile(store.path)
	if strings.Contains(string(data), first) || strings.Contains(string(data), second) {
		t.Fatal("plaintext token persisted")
	}
	if _, ok, _ := store.authenticate(strings.Repeat("x", 43)); ok {
		t.Fatal("unknown token authenticated")
	}
	if live, err := store.withLiveSession(a.ID, a.ClientID, func() error { return nil }); err != nil || !live {
		t.Fatal("guest not available for ownership")
	}
	if err := store.locked(true, func(state *persistentState) error {
		record := state.Sessions[tokenHash(first)]
		record.ExpiresAt = time.Now().Add(-time.Second).Unix()
		state.Sessions[tokenHash(first)] = record
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if _, ok, _ := restarted.authenticate(first); ok {
		t.Fatal("expired token authenticated")
	}
	if _, err := store.initGuest(); err != nil {
		t.Fatal(err)
	}
	if err := store.locked(false, func(state *persistentState) error {
		if _, ok := state.Sessions[tokenHash(first)]; ok {
			t.Fatal("expired token not pruned")
		}
		if len(state.Clients) != 0 {
			t.Fatal("guest issuance created permanent login credentials")
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := store.logout(second); err != nil {
		t.Fatal(err)
	}
	if _, ok, _ := restarted.authenticate(second); ok {
		t.Fatal("logged-out token authenticated")
	}
}

func TestGuestInitializationAndBearerOwnership(t *testing.T) {
	f := newGatewayFixture(t, 1)
	request := func(token, method, path, origin string, body string) *http.Response {
		t.Helper()
		r, _ := http.NewRequest(method, f.server.URL+path, strings.NewReader(body))
		r.Header.Set("Origin", origin)
		if token != "" {
			r.Header.Set("Authorization", "Bearer "+token)
		}
		if body != "" {
			r.Header.Set("Content-Type", "application/json")
		}
		response, err := http.DefaultClient.Do(r)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { response.Body.Close() })
		return response
	}
	initGuest := func() string {
		t.Helper()
		response := request("", "POST", "/api/session/init", "https://gateway.test", "")
		if response.StatusCode != http.StatusCreated || len(response.Cookies()) != 0 ||
			response.Header.Get("Cache-Control") != "no-store" {
			t.Fatalf("guest initialization: %d, %v", response.StatusCode, response.Header)
		}
		var result struct {
			Token     string `json:"token"`
			ExpiresIn int    `json:"expires_in"`
		}
		if err := json.NewDecoder(response.Body).Decode(&result); err != nil ||
			len(result.Token) != 43 || result.ExpiresIn != 86400 {
			t.Fatalf("invalid guest response: %+v, %v", result, err)
		}
		return result.Token
	}
	for _, origin := range []string{"", "https://evil.test"} {
		if got := request("", "POST", "/api/session/init", origin, "").StatusCode; got != 403 {
			t.Fatalf("init origin %q: %d", origin, got)
		}
	}
	if got := request("", "GET", "/api/session/init", "https://gateway.test", "").StatusCode; got != 405 {
		t.Fatalf("init GET: %d", got)
	}
	if got := request("", "POST", "/api/session/init", "https://gateway.test", "{}").StatusCode; got != 400 {
		t.Fatalf("init body: %d", got)
	}
	first, second := initGuest(), initGuest()
	for _, token := range []string{"", strings.Repeat("x", 43)} {
		if got := request(token, "GET", "/_gateway/ownership", "", "").StatusCode; got != 401 {
			t.Fatalf("unauthorized ownership: %d", got)
		}
	}
	for _, token := range []string{first, second} {
		if got := request(token, "POST", "/_gateway/slots/LGplayer01/join",
			"https://gateway.test", `{"intent":"play"}`).StatusCode; got != 200 {
			t.Fatalf("guest join: %d", got)
		}
	}
	for token, expected := range map[string]string{first: "yours", second: "occupied"} {
		response := request(token, "GET", "/_gateway/ownership", "", "")
		var result struct {
			Ownership map[string]string `json:"ownership"`
		}
		if err := json.NewDecoder(response.Body).Decode(&result); err != nil ||
			result.Ownership["LGplayer01"] != expected {
			t.Fatalf("guest ownership: %+v, %v", result, err)
		}
	}
	if got := request(second, "POST", "/_gateway/slots/LGplayer01/release",
		"https://gateway.test", "{}").StatusCode; got != 403 {
		t.Fatalf("another guest released owner: %d", got)
	}
	if got := request(second, "POST", "/_gateway/logout", "https://gateway.test", "").StatusCode; got != 200 {
		t.Fatalf("guest logout: %d", got)
	}
	if got := request(second, "GET", "/_gateway/ownership", "", "").StatusCode; got != 401 {
		t.Fatalf("logged-out guest: %d", got)
	}
	for i := 0; i < loginAttemptsPerMinute; i++ {
		f.gateway.limiter.allow()
	}
	if f.gateway.limiter.allow() {
		t.Fatal("login limiter not exhausted")
	}
	initGuest()
	for i := 0; i < guestInitsPerMinute; i++ {
		f.gateway.guestLimiter.allow()
	}
	response := request("", "POST", "/api/session/init", "https://gateway.test", "")
	if response.StatusCode != 429 || response.Header.Get("Retry-After") != "60" {
		t.Fatalf("guest issuance not rate limited: %d", response.StatusCode)
	}
}
