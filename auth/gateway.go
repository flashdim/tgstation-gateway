package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

const (
	sessionCookie     = "__Host-gateway_session"
	maxBody           = 1024
	fenceWindow       = 5 * time.Second
	connectGrace      = 30 * time.Second
	pingInterval      = 5 * time.Second
	pongTimeout       = 15 * time.Second
	occupancyInterval = 5 * time.Second
	occupancyMaxAge   = 30 * time.Second

	// Guest initialization runs once per new tab, so it needs a larger budget
	// than key login without sharing it.
	loginAttemptsPerMinute = 10
	guestInitsPerMinute    = 120
)

var slotNamePattern = regexp.MustCompile(`^LGplayer[0-9]{2}$`)
var htmlHeadPattern = regexp.MustCompile(`(?i)<head(?:\s[^>]*)?>`)

//go:embed browser.js
var browserScript []byte

//go:embed session-worker.js
var sessionWorker []byte

type config struct {
	deployment string
	host       string
	origin     string
	listen     string
	port       int
	statePath  string
	proxyIP    net.IP
	masterKey  []byte
	slotCount  int

	// On-demand mode: the manager parks idle slots and resumes them on request.
	onDemand    bool
	controlDir  string
	wakeTimeout time.Duration
}

type streamGrant struct {
	sessionID  string
	clientID   string
	role       string
	token      string
	generation string
	ctx        context.Context
	cancel     context.CancelFunc
	conns      map[*websocket.Conn]struct{}
}

type playerSlot struct {
	name             string
	prefix           string
	upstream         *url.URL
	masterToken      string
	fenceMu          sync.Mutex
	sweepMu          sync.Mutex
	sweepVersion     uint64
	authUnavailable  bool
	authorityMu      sync.Mutex
	authorityCtx     context.Context
	authorityCancel  context.CancelFunc
	authorityVersion uint64
	authorityFailed  bool
	mu               sync.Mutex
	owner            string
	generation       string
	quarantined      bool
	connectUntil     time.Time
	grants           map[string]*streamGrant
	connections      map[*websocket.Conn]*streamGrant
	pendingTokens    map[string]struct{}
	occupancyMu      sync.Mutex
	occupancy        *bool
	occupancyUpdated time.Time
	wakeNonce        string
	wakeStarted      time.Time
}

type gateway struct {
	config       config
	store        *stateStore
	slots        map[string]*playerSlot
	http         *http.Client
	limiter      *loginLimiter
	guestLimiter *loginLimiter
	upgrader     websocket.Upgrader
	claimMu      sync.Mutex
	sweepReadMu  sync.Mutex
	sweepVersion uint64
}

type loginLimiter struct {
	mu       sync.Mutex
	limit    int
	attempts []time.Time
}

func (l *loginLimiter) allow() bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := time.Now()
	kept := l.attempts[:0]
	for _, attempt := range l.attempts {
		if now.Sub(attempt) < time.Minute {
			kept = append(kept, attempt)
		}
	}
	l.attempts = kept
	if len(l.attempts) >= l.limit {
		return false
	}
	l.attempts = append(l.attempts, now)
	return true
}

func deriveMaster(secret []byte, deployment, slot string) string {
	mac := hmac.New(sha256.New, secret)
	_, _ = mac.Write([]byte("tgstation-gateway/selkies-master/v1\x00" + deployment + "\x00" + slot))
	return base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
}

func newGateway(cfg config) (*gateway, error) {
	if len(cfg.masterKey) < 32 || cfg.slotCount < 1 || cfg.slotCount > 99 {
		return nil, errors.New("invalid gateway configuration")
	}
	store := &stateStore{path: cfg.statePath}
	if err := store.checkLegacy(); err != nil {
		return nil, err
	}
	g := &gateway{
		config: cfg,
		store:  store,
		slots:  make(map[string]*playerSlot),
		http: &http.Client{Transport: &http.Transport{
			DialContext:           (&net.Dialer{Timeout: 3 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
			ForceAttemptHTTP2:     false,
			MaxIdleConns:          64,
			MaxIdleConnsPerHost:   8,
			IdleConnTimeout:       60 * time.Second,
			TLSHandshakeTimeout:   3 * time.Second,
			ResponseHeaderTimeout: 15 * time.Second,
		}},
		limiter:      &loginLimiter{limit: loginAttemptsPerMinute},
		guestLimiter: &loginLimiter{limit: guestInitsPerMinute},
		upgrader: websocket.Upgrader{
			HandshakeTimeout: 5 * time.Second,
			CheckOrigin: func(r *http.Request) bool {
				return r.Header.Get("Origin") == cfg.origin
			},
		},
	}
	for n := 1; n <= cfg.slotCount; n++ {
		name := fmt.Sprintf("LGplayer%02d", n)
		prefix := "/" + name + "/"
		upstream, err := url.Parse(fmt.Sprintf("http://%s-player%02d:8080", cfg.deployment, n))
		if err != nil {
			return nil, err
		}
		authorityCtx, authorityCancel := context.WithCancel(context.Background())
		g.slots[name] = &playerSlot{
			name:            name,
			prefix:          prefix,
			upstream:        upstream,
			masterToken:     deriveMaster(cfg.masterKey, cfg.deployment, name),
			quarantined:     true,
			authorityCtx:    authorityCtx,
			authorityCancel: authorityCancel,
			grants:          make(map[string]*streamGrant),
			connections:     make(map[*websocket.Conn]*streamGrant),
			pendingTokens:   make(map[string]struct{}),
		}
	}
	return g, nil
}

func (g *gateway) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/api/session/init", g.initSession)
	mux.HandleFunc("/_gateway/browser.js", g.browser)
	mux.HandleFunc("/_gateway/session-worker.js", g.browser)
	mux.HandleFunc("/_gateway/login", g.login)
	mux.HandleFunc("/_gateway/logout", g.logout)
	mux.HandleFunc("/_gateway/verify", g.verify)
	mux.HandleFunc("/_gateway/ownership", g.ownership)
	mux.HandleFunc("/_gateway/occupancy", g.occupancy)
	mux.HandleFunc("/_gateway/slots/", g.slotAction)
	mux.HandleFunc("/slots/", g.slotAction)
	mux.HandleFunc("/", g.player)
	return g.trustedProxy(mux)
}

func (g *gateway) trustedProxy(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		remote, _, err := net.SplitHostPort(r.RemoteAddr)
		trustedSource := err == nil && g.config.proxyIP != nil && g.config.proxyIP.Equal(net.ParseIP(remote))
		if !trustedSource {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		next.ServeHTTP(w, r)
	})
}

func (g *gateway) noStore(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
}

func (g *gateway) respondJSON(w http.ResponseWriter, status int, value any) {
	g.noStore(w)
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	if value != nil {
		_ = json.NewEncoder(w).Encode(value)
	}
}

func (g *gateway) cookieSession(r *http.Request) string {
	cookies := r.Cookies()
	var value string
	count := 0
	for _, cookie := range cookies {
		if cookie.Name == sessionCookie {
			value = cookie.Value
			count++
		}
	}
	if count != 1 || len(value) != 43 {
		return ""
	}
	return value
}

func (g *gateway) identity(r *http.Request) (sessionRecord, bool) {
	record, ok, err := g.store.authenticate(g.requestSession(r))
	return record, err == nil && ok
}

func (g *gateway) requestSession(r *http.Request) string {
	if values, exists := r.Header["Authorization"]; exists {
		if len(values) != 1 {
			return ""
		}
		parts := strings.Fields(values[0])
		if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") || len(parts[1]) != 43 {
			return ""
		}
		return parts[1]
	}
	if websocket.IsWebSocketUpgrade(r) {
		var token string
		count := 0
		for _, protocol := range websocket.Subprotocols(r) {
			if value, ok := strings.CutPrefix(protocol, "gateway.token."); ok {
				token = value
				count++
			}
		}
		if count != 0 {
			if count != 1 || len(token) != 43 {
				return ""
			}
			return token
		}
	}
	return g.cookieSession(r)
}

func (g *gateway) initSession(w http.ResponseWriter, r *http.Request) {
	g.noStore(w)
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", "POST")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if !g.sameOrigin(r) {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	if !g.guestLimiter.allow() {
		w.Header().Set("Retry-After", "60")
		http.Error(w, "try again later", http.StatusTooManyRequests)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1))
	if err != nil || len(body) != 0 {
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}
	token, err := g.store.initGuest()
	if err != nil {
		http.Error(w, "authorization state unavailable", http.StatusServiceUnavailable)
		return
	}
	g.respondJSON(w, http.StatusCreated, map[string]any{
		"token": token, "expires_in": int(sessionLifetime.Seconds()),
	})
}

func (g *gateway) browser(w http.ResponseWriter, r *http.Request) {
	g.noStore(w)
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	w.Header().Set("Content-Type", "text/javascript; charset=utf-8")
	script := browserScript
	if r.URL.Path == "/_gateway/session-worker.js" {
		w.Header().Set("Service-Worker-Allowed", "/")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; connect-src 'self'")
		script = sessionWorker
	}
	if r.Method == http.MethodGet {
		_, _ = w.Write(script)
	}
}

func (g *gateway) login(w http.ResponseWriter, r *http.Request) {
	g.noStore(w)
	switch r.Method {
	case http.MethodGet:
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, `<!doctype html><meta charset="utf-8"><title>Sign in</title><h1>Sign in</h1><form method="post"><label>Key <input name="key" type="password" autocomplete="current-password" required></label><button>Sign in</button></form>`)
	case http.MethodPost:
		if !g.sameOrigin(r) {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		if !g.limiter.allow() {
			w.Header().Set("Retry-After", "60")
			http.Error(w, "try again later", http.StatusTooManyRequests)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, maxBody)
		if err := r.ParseForm(); err != nil || len(r.Form) != 1 || len(r.Form["key"]) != 1 {
			http.Error(w, "bad request", http.StatusBadRequest)
			return
		}
		session, err := g.store.login(r.Form.Get("key"))
		if err != nil {
			http.Error(w, "unavailable", http.StatusServiceUnavailable)
			return
		}
		if session == "" {
			http.Error(w, "invalid key", http.StatusUnauthorized)
			return
		}
		http.SetCookie(w, &http.Cookie{
			Name: sessionCookie, Value: session, Path: "/", Secure: true,
			HttpOnly: true, SameSite: http.SameSiteLaxMode, MaxAge: int(sessionLifetime.Seconds()),
		})
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, `Signed in. <a href="/">Continue</a>`)
	default:
		w.Header().Set("Allow", "GET, POST")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
	}
}

func (g *gateway) verify(w http.ResponseWriter, r *http.Request) {
	g.noStore(w)
	if r.Method != http.MethodGet {
		w.Header().Set("Allow", "GET")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	record, ok := g.identity(r)
	if !ok {
		http.Redirect(w, r, g.config.origin+"/_gateway/login", http.StatusFound)
		return
	}
	w.Header().Set("X-Gateway-Client-ID", record.ClientID)
	w.Header().Set("X-Gateway-Session-ID", record.ID)
	w.WriteHeader(http.StatusOK)
}

func (g *gateway) logout(w http.ResponseWriter, r *http.Request) {
	g.noStore(w)
	if r.Method != http.MethodPost || !g.sameOrigin(r) {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	session := g.requestSession(r)
	record, ok := g.identity(r)
	if err := g.store.logout(session); err != nil {
		http.Error(w, "authorization state unavailable", http.StatusServiceUnavailable)
		return
	}
	if ok {
		g.revokeSession(record.ID, record.ClientID)
	}
	http.SetCookie(w, &http.Cookie{
		Name: sessionCookie, Value: "", Path: "/", Secure: true, HttpOnly: true,
		SameSite: http.SameSiteLaxMode, MaxAge: -1,
	})
	g.respondJSON(w, http.StatusOK, map[string]string{"status": "signed out"})
}

func (g *gateway) ownership(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	record, ok := g.identity(r)
	if !ok {
		g.respondJSON(w, http.StatusUnauthorized, nil)
		return
	}
	ownership := make(map[string]string, len(g.slots))
	idleSeconds := make(map[string]*int, len(g.slots))
	for name, slot := range g.slots {
		slot.mu.Lock()
		switch {
		case g.config.onDemand && slot.owner == "" && g.slotParked(slot):
			ownership[name] = "parked"
		case slot.quarantined:
			ownership[name] = "unknown"
		case slot.owner == "":
			ownership[name] = "free"
		case slot.owner == record.ClientID:
			ownership[name] = "yours"
			if g.controllerConnections(slot) == 0 && !slot.connectUntil.IsZero() {
				seconds := int((time.Until(slot.connectUntil) + time.Second - 1) / time.Second)
				if seconds < 0 {
					seconds = 0
				}
				idleSeconds[name] = &seconds
			}
		default:
			ownership[name] = "occupied"
		}
		slot.mu.Unlock()
	}
	g.respondJSON(w, http.StatusOK, map[string]any{
		"ownership":    ownership,
		"idle_seconds": idleSeconds,
	})
}

func (g *gateway) occupancy(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	if _, ok := g.identity(r); !ok {
		g.respondJSON(w, http.StatusUnauthorized, nil)
		return
	}
	result := make(map[string]*bool, len(g.slots))
	for name, slot := range g.slots {
		slot.occupancyMu.Lock()
		if time.Since(slot.occupancyUpdated) <= occupancyMaxAge {
			result[name] = slot.occupancy
		} else {
			result[name] = nil
		}
		slot.occupancyMu.Unlock()
	}
	g.respondJSON(w, http.StatusOK, result)
}

func (g *gateway) slotAction(w http.ResponseWriter, r *http.Request) {
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
	if len(parts) == 4 && parts[0] == "_gateway" && parts[1] == "slots" {
		parts = parts[1:]
	}
	if len(parts) != 3 || parts[0] != "slots" || !slotNamePattern.MatchString(parts[1]) {
		http.NotFound(w, r)
		return
	}
	record, ok := g.identity(r)
	if !ok {
		g.respondJSON(w, http.StatusUnauthorized, nil)
		return
	}
	if !g.sameOrigin(r) || r.Method != http.MethodPost {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	if r.Header.Get("Content-Type") != "application/json" {
		http.Error(w, "unsupported media type", http.StatusUnsupportedMediaType)
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBody))
	if err != nil {
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}
	slot := g.slots[parts[1]]
	if slot == nil {
		http.NotFound(w, r)
		return
	}
	switch parts[2] {
	case "join":
		var request struct {
			Intent string `json:"intent"`
		}
		if json.Unmarshal(body, &request) != nil || (request.Intent != "play" && request.Intent != "watch") {
			http.Error(w, "bad request", http.StatusBadRequest)
			return
		}
		result, status := g.join(slot, record, request.Intent)
		g.respondJSON(w, status, result)
	case "release":
		var request map[string]any
		if json.Unmarshal(body, &request) != nil || len(request) != 0 {
			http.Error(w, "bad request", http.StatusBadRequest)
			return
		}
		status := g.release(slot, record.ClientID)
		g.respondJSON(w, status, nil)
	default:
		http.NotFound(w, r)
	}
}

func (g *gateway) join(slot *playerSlot, session sessionRecord, intent string) (map[string]string, int) {
	g.claimMu.Lock()
	defer g.claimMu.Unlock()
	slot.mu.Lock()
	defer slot.mu.Unlock()
	status := http.StatusServiceUnavailable
	result := map[string]string(nil)
	alreadyOwned := false
	if slot.owner == "" && intent != "watch" {
		for _, other := range g.slots {
			if other == slot {
				continue
			}
			other.mu.Lock()
			alreadyOwned = other.owner == session.ClientID
			other.mu.Unlock()
			if alreadyOwned {
				break
			}
		}
	}
	if g.config.onDemand && slot.owner == "" && intent == "play" && !alreadyOwned {
		var wakeResult map[string]string
		wakeStatus := 0
		live, err := g.store.withLiveSession(session.ID, session.ClientID, func() error {
			wakeResult, wakeStatus = g.wakeLocked(slot)
			return nil
		})
		if err != nil {
			return nil, http.StatusServiceUnavailable
		}
		if !live {
			return nil, http.StatusUnauthorized
		}
		if wakeStatus != 0 {
			return wakeResult, wakeStatus
		}
	}
	live, err := g.store.withLiveSession(session.ID, session.ClientID, func() error {
		if slot.quarantined {
			status = http.StatusServiceUnavailable
			return nil
		}
		role := "viewer"
		if slot.owner == "" {
			if intent == "watch" {
				status = http.StatusConflict
				return nil
			}
			if alreadyOwned {
				status = http.StatusConflict
				return nil
			}
			slot.owner = session.ClientID
			generation, err := randomToken(16)
			if err != nil {
				slot.owner = ""
				status = http.StatusServiceUnavailable
				return nil
			}
			slot.generation = generation
			slot.connectUntil = time.Now().Add(connectGrace)
			role = "controller"
		} else if slot.owner == session.ClientID {
			role = "controller"
		}

		token, err := randomToken(32)
		if err != nil {
			if role == "controller" && len(slot.grants) == 0 {
				slot.owner = ""
				slot.generation = ""
				slot.connectUntil = time.Time{}
			}
			status = http.StatusServiceUnavailable
			return nil
		}
		slot.authorityMu.Lock()
		if slot.authorityFailed || slot.authorityCtx.Err() != nil {
			slot.authorityMu.Unlock()
			slot.quarantined = true
			status = http.StatusServiceUnavailable
			return nil
		}
		ctx, cancel := context.WithCancel(slot.authorityCtx)
		slot.authorityMu.Unlock()
		grant := &streamGrant{
			sessionID: session.ID, clientID: session.ClientID, role: role,
			token: token, generation: slot.generation, ctx: ctx, cancel: cancel,
			conns: make(map[*websocket.Conn]struct{}),
		}
		if previous := slot.grants[session.ID]; previous != nil {
			g.removeGrantLocked(slot, session.ID, previous)
		}
		slot.grants[session.ID] = grant
		result = map[string]string{"role": role, "stream_path": slot.prefix}
		status = http.StatusOK
		return nil
	})
	if err != nil {
		return nil, http.StatusServiceUnavailable
	}
	if !live {
		return nil, http.StatusUnauthorized
	}
	if status != http.StatusOK {
		return nil, status
	}
	if err := g.provisionLocked(slot); err != nil {
		slot.quarantined = true
		for sessionID, grant := range slot.grants {
			slot.pendingTokens[grant.token] = struct{}{}
			g.closeGrantLocked(slot, grant)
			delete(slot.grants, sessionID)
		}
		return nil, http.StatusServiceUnavailable
	}
	if slot.grants[session.ID].ctx.Err() != nil {
		g.prepareFenceLocked(slot)
		return nil, http.StatusServiceUnavailable
	}
	return result, http.StatusOK
}

func (g *gateway) release(slot *playerSlot, clientID string) int {
	slot.mu.Lock()
	defer slot.mu.Unlock()
	if slot.quarantined {
		return http.StatusServiceUnavailable
	}
	if slot.owner == "" || slot.owner != clientID {
		return http.StatusForbidden
	}
	return g.fenceLocked(slot)
}

func (g *gateway) fenceLocked(slot *playerSlot) int {
	generationAtRequest := slot.generation
	g.prepareFenceLocked(slot)
	slot.mu.Unlock()
	slot.fenceMu.Lock()
	slot.mu.Lock()
	if slot.generation != generationAtRequest {
		slot.fenceMu.Unlock()
		return http.StatusOK
	}
	defer slot.fenceMu.Unlock()

	deadline := time.Now().Add(fenceWindow)
	if err := g.provisionLocked(slot); err != nil {
		return http.StatusServiceUnavailable
	}
	for len(slot.connections) > 0 && time.Now().Before(deadline) {
		slot.mu.Unlock()
		time.Sleep(25 * time.Millisecond)
		slot.mu.Lock()
	}
	if len(slot.connections) > 0 {
		return http.StatusServiceUnavailable
	}
	pending := make(map[string]struct{}, len(slot.pendingTokens))
	original := make(map[string]struct{}, len(slot.pendingTokens))
	for token := range slot.pendingTokens {
		pending[token] = struct{}{}
		original[token] = struct{}{}
	}
	probe := &playerSlot{upstream: slot.upstream, prefix: slot.prefix, masterToken: slot.masterToken, pendingTokens: pending}
	slot.mu.Unlock()
	revoked := g.waitForTokenRevocation(probe, deadline)
	empty := revoked && g.waitForSelkiesSessionsEmpty(probe, deadline)
	slot.mu.Lock()
	for token := range original {
		if _, unconfirmed := pending[token]; !unconfirmed {
			delete(slot.pendingTokens, token)
		}
	}
	slot.authorityMu.Lock()
	defer slot.authorityMu.Unlock()
	if !revoked || !empty || len(slot.pendingTokens) != 0 || slot.authUnavailable || slot.authorityFailed {
		return http.StatusServiceUnavailable
	}
	slot.authorityCancel()
	slot.authorityCtx, slot.authorityCancel = context.WithCancel(context.Background())
	slot.grants = make(map[string]*streamGrant)
	slot.owner = ""
	slot.generation = ""
	slot.connectUntil = time.Time{}
	slot.quarantined = false
	return http.StatusOK
}

func (g *gateway) prepareFenceLocked(slot *playerSlot) {
	slot.quarantined = true
	for sessionID, grant := range slot.grants {
		g.removeGrantLocked(slot, sessionID, grant)
	}
}

func (g *gateway) closeGrantLocked(slot *playerSlot, grant *streamGrant) {
	grant.cancel()
	for conn := range grant.conns {
		_ = conn.Close()
	}
}

func (g *gateway) revokeSession(sessionID, clientID string) {
	var wait sync.WaitGroup
	for _, slot := range g.slots {
		wait.Add(1)
		go func(slot *playerSlot) {
			defer wait.Done()
			slot.mu.Lock()
			if grant := slot.grants[sessionID]; grant != nil && grant.clientID == clientID {
				g.removeGrantLocked(slot, sessionID, grant)
				g.finishRevocationsLocked(slot)
			}
			slot.mu.Unlock()
		}(slot)
	}
	wait.Wait()
}

func (g *gateway) removeGrantLocked(slot *playerSlot, sessionID string, grant *streamGrant) {
	slot.pendingTokens[grant.token] = struct{}{}
	g.closeGrantLocked(slot, grant)
	delete(slot.grants, sessionID)
}

func (g *gateway) finishRevocationsLocked(slot *playerSlot) {
	if slot.owner != "" {
		hasController := false
		for _, grant := range slot.grants {
			if grant.role == "controller" && grant.clientID == slot.owner {
				hasController = true
				break
			}
		}
		if !hasController {
			_ = g.fenceLocked(slot)
			return
		}
	}
	slot.mu.Unlock()
	slot.fenceMu.Lock()
	slot.mu.Lock()
	if slot.quarantined || len(slot.pendingTokens) == 0 {
		slot.fenceMu.Unlock()
		return
	}
	deadline := time.Now().Add(fenceWindow)
	if err := g.provisionLocked(slot); err != nil {
		slot.fenceMu.Unlock()
		_ = g.fenceLocked(slot)
		return
	}
	pending := make(map[string]struct{}, len(slot.pendingTokens))
	original := make(map[string]struct{}, len(slot.pendingTokens))
	for token := range slot.pendingTokens {
		pending[token] = struct{}{}
		original[token] = struct{}{}
	}
	probe := &playerSlot{upstream: slot.upstream, prefix: slot.prefix, pendingTokens: pending}
	slot.mu.Unlock()
	confirmed := g.waitForTokenRevocation(probe, deadline)
	slot.mu.Lock()
	for token := range original {
		if _, unconfirmed := pending[token]; !unconfirmed {
			delete(slot.pendingTokens, token)
		}
	}
	slot.fenceMu.Unlock()
	if !confirmed {
		_ = g.fenceLocked(slot)
	}
}
func (g *gateway) provisionLocked(slot *playerSlot) error {
	table := make(map[string]map[string]any, len(slot.grants))
	for _, grant := range slot.grants {
		table[grant.token] = map[string]any{
			"role": grant.role, "slot": nil,
		}
	}
	body, err := json.Marshal(table)
	if err != nil {
		return err
	}
	endpoint := *slot.upstream
	endpoint.Path = slot.prefix + "api/tokens"
	request, err := http.NewRequest(http.MethodPost, endpoint.String(), bytes.NewReader(body))
	if err != nil {
		return err
	}
	request.Header.Set("Authorization", "Bearer "+slot.masterToken)
	request.Header.Set("Content-Type", "application/json")
	ctx, cancel := context.WithTimeout(request.Context(), 4*time.Second)
	defer cancel()
	request = request.WithContext(ctx)
	response, err := g.http.Do(request)
	if err != nil {
		return err
	}
	defer response.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(response.Body, 4096))
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("Selkies rejected token table: %s", response.Status)
	}
	return nil
}

func (g *gateway) selkiesTokenRejected(ctx context.Context, slot *playerSlot, token string) bool {
	target := *slot.upstream
	if target.Scheme == "https" {
		target.Scheme = "wss"
	} else {
		target.Scheme = "ws"
	}
	target.Path = slot.prefix + "api/websockets"
	encoded := base64.RawURLEncoding.EncodeToString([]byte(token))
	dialer := websocket.Dialer{
		HandshakeTimeout: time.Second,
		Subprotocols:     []string{"selkies", "selkies.token." + encoded},
	}
	headers := http.Header{"Origin": []string{g.config.origin}}
	connection, response, err := dialer.DialContext(ctx, target.String(), headers)
	if err != nil {
		if response != nil && response.Body != nil {
			_ = response.Body.Close()
		}
		return response != nil &&
			response.StatusCode == http.StatusUnauthorized
	}
	defer connection.Close()
	deadline, ok := ctx.Deadline()
	if !ok {
		deadline = time.Now().Add(time.Second)
	}
	_ = connection.SetReadDeadline(deadline)
	_, _, err = connection.ReadMessage()
	var closeErr *websocket.CloseError
	return errors.As(err, &closeErr) &&
		(closeErr.Code == 4001 || closeErr.Code == 4002)
}

func (g *gateway) waitForTokenRevocation(slot *playerSlot, deadline time.Time) bool {
	for time.Now().Before(deadline) {
		tokens := make([]string, 0, len(slot.pendingTokens))
		for token := range slot.pendingTokens {
			tokens = append(tokens, token)
		}
		if len(tokens) == 0 {
			return true
		}
		ctx, cancel := context.WithDeadline(context.Background(), deadline)
		sem := make(chan struct{}, 16)
		var wait sync.WaitGroup
		var confirmed sync.Map
	dispatch:
		for _, token := range tokens {
			select {
			case sem <- struct{}{}:
			case <-ctx.Done():
				break dispatch
			}
			wait.Add(1)
			go func(token string) {
				defer wait.Done()
				defer func() { <-sem }()
				attemptCtx, attemptCancel := context.WithTimeout(ctx, time.Second)
				defer attemptCancel()
				if g.selkiesTokenRejected(attemptCtx, slot, token) {
					confirmed.Store(token, struct{}{})
				}
			}(token)
		}
		wait.Wait()
		cancel()
		confirmed.Range(func(key, _ any) bool {
			delete(slot.pendingTokens, key.(string))
			return true
		})
		if len(slot.pendingTokens) == 0 {
			return true
		}
		time.Sleep(min(250*time.Millisecond, time.Until(deadline)))
	}
	return len(slot.pendingTokens) == 0
}

func (g *gateway) selkiesOccupancy(ctx context.Context, slot *playerSlot) (bool, error) {
	endpoint := *slot.upstream
	endpoint.Path = slot.prefix + "api/sessions"
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint.String(), nil)
	if err != nil {
		return false, err
	}
	request.Header.Set("Authorization", "Bearer "+slot.masterToken)
	response, err := g.http.Do(request)
	if err != nil {
		return false, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return false, fmt.Errorf("Selkies sessions returned %s", response.Status)
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, 64*1024+1))
	if err != nil {
		return false, err
	}
	if len(data) > 64*1024 {
		return false, errors.New("Selkies sessions response too large")
	}
	var payload struct {
		Sessions []json.RawMessage `json:"sessions"`
	}
	if json.Unmarshal(data, &payload) != nil || payload.Sessions == nil {
		return false, errors.New("invalid Selkies sessions response")
	}
	for _, session := range payload.Sessions {
		var item map[string]json.RawMessage
		if json.Unmarshal(session, &item) != nil || item == nil {
			return false, errors.New("invalid Selkies session")
		}
	}
	return len(payload.Sessions) > 0, nil
}

func (g *gateway) waitForSelkiesSessionsEmpty(slot *playerSlot, deadline time.Time) bool {
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), min(time.Second, time.Until(deadline)))
		occupied, err := g.selkiesOccupancy(ctx, slot)
		cancel()
		if err == nil && !occupied {
			return true
		}
		time.Sleep(min(100*time.Millisecond, time.Until(deadline)))
	}
	return false
}

func (g *gateway) player(w http.ResponseWriter, r *http.Request) {
	slot := g.findSlot(r.URL.Path)
	if slot == nil {
		http.NotFound(w, r)
		return
	}
	if !strings.HasPrefix(r.URL.Path, slot.prefix) {
		http.NotFound(w, r)
		return
	}
	if unsafePath(r.URL.Path) {
		http.NotFound(w, r)
		return
	}
	if r.URL.Path == slot.prefix && r.Method == http.MethodGet &&
		len(r.Header.Values("Authorization")) == 0 && !websocket.IsWebSocketUpgrade(r) {
		g.noStore(w)
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Content-Security-Policy", "base-uri 'self'; frame-ancestors 'none'; object-src 'none'")
		_, _ = io.WriteString(w, `<!doctype html><meta charset="utf-8"><title>Connecting</title><p id="gateway-error">Connecting…</p><script src="/_gateway/browser.js" data-bootstrap></script>`)
		return
	}
	record, ok := g.identity(r)
	if !ok {
		g.respondJSON(w, http.StatusUnauthorized, nil)
		return
	}
	relative := strings.TrimPrefix(r.URL.Path, slot.prefix)
	if relative == "api/webrtc/signaling" || relative == "api/switch" {
		http.Error(w, "transport unavailable", http.StatusForbidden)
		return
	}
	if relative == "api/tokens" || strings.HasPrefix(relative, "api/tokens/") {
		http.Error(w, "not found", http.StatusNotFound)
		return
	}
	if relative == "api/websockets" {
		g.stream(w, r, slot)
		return
	}
	if !strings.HasPrefix(relative, "api/") {
		if r.Method != http.MethodGet && r.Method != http.MethodHead {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		g.proxyHTTP(w, r, slot, nil, false)
		return
	}
	if relative == "api/health" || relative == "api/status" {
		if r.Method == http.MethodGet || r.Method == http.MethodHead {
			g.proxyHTTP(w, r, slot, nil, false)
			return
		}
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	slot.mu.Lock()
	grant := slot.grants[record.ID]
	if slot.quarantined || grant == nil || grant.clientID != record.ClientID {
		slot.mu.Unlock()
		g.respondJSON(w, http.StatusForbidden, nil)
		return
	}
	if !g.apiAllowed(relative, r.Method, grant.role) {
		slot.mu.Unlock()
		g.respondJSON(w, http.StatusForbidden, nil)
		return
	}
	slot.mu.Unlock()
	if r.Method != http.MethodGet && r.Method != http.MethodHead && !g.sameOrigin(r) {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	g.proxyHTTP(w, r, slot, grant, true)
}

func unsafePath(value string) bool {
	if strings.Contains(value, "//") || strings.ContainsAny(value, "\\\x00") {
		return true
	}
	for _, part := range strings.Split(value, "/") {
		if part == "." || part == ".." {
			return true
		}
	}
	return false
}

func (g *gateway) apiAllowed(route, method, role string) bool {
	if method != http.MethodGet && method != http.MethodHead &&
		method != http.MethodPost && method != http.MethodPut && method != http.MethodDelete {
		return false
	}
	if strings.HasPrefix(route, "api/tokens") || route == "api/switch" {
		return false
	}
	if role == "viewer" {
		if strings.HasPrefix(route, "api/files") ||
			strings.HasPrefix(route, "api/file-manager/") ||
			strings.HasPrefix(route, "api/print/") ||
			route == "api/upload" || route == "api/recording" {
			return false
		}
		if method != http.MethodGet && method != http.MethodHead &&
			route != "api/turn" && route != "api/sessions" && route != "api/screenshot" {
			return false
		}
	}
	return route == "api/sessions" ||
		route == "api/screenshot" ||
		route == "api/recording" ||
		route == "api/turn" ||
		route == "api/upload" ||
		strings.HasPrefix(route, "api/files/") ||
		strings.HasPrefix(route, "api/file-manager/") ||
		strings.HasPrefix(route, "api/print/")
}

func (g *gateway) proxyHTTP(w http.ResponseWriter, r *http.Request, slot *playerSlot, grant *streamGrant, authenticated bool) {
	ctx := r.Context()
	if grant != nil {
		var cancel context.CancelFunc
		ctx, cancel = context.WithCancel(ctx)
		stop := context.AfterFunc(grant.ctx, cancel)
		defer func() {
			stop()
			cancel()
		}()
	}
	target := *slot.upstream
	target.Path = r.URL.Path
	target.RawPath = r.URL.RawPath
	query := r.URL.Query()
	query.Del("token")
	query.Del("selkies_token")
	target.RawQuery = query.Encode()
	request, err := http.NewRequestWithContext(ctx, r.Method, target.String(), r.Body)
	if err != nil {
		http.Error(w, "bad request", http.StatusBadRequest)
		return
	}
	copySafeHeaders(request.Header, r.Header)
	request.Header.Del("Accept-Encoding")
	request.Host = target.Host
	if authenticated {
		request.Header.Set("Authorization", "Bearer "+grant.token)
	}
	response, err := g.http.Do(request)
	if err != nil {
		http.Error(w, "upstream unavailable", http.StatusBadGateway)
		return
	}
	defer response.Body.Close()
	if (r.URL.Path == slot.prefix || r.URL.Path == slot.prefix+"index.html") &&
		r.Method == http.MethodGet && strings.HasPrefix(response.Header.Get("Content-Type"), "text/html") &&
		response.StatusCode == http.StatusOK {
		body, err := io.ReadAll(io.LimitReader(response.Body, 8<<20+1))
		if err != nil || len(body) > 8<<20 {
			http.Error(w, "upstream page unavailable", http.StatusBadGateway)
			return
		}
		head := htmlHeadPattern.FindIndex(body)
		if head == nil {
			http.Error(w, "upstream page unavailable", http.StatusBadGateway)
			return
		}
		body = append(append(append([]byte{}, body[:head[1]]...),
			[]byte(`<script src="/_gateway/browser.js"></script>`)...), body[head[1]:]...)
		copySafeHeaders(w.Header(), response.Header)
		w.Header().Del("Content-Length")
		w.Header().Del("Set-Cookie")
		w.Header().Set("Cache-Control", "no-store")
		w.WriteHeader(response.StatusCode)
		_, _ = w.Write(body)
		return
	}
	copySafeHeaders(w.Header(), response.Header)
	w.Header().Del("Set-Cookie")
	w.WriteHeader(response.StatusCode)
	_, _ = io.Copy(w, response.Body)
}

func copySafeHeaders(dst, src http.Header) {
	for key, values := range src {
		lower := strings.ToLower(key)
		if lower == "connection" || lower == "proxy-connection" || lower == "keep-alive" ||
			lower == "transfer-encoding" || lower == "upgrade" || lower == "te" ||
			lower == "trailer" || lower == "cookie" || lower == "authorization" ||
			lower == "forwarded" || strings.HasPrefix(lower, "x-forwarded-") ||
			strings.HasPrefix(lower, "x-gateway-") || strings.HasPrefix(lower, "cf-") ||
			lower == "sec-websocket-protocol" {
			continue
		}
		for _, value := range values {
			dst.Add(key, value)
		}
	}
}

func (g *gateway) stream(w http.ResponseWriter, r *http.Request, slot *playerSlot) {
	if !websocket.IsWebSocketUpgrade(r) || r.Method != http.MethodGet {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	if r.Header.Get("Origin") != g.config.origin {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	record, ok := g.identity(r)
	if !ok {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	slot.mu.Lock()
	grant := slot.grants[record.ID]
	if slot.quarantined || grant == nil || grant.clientID != record.ClientID {
		slot.mu.Unlock()
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	grantToken, role, generation := grant.token, grant.role, grant.generation
	slot.mu.Unlock()

	target := *slot.upstream
	if target.Scheme == "https" {
		target.Scheme = "wss"
	} else {
		target.Scheme = "ws"
	}
	target.Path = r.URL.Path
	query := r.URL.Query()
	query.Del("token")
	query.Del("selkies_token")
	target.RawQuery = query.Encode()
	encoded := base64.RawURLEncoding.EncodeToString([]byte(grantToken))
	dialer := websocket.Dialer{
		HandshakeTimeout: 5 * time.Second,
		Subprotocols:     []string{"selkies", "selkies.token." + encoded},
	}
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
	defer cancel()
	stopGrant := context.AfterFunc(grant.ctx, cancel)
	defer stopGrant()
	headers := http.Header{"Origin": []string{g.config.origin}}
	upstream, response, err := dialer.DialContext(ctx, target.String(), headers)
	if err != nil {
		if response != nil && response.Body != nil {
			_ = response.Body.Close()
		}
		http.Error(w, "stream unavailable", http.StatusBadGateway)
		return
	}
	stopClose := context.AfterFunc(ctx, func() { _ = upstream.Close() })
	upstream.SetReadLimit(1 << 20)
	_ = upstream.SetReadDeadline(time.Now().Add(5 * time.Second))
	_, first, err := upstream.ReadMessage()
	stopped := stopClose()
	if err != nil || !stopped || ctx.Err() != nil || !authRoleMatches(first, role) {
		_ = upstream.Close()
		http.Error(w, "stream authorization failed", http.StatusForbidden)
		return
	}
	_ = upstream.SetReadDeadline(time.Time{})
	upgrader := g.upgrader
	upgrader.Subprotocols = []string{"selkies"}
	client, err := upgrader.Upgrade(w, r, nil)
	if err != nil {
		_ = upstream.Close()
		return
	}
	client.SetReadLimit(16 << 20)
	if err := client.WriteMessage(websocket.TextMessage, first); err != nil {
		_ = client.Close()
		_ = upstream.Close()
		return
	}
	slot.mu.Lock()
	if slot.quarantined || slot.grants[record.ID] != grant || grant.generation != generation {
		slot.mu.Unlock()
		_ = client.Close()
		_ = upstream.Close()
		return
	}
	slot.connections[client] = grant
	grant.conns[client] = struct{}{}
	if role == "controller" {
		slot.connectUntil = time.Time{}
	}
	slot.mu.Unlock()
	g.relay(slot, grant, client, upstream)
}

func authRoleMatches(message []byte, role string) bool {
	const prefix = "AUTH_SUCCESS,"
	if !bytes.HasPrefix(message, []byte(prefix)) {
		return false
	}
	var verdict struct {
		Role string `json:"role"`
	}
	return json.Unmarshal(message[len(prefix):], &verdict) == nil && verdict.Role == role
}

func (g *gateway) relay(slot *playerSlot, grant *streamGrant, client, upstream *websocket.Conn) {
	var once sync.Once
	closeBoth := func() {
		once.Do(func() {
			_ = client.Close()
			_ = upstream.Close()
		})
	}
	_ = client.SetReadDeadline(time.Now().Add(pongTimeout))
	_ = upstream.SetReadDeadline(time.Now().Add(pongTimeout))
	client.SetPongHandler(func(string) error {
		return client.SetReadDeadline(time.Now().Add(pongTimeout))
	})
	upstream.SetPongHandler(func(string) error {
		return upstream.SetReadDeadline(time.Now().Add(pongTimeout))
	})
	done := make(chan struct{})
	go func() {
		ticker := time.NewTicker(pingInterval)
		defer ticker.Stop()
		for {
			select {
			case <-grant.ctx.Done():
				closeBoth()
				return
			case <-done:
				return
			case <-ticker.C:
				deadline := time.Now().Add(time.Second)
				if client.WriteControl(websocket.PingMessage, nil, deadline) != nil ||
					upstream.WriteControl(websocket.PingMessage, nil, deadline) != nil {
					closeBoth()
					return
				}
			}
		}
	}()
	go func() {
		defer close(done)
		defer closeBoth()
		for {
			messageType, message, err := client.ReadMessage()
			if err != nil {
				return
			}
			if err := upstream.WriteMessage(messageType, message); err != nil {
				return
			}
		}
	}()
	go func() {
		defer closeBoth()
		for {
			messageType, message, err := upstream.ReadMessage()
			if err != nil {
				return
			}
			if err := client.WriteMessage(messageType, message); err != nil {
				return
			}
		}
	}()
	select {
	case <-done:
	case <-time.After(24 * time.Hour):
		closeBoth()
	}
	slot.mu.Lock()
	delete(slot.connections, client)
	delete(grant.conns, client)
	if grant.role == "controller" && slot.owner == grant.clientID && g.controllerConnections(slot) == 0 {
		slot.connectUntil = time.Now().Add(connectGrace)
	}
	slot.mu.Unlock()
}

func (g *gateway) controllerConnections(slot *playerSlot) int {
	count := 0
	for _, grant := range slot.connections {
		if grant.role == "controller" {
			count++
		}
	}
	return count
}

func (g *gateway) findSlot(requestPath string) *playerSlot {
	for _, slot := range g.slots {
		if strings.HasPrefix(requestPath, slot.prefix) || requestPath == strings.TrimSuffix(slot.prefix, "/") {
			return slot
		}
	}
	return nil
}

func (g *gateway) sameOrigin(r *http.Request) bool {
	return r.Header.Get("Origin") == g.config.origin
}

func (g *gateway) sweep() {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for range ticker.C {
		go g.sweepOnce()
	}
}

func (g *gateway) sweepOnce() {
	if !g.sweepReadMu.TryLock() {
		return
	}
	live, err := g.store.liveSessions()
	g.sweepVersion++
	version := g.sweepVersion
	g.publishAuthority(version, err != nil)
	g.sweepReadMu.Unlock()
	var wait sync.WaitGroup
	for _, slot := range g.slots {
		wait.Add(1)
		go func(slot *playerSlot) {
			defer wait.Done()
			slot.mu.Lock()
			defer slot.mu.Unlock()
			if version <= slot.sweepVersion {
				return
			}
			slot.sweepVersion = version
			if g.config.onDemand && slot.owner != "" {
				g.touchLease(slot)
			}
			slot.authUnavailable = err != nil
			if err != nil {
				g.prepareFenceLocked(slot)
			} else {
				slot.authorityMu.Lock()
				authorityCancelled := slot.authorityCtx.Err() != nil
				slot.authorityMu.Unlock()
				if authorityCancelled {
					g.prepareFenceLocked(slot)
				}
				removedController := false
				candidates := make([]*streamGrant, 0)
				for sessionID, grant := range slot.grants {
					if !live[sessionID] {
						candidates = append(candidates, grant)
					}
				}
				for _, grant := range candidates {
					slot.mu.Unlock()
					stillLive, checkErr := g.store.withLiveSession(grant.sessionID, grant.clientID, func() error { return nil })
					if checkErr != nil {
						g.publishRecheckFailure()
					}
					slot.mu.Lock()
					if version != slot.sweepVersion {
						return
					}
					if checkErr != nil {
						slot.authUnavailable = true
						g.prepareFenceLocked(slot)
						break
					}
					if !stillLive && slot.grants[grant.sessionID] == grant {
						removedController = removedController || (grant.role == "controller" && grant.clientID == slot.owner)
						g.removeGrantLocked(slot, grant.sessionID, grant)
					}
				}
				if removedController {
					hasController := false
					for _, grant := range slot.grants {
						hasController = hasController || (grant.role == "controller" && grant.clientID == slot.owner)
					}
					if !hasController {
						g.prepareFenceLocked(slot)
					}
				}
				if slot.owner != "" && g.controllerConnections(slot) == 0 &&
					!slot.connectUntil.IsZero() && time.Now().After(slot.connectUntil) {
					g.prepareFenceLocked(slot)
				}
			}
			if !slot.sweepMu.TryLock() {
				return
			}
			defer slot.sweepMu.Unlock()
			if slot.quarantined {
				_ = g.fenceLocked(slot)
			} else if len(slot.pendingTokens) != 0 {
				g.finishRevocationsLocked(slot)
			}
		}(slot)
	}
	wait.Wait()
}

// publishAuthority is serialized with state snapshots by sweepReadMu.
func (g *gateway) publishAuthority(version uint64, failed bool) {
	for _, slot := range g.slots {
		slot.authorityMu.Lock()
		if version > slot.authorityVersion {
			slot.authorityVersion = version
			slot.authorityFailed = failed
			if failed {
				slot.authorityCancel()
			}
		}
		slot.authorityMu.Unlock()
	}
}

func (g *gateway) publishRecheckFailure() {
	// Cancel immediately even if another sweep is blocked reading the store.
	for _, slot := range g.slots {
		slot.authorityMu.Lock()
		slot.authorityFailed = true
		slot.authorityCancel()
		slot.authorityMu.Unlock()
	}
	g.sweepReadMu.Lock()
	g.sweepVersion++
	g.publishAuthority(g.sweepVersion, true)
	g.sweepReadMu.Unlock()
}

func (g *gateway) run() {
	go g.sweep()
	go g.monitorOccupancy()
}

func (g *gateway) monitorOccupancy() {
	for {
		g.refreshOccupancy()
		time.Sleep(occupancyInterval)
	}
}

func (g *gateway) refreshOccupancy() {
	var wait sync.WaitGroup
	limit := make(chan struct{}, 16)
	for _, slot := range g.slots {
		wait.Add(1)
		go func(slot *playerSlot) {
			defer wait.Done()
			limit <- struct{}{}
			defer func() { <-limit }()
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			occupied, err := g.selkiesOccupancy(ctx, slot)
			slot.occupancyMu.Lock()
			if err != nil {
				slot.occupancy = nil
			} else {
				slot.occupancy = &occupied
			}
			slot.occupancyUpdated = time.Now()
			slot.occupancyMu.Unlock()
		}(slot)
	}
	wait.Wait()
}

func parsePort(value string) (int, error) {
	port, err := strconv.Atoi(value)
	if err != nil || port < 1 || port > 65535 {
		return 0, errors.New("invalid port")
	}
	return port, nil
}

func env(key, fallback string) string {
	value := strings.TrimSpace(os.Getenv(key))
	if value == "" {
		return fallback
	}
	return value
}

func loadConfig() (config, error) {
	deployment := env("GATEWAY_DEPLOYMENT_ID", "tgportals")
	if !regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,47}$`).MatchString(deployment) {
		return config{}, errors.New("invalid GATEWAY_DEPLOYMENT_ID")
	}
	host := env("GATEWAY_PLAY_HOST", "")
	if host == "" || !regexp.MustCompile(`^(?i:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?i:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*$`).MatchString(host) ||
		len(host) > 253 {
		return config{}, errors.New("GATEWAY_PLAY_HOST must be a DNS hostname without a port")
	}
	host = strings.ToLower(host)
	origin := "https://" + host
	proxyIP := net.ParseIP(env("GATEWAY_AUTH_PROXY_IP", ""))
	if proxyIP == nil {
		return config{}, errors.New("GATEWAY_AUTH_PROXY_IP must be a trusted proxy address")
	}
	secret := []byte(os.Getenv("GATEWAY_SELKIES_MASTER_SECRET"))
	if len(secret) < 32 {
		return config{}, errors.New("GATEWAY_SELKIES_MASTER_SECRET must contain at least 32 bytes")
	}
	countText := env("GATEWAY_SLOT_COUNT", "4")
	count, err := strconv.Atoi(countText)
	if err != nil || count < 1 || count > 99 {
		return config{}, errors.New("GATEWAY_SLOT_COUNT must be between 1 and 99")
	}
	port, err := parsePort(env("GATEWAY_AUTH_PORT", "8000"))
	if err != nil {
		return config{}, err
	}
	pause, err := strconv.Atoi(env("GATEWAY_PAUSE_IDLE_SECONDS", "0"))
	if err != nil || pause < 0 || (pause != 0 && pause < 60) {
		return config{}, errors.New("GATEWAY_PAUSE_IDLE_SECONDS must be 0 or at least 60")
	}
	wake, err := strconv.Atoi(env("GATEWAY_WAKE_TIMEOUT_SECONDS", "120"))
	if err != nil || wake < 10 || wake > 3600 {
		return config{}, errors.New("GATEWAY_WAKE_TIMEOUT_SECONDS must be between 10 and 3600")
	}
	return config{
		deployment: deployment, host: host, origin: origin, listen: env("GATEWAY_AUTH_LISTEN", "0.0.0.0"),
		port: port, statePath: env("GATEWAY_AUTH_DB", "/data/gateway.json"),
		proxyIP: proxyIP, masterKey: secret, slotCount: count,
		onDemand: pause > 0, controlDir: env("GATEWAY_CONTROL_DIR", "/run/gateway-control"),
		// Allow the manager's own timeout to report a failure first.
		wakeTimeout: time.Duration(wake+30) * time.Second,
	}, nil
}
