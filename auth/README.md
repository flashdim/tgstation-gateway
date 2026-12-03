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

## On-demand resume

With `GATEWAY_PAUSE_IDLE_SECONDS` greater than zero the gateway cooperates with
the manager's pausing (see [`../manager/README.md`](../manager/README.md#pausing-and-on-demand-resume)).
A `play` join for an unowned slot, from a live session that holds no other
slot, writes a resume request to the `slot_control` volume and returns `202`
with `state: "starting"`, a `wake_deadline` and a `server_time` (both Unix
timestamps in milliseconds)
until the manager reports the slot running; failures
return `503` with state `failed`, `limit` or `timeout`. `watch` joins and
requests for owned slots never resume a container. `GET /_gateway/ownership`
reports `parked` for unowned slots the manager has paused or stopped. The
gateway keeps a lease file fresh for slots that have an owner so the manager
never pauses them. It has no Docker access.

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

## Operator runbook

Run commands from the repository root. Follow the root README's authenticated
startup example using both Compose files. Keep the deployment ID, slot count,
hostname and master secret stable across restarts. Store configuration privately
(restrict any `.env` file to its operator; never commit it). Pin deployed image
digests when recording a reproducible installation; `latest` is mutable.

Before starting:

- Configure DNS, a valid HTTPS certificate and the named Traefik entrypoint.
  Preserve slot prefixes and WebSocket upgrades; do not strip `/LGplayerNN/`.
  Support long-lived WebSockets and do not cache authenticated responses.
- Set `GATEWAY_AUTH_PROXY_IP` to Traefik's exact, stable container address on
  the shared network, not an arbitrary client address or subnet. Recheck it
  after recreating Traefik. Keep that network restricted to trusted services.
  Strip reserved identity, role and forwarding headers at the proxy, as the
  overlay does; headers alone must never establish an identity.
- Publish only Traefik's intended ports. Do not publish auth port 8000, player
  port 8080, or connect players to the public proxy network. The backend
  network is private by topology, not a firewall against host administrators
  or containers attached by a privileged operator.
- Restrict both the manager's Docker socket and Traefik's Docker-provider
  access. Daemon access is host-root-equivalent; a read-only socket mount does
  not make the API read-only. Do not expose it, the Traefik dashboard or
  administrative APIs to players. Auth and landing need no Docker socket.

After startup, check service state and the manager's reconciliation logs:

```sh
docker compose -f compose.yaml -f compose.auth.yaml ps
docker compose -f compose.yaml -f compose.auth.yaml logs --tail=100 manager auth
```

Player containers are manager-created, not Compose services. Slot `LGplayer01`
maps to `<deployment-id>-player01`, `/LGplayer01/`, and its own BYOND documents
and data volumes; similarly for subsequent two-digit slots. Guest identities
temporarily control these fixed slots, not newly created personal containers.
One identity can hold only one controller lease; other identities can watch
an occupied slot but are never automatically promoted.

Provision each slot's matching BYOND account manually through the BYOND pager
in a private maintenance session, without viewers, and save its key there.
Gateway tokens do not provision BYOND accounts or replace their credentials.
The connector requires a saved matching key and a connected Selkies viewer.
Keep BYOND credentials out of Compose configuration, images, logs and caches.
Do not bypass server bans to work around shared source IPs or computer IDs;
cross-slot identity collisions and server policy still need operator checks.

### Shutdown, recovery and retained data

Block external admission during maintenance. Stop the manager first so it
cannot restart players, stop auth to close gateway streams, then explicitly
stop each configured player before taking down Compose:

```sh
docker compose -f compose.yaml -f compose.auth.yaml stop manager
docker compose -f compose.yaml -f compose.auth.yaml stop auth
# Example for the default deployment ID with two configured slots:
docker stop tgportals-player01 tgportals-player02
docker compose -f compose.yaml -f compose.auth.yaml down
```

Substitute the actual deployment ID and every configured slot. `down` alone
does not stop manager-created players, and they can keep the backend network
attached. Do not use global Docker prune commands. For decommissioning, verify
each player's project/deployment/slot/role labels before removing its container
and, only after an explicit data-retention decision, its volumes. Keep
unrelated containers and volumes untouched.

Restart with the same configuration and both Compose files. The manager
recreates its owned players on startup with retained data, and reconciles every
ten seconds. Auth restart retains valid sessions but discards ownership and
grants. It clears old Selkies tokens and confirms streams are gone before
reopening claims; users must explicitly join again. Run only one auth instance.
An unavailable auth store or failed teardown quarantines affected slots;
unavailable players must not be bypassed with direct routes. Restore the
database, secret, network or player service, then retry after fencing succeeds.
A health check is not proof of streaming or safe reassignment.

Release, logout and reassignment do **not** reset the desktop, BYOND login,
screen, audio or saved files. Viewers and successive controllers may see them.
Persistent `<deployment-id>-playerNN-byond` and `-data` volumes survive player
recreation; legacy `-wine` volumes may also remain after migration. Backups
contain sensitive player data. Restrict and encrypt backups, define retention,
and sanitize a slot offline before assigning it outside the trusted group.
Stopping containers or running `down` is not data erasure.

### Secrets and key lifecycle

- Preserve `GATEWAY_SELKIES_MASTER_SECRET` privately: the manager and auth derive
  matching per-slot master credentials from it and the deployment ID.
  Rotate it during maintenance with players stopped, update both services,
  and recreate the manager/auth together using both Compose files before
  reopening admission. Do not rotate just one side.
- Temporary upstream Selkies tokens are separate from guest bearer tokens.
  They are bound to a browser session, slot, role and lease generation; the
  gateway provisions and revokes them, including on release/reassignment.
  Never distribute master credentials or manually copy token tables to players.
- Protect the `auth_data` volume (`/data/gateway.json`). It persists guest
  session verifiers and legacy client/session records, not slot leases.
  Back it up only with services stopped and restrict access. Restoring an old
  database can restore previously revoked sessions/keys; do not treat rollback
  as revocation. After compromise, stop access and invalidate affected records
  or deliberately reset the auth store, accepting loss of all identities.
- Legacy keys can still be managed privately with
  `docker compose -f compose.yaml -f compose.auth.yaml exec auth /gateway issue`,
  or `/gateway rotate -- CLIENT_ID` and `/gateway revoke -- CLIENT_ID` in the same
  command. The `--` ensures IDs beginning with `-` are not parsed as options.
  Issue/rotate print a secret once: never capture that output in
  shared logs. Rotation/revocation invalidates that client's old sessions.
  Guest tokens instead expire after 24 hours or are invalidated by logout;
  closing a tab loses the token but is not immediate server-side revocation.

## Verification record and repeat checks

For [#105](https://github.com/flashdim/tgstation-gateway/issues/105), the operator
reported that the requested real-world deployment results were verified and
separately confirmed per-slot temporary token assignment. This is an
operator-reported result, not a new browser run performed for this documentation
update. The report covers the issue's authenticated fixed-slot deployment scope;
no browser/OS versions, image digests, measured timings or per-case traces were
supplied. Do not infer universal browser compatibility or gameplay acceptance.

Use the following acceptance checks after changes to images, networking or
proxy configuration, with two independent browser profiles/identities and two
real managed players through HTTPS Traefik (not fixture backends):

- Race **Play** for a free slot: exactly one controller wins and the other
  receives viewer access. Verify controller keyboard/mouse operation, denied
  viewer input and privileged APIs, and a separate slot's isolation.
- Reconnect the owner; disconnect its last controller while a viewer stays.
  The viewer must not renew ownership or be promoted. The configured
  connect/reconnect grace is 30 seconds; unclean transport loss also needs
  liveness detection. These are configuration values, not measured guarantees.
- Release and reassign: old controller/viewer streams and temporary credentials
  must stop working before a new controller can claim. Retry stale requests
  and WebSocket reconnects; require a fresh authorized join.
- Check missing/expired authentication, forged identity/role/forwarding headers,
  cross-slot URLs and credentials. None may obtain another slot's control.
  From the player network's untrusted side, verify direct origins are
  unreachable, not merely absent from the landing page.
- Stop auth, a player and the auth store in separate maintenance tests; check
  unknown/unavailable status, closed streams where authority is lost, and
  fail-closed recovery before reassignment. Verify logout and expiry too.

The automated Chromium guest-flow fixtures cover independent tabs,
HTTP/XHR/assets, WebSockets and reload; pinned real-Selkies tests cover role
enforcement and fencing. Fixture results alone do not prove real browser
streaming security. The supported transport is Selkies secure-mode WebSockets,
not WebRTC or alternate transports. HTTPS, service workers and session storage
are required; other browser/version combinations need their own checks.
Full BYOND gameplay, broad player-UI/browser compatibility, capacity and timing
guarantees remain unverified by this deployment report.

The base `compose.yaml` remains the unauthenticated managed example: protect
every route externally, including for one slot. Keep any direct player runs
local-only for image development, with loopback-bound ports and
`manager/seccomp.json`; they are not supported standalone deployments or
evidence of authenticated streaming/gameplay. Neither example gains ownership
enforcement merely by linking to a slot.
