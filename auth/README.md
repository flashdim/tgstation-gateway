# Authorization gateway

`auth/` contains the optional Go authorization and streaming gateway, plus a
small command-line service for issuing, rotating, and revoking client keys.
The gateway can be added to the managed deployment with the root
[`compose.auth.yaml`](../compose.auth.yaml) overlay.

## Components

- `gateway.go` validates login sessions and routes authenticated HTTP and
  WebSocket requests to the configured player slot.
- `state.go` stores client keys, sessions, and revocation state in the
  persistent auth data directory.
- `main.go` provides the `serve`, `issue`, `rotate`, and `revoke` commands.
- `service.py` is the earlier Python authorization service retained for its
  compatibility tests; the current Compose overlay uses the Go gateway.

The landing page automatically calls the public, same-origin
`POST /api/session/init` endpoint when it has no token. It returns
`{"token":"…","expires_in":86400}` with `Cache-Control: no-store`; no login or
request body is required. Each guest gets a cryptographically random 256-bit
opaque token and a distinct ownership identity. Only the token's SHA-256 hash,
session ID and 24-hour absolute expiry are stored in the private auth database.
Expired records are pruned on initialization; valid tokens survive gateway
restarts, but slot grants do not.

The browser stores the token under `gateway_session_token` in `sessionStorage`
and sends it in the `Authorization` header using the `Bearer` scheme on API calls.
Reloading retains the identity; a fresh independent tab gets another identity.
Duplicating a tab or opening one with an opener can copy browser session storage,
so those tabs may share an identity. Clearing storage or closing the tab loses
access to its token; it is not recoverable. A `401` clears the landing token,
and the next refresh initializes a new guest. Logout with the bearer header
invalidates that token and its grants/streams.

Native player asset requests use a same-origin service worker to attach the
tab's token. The slot root serves only a bootstrap page without credentials;
all backend assets and APIs still require a valid session. The gateway injects
the browser bridge before player scripts in the authenticated HTML entrypoint.
Browser WebSockets cannot set an Authorization header, so the bridge instead
uses the `gateway.token.<token>` subprotocol. Selkies opens its stream socket
in a Web Worker by default, so the bridge also adds the subprotocol to the
Selkies socket worker's `open` message; a Selkies client that changes that
message format will be rejected with 401. The gateway consumes the subprotocol and sends
only its own role-scoped Selkies credential upstream. Tokens are never placed
in URLs or shared browser cookies. HTTPS, JavaScript, session storage and service
workers are required; browsers that block these fail closed.

Slot joins and releases remain explicit requests; a controller lease is distinct
from a viewer grant. Client-supplied identity/role headers are not authoritative.
Missing, expired, malformed or unknown bearer tokens cannot authorize requests;
an invalid Authorization header never falls back to a cookie. The old
operator-issued key login, cookie sessions, and `issue`/`rotate`/`revoke` CLI
remain available for compatibility, but are not needed for guest enrollment.

For authenticated occupancy status, the gateway polls each player's Selkies
sessions endpoint with its per-slot master token. `GET /_gateway/occupancy`
requires a valid session and returns only a mapping of slot names to `true`,
`false`, or `null` (unknown); it does not expose credentials or session data.
Polling failures and stale results remain unknown and do not change ownership.

## Deployment boundary

Use the auth overlay only with the manager configured for the same deployment.
It routes player traffic through the gateway and connects players to a private
deployment network rather than exposing their routes directly through Traefik.
The overlay requires `GATEWAY_AUTH_PROXY_IP` and
`GATEWAY_SELKIES_MASTER_SECRET`; see the root README for Compose defaults and
setup commands.

The gateway is a single-host component, not a replacement for operator-managed
TLS, network restrictions, or host security. **Guest tokens track ownership,
not trusted users or admission:** anyone who can reach initialization can obtain
one, and one person can create multiple guests. Initialization has its own
gateway-wide limit of 120 tokens per minute and legacy login a separate limit of
ten attempts per minute (both 429 with Retry-After). The landing page shows the
HTTP status of a failed initialization and waits for Retry-After (or 10 seconds)
before its polling retries. These limits are not abuse protection. Apply any admission limits externally. Never
log Authorization or WebSocket subprotocol headers, and protect this origin
against untrusted scripts/XSS because session storage is readable by JavaScript.
Keep the auth data volume and issued client keys private. Do not expose the
Docker API or player backends to clients. Player desktops and their data are shared by authorized viewers of a
slot; this design does not create per-user desktops or BYOND accounts.

The guest browser flow is tested in Chromium against fixture backends, including
independent tabs, HTTP/XHR/assets, WebSockets and reload. Manually verify the
operator's HTTPS/proxy setup, service-worker support, Play/Watch/Reconnect,
expiry/logout and real Selkies streaming before deployment. Other browsers,
the complete player UI, and interactive BYOND gameplay remain unverified.
