package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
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
	sessionCookie = "__Host-gateway_session"
	maxBody       = 1024
	fenceWindow   = 5 * time.Second
	connectGrace  = 30 * time.Second
	pingInterval  = 5 * time.Second
	pongTimeout   = 15 * time.Second
)

var slotNamePattern = regexp.MustCompile(`^LGplayer[0-9]{2}$`)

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
	name          string
	prefix        string
	upstream      *url.URL
	masterToken   string
	fenceMu       sync.Mutex
	mu            sync.Mutex
	owner         string
	generation    string
	quarantined   bool
	connectUntil  time.Time
	grants        map[string]*streamGrant
	connections   map[*websocket.Conn]*streamGrant
	pendingTokens map[string]struct{}
}

type gateway struct {
	config   config
	store    *stateStore
	slots    map[string]*playerSlot
	http     *http.Client
	limiter  *loginLimiter
	upgrader websocket.Upgrader
	claimMu  sync.Mutex
}

type loginLimiter struct {
	mu       sync.Mutex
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
	if len(l.attempts) >= 10 {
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
	g := &gateway{
		config: cfg,
		store:  &stateStore{path: cfg.statePath},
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
		limiter: &loginLimiter{},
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
		g.slots[name] = &playerSlot{
			name:          name,
			prefix:        prefix,
			upstream:      upstream,
			masterToken:   deriveMaster(cfg.masterKey, cfg.deployment, name),
			quarantined:   true,
			grants:        make(map[string]*streamGrant),
			connections:   make(map[*websocket.Conn]*streamGrant),
			pendingTokens: make(map[string]struct{}),
		}
	}
	return g, nil
}

func (g *gateway) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/_gateway/login", g.login)
	mux.HandleFunc("/_gateway/logout", g.logout)
	mux.HandleFunc("/_gateway/verify", g.verify)
	mux.HandleFunc("/_gateway/ownership", g.ownership)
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
	record, ok, err := g.store.authenticate(g.cookieSession(r))
	return record, err == nil && ok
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
	session := g.cookieSession(r)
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
	result := make(map[string]string, len(g.slots))
	for name, slot := range g.slots {
		slot.mu.Lock()
		switch {
		case slot.quarantined:
			result[name] = "unknown"
		case slot.owner == "":
			result[name] = "free"
		case slot.owner == record.ClientID:
			result[name] = "yours"
		default:
			result[name] = "occupied"
		}
		slot.mu.Unlock()
	}
	g.respondJSON(w, http.StatusOK, result)
}

func (g *gateway) slotAction(w http.ResponseWriter, r *http.Request) {
	parts := strings.Split(strings.Trim(r.URL.Path, "/"), "/")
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
			for _, other := range g.slots {
				if other == slot {
					continue
				}
				other.mu.Lock()
				alreadyOwned := other.owner == session.ClientID
				other.mu.Unlock()
				if alreadyOwned {
					status = http.StatusConflict
					return nil
				}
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
		ctx, cancel := context.WithCancel(context.Background())
		grant := &streamGrant{
			sessionID: session.ID, clientID: session.ClientID, role: role,
			token: token, generation: slot.generation, ctx: ctx, cancel: cancel,
			conns: make(map[*websocket.Conn]struct{}),
		}
		if previous := slot.grants[session.ID]; previous != nil {
			g.closeGrantLocked(slot, previous)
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
		if grant := slot.grants[session.ID]; grant != nil {
			g.closeGrantLocked(slot, grant)
			delete(slot.grants, session.ID)
		}
		if slot.owner == session.ClientID && g.controllerConnections(slot) == 0 {
			slot.quarantined = true
		}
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
	slot.quarantined = true
	slot.mu.Unlock()
	slot.fenceMu.Lock()
	slot.mu.Lock()
	if slot.generation != generationAtRequest {
		slot.fenceMu.Unlock()
		return http.StatusOK
	}
	defer slot.fenceMu.Unlock()

	grants := slot.grants
	slot.grants = make(map[string]*streamGrant)
	for _, grant := range grants {
		slot.pendingTokens[grant.token] = struct{}{}
		g.closeGrantLocked(slot, grant)
	}
	if err := g.provisionLocked(slot); err != nil {
		return http.StatusServiceUnavailable
	}
	deadline := time.Now().Add(fenceWindow)
	for len(slot.connections) > 0 && time.Now().Before(deadline) {
		slot.mu.Unlock()
		time.Sleep(25 * time.Millisecond)
		slot.mu.Lock()
	}
	if len(slot.connections) > 0 {
		return http.StatusServiceUnavailable
	}
	if !g.waitForTokenRevocation(slot, deadline) ||
		!g.waitForSelkiesSessionsEmpty(slot, deadline) {
		return http.StatusServiceUnavailable
	}
	slot.grants = make(map[string]*streamGrant)
	slot.owner = ""
	slot.generation = ""
	slot.connectUntil = time.Time{}
	slot.quarantined = false
	return http.StatusOK
}

func (g *gateway) closeGrantLocked(slot *playerSlot, grant *streamGrant) {
	grant.cancel()
	for conn := range grant.conns {
		_ = conn.Close()
	}
}

func (g *gateway) revokeSession(sessionID, clientID string) {
	for _, slot := range g.slots {
		slot.mu.Lock()
		grant := slot.grants[sessionID]
		if grant != nil {
			if slot.owner == clientID && grant.role == "controller" {
				_ = g.fenceLocked(slot)
			} else {
				g.closeGrantLocked(slot, grant)
				delete(slot.grants, sessionID)
				_ = g.provisionLocked(slot)
			}
		}
		slot.mu.Unlock()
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

func (g *gateway) selkiesSessionsEmpty(ctx context.Context, slot *playerSlot) bool {
	endpoint := *slot.upstream
	endpoint.Path = slot.prefix + "api/sessions"
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint.String(), nil)
	if err != nil {
		return false
	}
	request.Header.Set("Authorization", "Bearer "+slot.masterToken)
	response, err := g.http.Do(request)
	if err != nil {
		return false
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return false
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, 64*1024+1))
	if err != nil || len(data) > 64*1024 {
		return false
	}
	var payload struct {
		Sessions []json.RawMessage `json:"sessions"`
	}
	if json.Unmarshal(data, &payload) != nil || payload.Sessions == nil {
		return false
	}
	return len(payload.Sessions) == 0
}

func (g *gateway) waitForSelkiesSessionsEmpty(slot *playerSlot, deadline time.Time) bool {
	for time.Now().Before(deadline) {
		ctx, cancel := context.WithTimeout(context.Background(), min(time.Second, time.Until(deadline)))
		empty := g.selkiesSessionsEmpty(ctx, slot)
		cancel()
		if empty {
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
	record, ok := g.identity(r)
	if !ok {
		g.respondJSON(w, http.StatusUnauthorized, nil)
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
	upstream, response, err := dialer.Dial(target.String(), nil)
	if err != nil {
		if response != nil {
			http.Error(w, "stream unavailable", http.StatusBadGateway)
		} else {
			http.Error(w, "stream unavailable", http.StatusBadGateway)
		}
		return
	}
	upstream.SetReadLimit(1 << 20)
	_, first, err := upstream.ReadMessage()
	if err != nil || !authRoleMatches(first, role) {
		_ = upstream.Close()
		http.Error(w, "stream authorization failed", http.StatusForbidden)
		return
	}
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
		g.sweepOnce()
	}
}

func (g *gateway) sweepOnce() {
	live, err := g.store.liveSessions()
	if err != nil {
		for _, slot := range g.slots {
			slot.mu.Lock()
			for {
				if g.fenceLocked(slot) != http.StatusOK ||
					(slot.owner == "" && len(slot.grants) == 0 &&
						len(slot.connections) == 0 && len(slot.pendingTokens) == 0) {
					break
				}
			}
			slot.quarantined = true
			slot.mu.Unlock()
		}
		return
	}
	for _, slot := range g.slots {
		slot.mu.Lock()
		for sessionID, grant := range slot.grants {
			if !live[sessionID] {
				g.closeGrantLocked(slot, grant)
				delete(slot.grants, sessionID)
				if slot.owner == grant.clientID && grant.role == "controller" {
					_ = g.fenceLocked(slot)
				} else {
					_ = g.provisionLocked(slot)
				}
			}
		}
		if slot.quarantined {
			_ = g.fenceLocked(slot)
		} else if slot.owner != "" && g.controllerConnections(slot) == 0 &&
			!slot.connectUntil.IsZero() && time.Now().After(slot.connectUntil) {
			_ = g.fenceLocked(slot)
		}
		slot.mu.Unlock()
	}
}

func (g *gateway) recover() {
	for {
		allReady := true
		for _, slot := range g.slots {
			slot.mu.Lock()
			deadline := time.Now().Add(fenceWindow)
			if err := g.provisionLocked(slot); err != nil ||
				!g.waitForSelkiesSessionsEmpty(slot, deadline) {
				allReady = false
			} else {
				slot.owner = ""
				slot.generation = ""
				slot.quarantined = false
			}
			slot.mu.Unlock()
		}
		if allReady {
			return
		}
		time.Sleep(2 * time.Second)
	}
}

func (g *gateway) run() {
	go g.recover()
	go g.sweep()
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
	return config{
		deployment: deployment, host: host, origin: origin, listen: env("GATEWAY_AUTH_LISTEN", "0.0.0.0"),
		port: port, statePath: env("GATEWAY_AUTH_DB", "/data/gateway.json"),
		proxyIP: proxyIP, masterKey: secret, slotCount: count,
	}, nil
}
