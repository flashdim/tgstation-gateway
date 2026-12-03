# Roadmap

## Goal and boundaries

The long-term goal is to enable players to use the standard Windows BYOND client
in a browser to play one operator-configured tgstation server. The first
multi-player deployment targets one Docker host, with a fixed number of
always-running player containers permanently assigned to accounts. Keep the
game server and tgstation-server separate; neither is managed by this project.

The current repository provides a per-slot BYOND player image, a landing-page
prototype with validated slot configuration, and a fixed-slot manager with
direct Traefik routes. The managed deployment is the supported deployment path
for one or more slots, including a one-slot configuration. The manager starts
persistent players but does not assign or authorize users. Landing polls configured
private Selkies endpoints for viewer occupancy, with unknown status on failed
or stale observations. The optional auth overlay adds ownership and
controller/viewer enforcement; the operator reports real-world fixed-slot
deployment verification, including per-slot temporary tokens, for #105.
See [`auth/README.md`](auth/README.md) for the verification record and runbook.
Landing links alone do not establish authenticated ownership or report
container health. Fixture results and deployment verification do not establish
complete authenticated gameplay or compatibility on other configurations.

This is a private, self-hosted solution. Access control and connection security
are the operator's responsibility outside the project. The gateway must still
isolate sessions and provide a clear, enforceable boundary for those external
controls. Do not assume a particular proxy or identity provider.

Milestones are ordered by dependency, not dates. An item is complete only when
its acceptance criteria are demonstrated and documented. Exact implementation
choices and performance targets remain open until supported by measurements.

## 1. Player image foundation — in progress

Provide a reusable per-slot Wine/BYOND image for the managed multi-slot
deployment. The image can run independently for development and image testing,
but a standalone player deployment is not supported.

- Build a version-selectable BYOND client from the community mirror with Wine,
  Winetricks dependencies and browser streaming; support an optional checksum.
- Start the BYOND pager or connect directly to an operator-configured server;
  expose the streaming endpoint and provide local Compose examples.
- Use Selkies' EGL KDE Plasma desktop with KWin on Wayland by default and
  Plasma on X11/Xvfb as a comparison mode; support optional AMD/Intel GPU access.
- Keep seccomp enabled with a narrowly scoped exception for Wine's 32-bit
  `socket` syscall; use the same profile in examples and smoke tests.
- Build and publish the development image before CI validation; publish the
  release image only after it passes tests and smoke tests.

**Progress:** CI has built, smoke-tested and published the desktop-free `dev`
image. A user report confirms that the menu, dialogs and audio work, but the
game scene becomes black with a few solid-color tiles after joining, with and
without GPU access. Installing native `d3dx9_43` did not improve the scene.
With DXVK 2.7.1, the map stayed black; Dream Seeker loaded DXVK's D3D9 library
and logged device resets, but its viewport did not show a DXVK HUD. The map
also remained black with Wine 11.15, Ubuntu's stock Xvfb and Selkies'
Wayland/XWayland session. The same BYOND version was reported working on the
same GPU with Proton 11.0-2. Using Proton's D3D9 DXVK library with Wine did
not fix the map, although Dream Seeker loaded it. The image now installs
32-bit FreeType and Fontconfig, which removed FreeType errors in a separate
Proton Wine initialization test, but did not resolve the black map.
In disposable comparisons, Ubuntu Wine 10 rendered the scene but fancy chat and
the stat panel failed; standalone Proton Wine 11.0-2 rendered the scene and
panels, but initially showed two extra dialogs under Wayland/XWayland. The user
now reports those windows appear briefly and disappear after connecting, and
that there are no major rendering issues after restoring Ubuntu Wine packages
as runtime dependencies. The dialog cause was not isolated and no suppression
was added. The Openbox maximization rule made no reported size change and was
removed.

The previous image used checksum-pinned Proton Wine 10.0-4 as the active
runtime, Ubuntu's pinned Wine packages for runtime dependencies, and BYOND
516.1689. CI built and published that image after a retry; X11 and Wayland
startup smoke tests and Wine runtime checks passed. The first build attempt
failed during core-font registration after a Wine connection reset, but the
retry passed. These checks do not prove interactive gameplay, game-scene
rendering, WebView compatibility, or complete dialog behavior.

The active runtime is checksum-pinned standalone Proton Wine 10.0-4; Ubuntu
Wine 10 packages provide runtime dependencies. WineHQ staging and GE-Proton
experiments were reverted and are not part of the current image. Its graphics
setup runs BYOND's bundled DirectX installer for `d3dx9_43`, verifies the
installed DLL against BYOND's CAB, and configures the native DLL override.
Graphics setup also installs checksum-verified DXVK 3.1.1. An earlier attempt
to install native `d3dx9_43` did not improve the scene, but the user reports that restoring
BYOND's bundled DirectX installer fixed the lighting rendering issue in the
current setup. This points to the bundled installer being important for
lighting in that test; it does not establish the underlying mechanism or
guarantee compatibility across other hosts/configurations. Startup and runtime
checks still do not prove gameplay or rendering. A Mesa Vulkan experiment
added i386 and x86_64 drivers and lavapipe ICD manifests, but did not improve
rendering; those additions have been removed.
Build and interactive compatibility on other configurations remain to be
verified; prior results are not proof of universal gameplay compatibility.

The image leaves display sizing to Selkies and the browser instead of locking
it to 1920x1080. The Plasma panel pins only a Reset Session shortcut that
restarts the supervised client, uses a task manager that shows window labels
with icons, and dodges application windows. The system tray scales icons with
the panel, always shows audio volume, and disables Clipboard, Camera Indicator,
Disks & Devices, Keyboard Layout, Lock Keys Status, Disk Quota, Input Method,
Media Player, Notifications, Trashcan and Weather Report. The digital clock is
also present in the panel. Login configuration targets the Plasma 6 system tray
containment directly. These customizations are unverified in an interactive
session.

Earlier testing found that removing Selkies' `LD_PRELOAD` restored game and
stat-panel rendering in its test environment; it did not establish the cause
of other rendering behavior. A direct launch to the configured host has been
observed. A complete authenticated gameplay session and release publication
remain unverified.

The user has since confirmed that the direct-server startup cycle—opening
Dream Seeker once, closing it, then launching it again—reliably achieves the
corrected-DPI goal in their setup. If the first instance does not close within
15 seconds, the launcher stops BYOND and the session's Wine server before
relaunching; it does not start a second client if Wine shutdown cannot be
confirmed. This confirms the reported DPI behavior for that setup, not general
gameplay or rendering compatibility. The current launcher instead starts the
BYOND pager without a server URL, enables hardware graphics, and disables guest
login. A separate connector starts Dream Seeker only with a connected viewer and
a matching saved key; that path and its DPI behavior remain unverified.

Blank BYOND panels (issue #89) were reproduced with the published image in X11
mode against a local test world, not tgstation: when Dream Seeker started
before the pager's shared WebView2 instance had a renderer, its browser panes
stayed blank in every trial. Waiting for that renderer before marking the pager
ready rendered them in each trial. This timing fix is unverified with
tgstation, Wayland mode, login, and pager panes.

**Exit:** a clean build starts the streaming service and BYOND process, with
build, configuration and limitations documented. The smoke test does not
demonstrate interactive play or the release publish.

## 2. Verify real gameplay

Prove that the image is usable against an actual tgstation server before
deploying multiple fixed account containers around it.

- Manually verify browser connection, BYOND login and joining a test server.
- Reproduce and diagnose the reported black game scene with solid-color tiles;
  record the client, Wine and rendering configuration for each test.
- Verify map rendering, TGUI/WebView2, keyboard and mouse input, sound,
  dialogs, pager/tray behavior, disconnect and reconnect; record supported
  versions and limitations.
- Measure startup time, responsiveness and per-player CPU, memory, GPU and
  bandwidth requirements. Compare software and available GPU rendering rather
  than assuming either is sufficient.
- Test two independent clients for shared source IP and BYOND computer-ID
  behavior; document implications for bans and operator policy.

**Exit:** record a reproducible test environment and results for a playable
session, including any unresolved compatibility, performance or identity
limitations. Define deployment budgets from those measurements.

## 3. Fixed single-host account slots

Run one persistent container per configured account, independent of browser
connections. Use stock Selkies disconnect behavior and keep the player image
independently usable.

- Provision the configured count, isolated data and per-account credentials;
  document resource limits, restart behavior and operator cleanup.
- Route browser traffic to the corresponding account. Verify ownership at the
  external access-control boundary before routing; an account name or path
  alone must not grant access.
- Test failures, container recreation and host restart without affecting
  unrelated containers or exposing Docker to players.

**Exit:** integration tests demonstrate two isolated fixed slots, correct
routing and ownership enforcement, failure recovery and safe data handling.
External access controls remain required.

**Optional pausing (#133):** with the auth overlay the manager can pause idle
players and resume them on an authenticated join, optionally stopping long-paused
ones. Tests use a fake Docker CLI and a gateway fixture; recovery of a paused
Wine/BYOND/Selkies session in real gameplay is unverified and must be recorded
separately. See [`manager/README.md`](manager/README.md#pausing-and-on-demand-resume).

### Optional authenticated slot ownership contract

This is the selected contract for [#48](https://github.com/flashdim/tgstation-gateway/issues/48)
and its design issue [#99](https://github.com/flashdim/tgstation-gateway/issues/99).
The role gateway and managed-stack integration are implemented on PR #112;
the operator reports deployment verification for #105, while full gameplay
validation remains separate. The deployment
target is the managed fixed-slot stack; a player image instance is a per-slot
building block, not a supported standalone deployment.

#### Client identity

| Option                                                                                                                                         | Login experience and operator work                                                                                                                                                                   |
| ---------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Authelia with Traefik ForwardAuth](https://www.authelia.com/integration/proxies/traefik/)                                                     | Local or LDAP user accounts, passwords and optional MFA. Less infrastructure than a new OIDC stack, but account provisioning and recovery replace rather than implement a one-key login.             |
| [Keycloak](https://www.keycloak.org/documentation) with [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/configuration/integration/) | OIDC sign-in and centralized recovery; best if operators already run SSO. A new deployment adds a realm, user management, OAuth client configuration and a proxy. Keycloak alone is not ForwardAuth. |
| Purpose-built key/session service behind Traefik ForwardAuth                                                                                   | One operator-issued key, no username or IdP. Small operational footprint but the project must own secure issuance, rate limits, session management and revocation.                                   |

**Decision (updated by #121):** use anonymous per-tab guest bearer sessions for
this optional private deployment. A public same-origin `POST /api/session/init`
creates a random 256-bit token, hashed in the auth store with a 24-hour expiry.
The landing page stores it in `sessionStorage` and attaches it to API calls.
Each guest is its own owner; this is not user authentication or admission control.
The player bridge preserves the token on HTTP/assets and WebSockets without
shared cookies or URL credentials. The Chromium fixture verifies two-tab
isolation and reconnect, not real Selkies/BYOND gameplay. See `auth/README.md`
for browser prerequisites, reported real-world verification and repeat checks.

The previous key-login flow remains available for compatibility:

- Provision an opaque client ID and issue a random 256-bit bearer key once
  through a private operator channel. Store only a one-way verifier and
  revocation metadata in the persistent auth database; rate-limit login.
  Clients can save the key in a password manager; do not keep it in URLs or
  browser application storage, or write keys or session IDs to logs.
- Exchange the key via a TLS, same-origin login POST for a random, revocable
  server-side session with a host-only `Secure`, `HttpOnly`, `SameSite=Lax`
  cookie. Start with a 24-hour absolute expiry. Each browser gets its own
  session; tabs sharing a cookie share a login. The stable identity is the
  client ID, not the key, browser, IP or BYOND account.
- Logout invalidates the current browser session and its streams and grants,
  not other devices. An operator who verifies the requester out of band can
  replace a lost key without changing the client ID; there is no way to
  retrieve the old key. Rotation or client revocation invalidates all old
  sessions and grants and releases any lease after control is fenced off.

#### Ownership and presence

- `GET /slots.json` is read-only. Report `ownership` as `free`, `yours`,
  `occupied` or `unknown`, separately from nullable `in_use` streaming
  occupancy. Mark the response `Cache-Control: no-store`; do not expose
  another client's ID. Landing offers **Play**,
  **Reconnect** or **Watch** from ownership, not viewer count. Unknown
  disables authenticated joins; occupancy failure alone does not grant or
  revoke access.
- Only an authenticated, CSRF-protected `POST /_gateway/slots/{slot}/join` can obtain a
  role. `{slot}` is a configured slot ID, not a backend address. One atomic
  transaction assigns a free slot or returns `controller` for its existing
  owner or `viewer` for another authenticated client on an occupied slot.
  Allow one controller lease per client across all devices (`409` on a join
  to a free slot if the client already holds another); viewing never claims or
  renews a lease. Reject unknown slots (`404`), missing/expired authentication
  (`401`), and unavailable authority (`503`). On success return
  `200` with `{"role":"controller|viewer","stream_path":"<same-origin path>"}`
  (`role` is one of the two values). Keep grants server-side and bind them to
  the browser session, slot, role and lease generation. No GET, asset, status
  request, prefetch or socket upgrade can claim a slot. An occupied-slot watch
  action sends `{"intent":"watch"}` and returns `409` if the slot became free;
  that request must never accidentally claim it.
- Start with 30 seconds to connect after a claim or to reconnect after the
  last live controller disconnects. Count only controller transports reported
  by the trusted streaming boundary, with unique connection IDs, not browser
  events, tabs, HTTP requests or `/api/sessions`. One surviving controller
  connection keeps the lease; viewer connections never count. Use transport
  liveness checks at most five seconds apart with a 15-second timeout since
  the last confirmation for unclean loss. Expiry and reconnect race in the
  ownership transaction using server time and the current generation.
- At release or expiry, invalidate grants and close old streams before making
  the slot claimable. If teardown cannot be confirmed, quarantine the slot.
  Viewers disconnect on release and explicitly rejoin; never promote them.
  A former owner has no priority after release: a fresh join can win a free
  slot or get viewer access if someone else won.
  Voluntary release is a CSRF-protected owner-only `POST /_gateway/slots/{slot}/release`,
  not a tab-close notification.
- Persist client records and auth sessions, not ownership across restarts.
  Rotate the lease epoch and invalidate all grants on authority or streaming
  boundary restart; reopen claims only after fencing prior transports.
  Keep the fixed slot-to-account mapping and volumes. Release does not reset
  BYOND or the desktop. Viewers and successive controllers may see the same
  screen, audio, account and residual data; use this only within a trusted
  group. No gateway key provisions or logs into a BYOND account.

#### Streaming decision: Selkies secure mode, WebSockets only

Use secure mode on the existing Selkies 2.2.1 pin; no upgrade is indicated
for this mechanism. `#shared` is only a UI hint. The
[2.2.1 secure-mode documentation](https://github.com/selkies-project/selkies/blob/d6b9351421bd503ffa89bdee78e2bce758b1ffe5/docs/secure-mode.md)
describes server-side roles and live revocation. A disposable loopback probe
of the exact `player/Dockerfile` base digest on amd64 (X11, WebSockets, slot subfolder,
Basic auth and collaboration off) confirmed:

- The installed package reports 2.2.1 and exposes `--master-token` and
  `--tokens-file`. Distinct tokens on raw WebSockets without a `#shared`
  fragment received `AUTH_SUCCESS` with their provisioned controller or viewer
  roles. The viewer was denied token-table updates (`401`) and file listing
  (`403`).
- Removing the controller token via `POST /api/tokens` closed its established
  socket while the separate viewer remained connected. At the pinned 2.2.1
  source, revoked/role-changed sockets close with `4002`, invalid tokens close
  with `4001`, and reconnect rate limiting uses `4029`. A revoked token's retry
  upgraded but closed (`4001`) without application messages in the probe.
  Authorize before upgrade at the gateway; Selkies' HTTP `101` alone proves
  neither role nor presence. The gateway must observe the post-upgrade
  `AUTH_SUCCESS` message and its role before counting a controller transport.
- The shipped [`provision_tokens`](https://github.com/selkies-project/selkies/blob/d6b9351421bd503ffa89bdee78e2bce758b1ffe5/src/selkies/websockets_mode.py#L8052-L8077)
  schedules live reconciliation asynchronously. `POST /api/tokens` replaces
  the entire token table, and the HTTP response does not await established
  socket teardown. `--tokens-file` polling adds up to two seconds before
  reconciliation. Serialize table updates and track/close gateway-relayed
  sockets; neither a successful token-table write nor HTTP `101` is a teardown
  acknowledgment. Confirm fencing before returning a slot to `free`.

The #103 gateway implementation uses one private master credential per slot
and serializes whole-table updates for each player. Random upstream tokens are
scoped to browser-session grants, slots, roles and lease generations; tokens
stay out of browser URLs, cookies and logs. The gateway terminates browser
WebSockets, supplies the Selkies token subprotocol only on private upstream
connections, and injects grant tokens in private API requests. It counts
controller presence only after Selkies confirms the role. Collaboration is
disabled, and token management, transport switching and unknown APIs are not
publicly reachable.

The optional `tests/test_selkie_gateway.py` test was run against the exact
supported Selkies image digest. It verified controller keyboard input reaches
X11, viewer keyboard input is denied, privileged viewer APIs are rejected, and
release closes an established controller stream. The gateway also probes each
revoked token until Selkies rejects it and polls the master-authenticated
`/api/sessions` endpoint until no upstream streams remain; if either check
fails within five seconds, the slot remains quarantined. Gateway startup and
authorization-store failures also quarantine slots until tokens and streams
are confirmed clear. Go fixture tests cover forged credentials and URLs,
viewer-denied APIs, and cross-slot isolation.

Those automated checks alone do not verify browser media, gameplay, two real
slots or the operator's proxy/firewall configuration. For
[#105](https://github.com/flashdim/tgstation-gateway/issues/105), the operator
subsequently confirmed real-world deployment results and per-slot temporary
token assignment. The [operator runbook](auth/README.md) records that report,
repeat checks and missing environment/timing details; full gameplay and broad
browser compatibility remain unverified. WebRTC and alternate transports
remain out of scope.

#### Trust boundary and follow-up

The optional deployment serves landing and guest initialization publicly, but
must route backend player HTTP and WebSocket paths through the authenticated
boundary, not the existing direct Traefik routes. Strip inbound reserved identity, role and forwarding headers
before authentication; accept forwarding metadata only from explicitly
trusted proxies. Preserve Authorization to the gateway, which validates the
bearer token itself; identity headers alone never authenticate. Legacy
ForwardAuth validates the session cookie and returns only
the verified `X-Gateway-Client-ID` and `X-Gateway-Session-ID` on success.
Accept those headers only from the isolated proxy hop; never accept a browser
role or use ForwardAuth success alone to authorize streaming. Keep the cookie
available to ForwardAuth, then remove browser credentials and internal
identity headers before the Selkies hop; only the role boundary may supply
upstream credentials. Retain origin checks, require TLS, isolate player
origins from browser and untrusted network access, and keep Docker and
administrative APIs private. Landing's private occupancy poll is read-only.

The role boundary authorizes relevant API requests, upgrades and reconnects.
Unknown routes and viewer access to privileged APIs are denied; Selkies itself
enforces viewer input denial. Ownership is intentionally single-gateway and
single-host, not a distributed lease service: do not run multiple gateway
instances. The gateway checks persisted session authority every second; if the
store is unavailable, it quarantines slots, closes streams and requires
confirmed Selkies token rejection and an empty backend session list before
reopening them. Never reassign a slot while the old control path or credential
remains usable.

Implementation handoff: [#100](https://github.com/flashdim/tgstation-gateway/issues/100)
authentication; [#101](https://github.com/flashdim/tgstation-gateway/issues/101)
atomic join; [#102](https://github.com/flashdim/tgstation-gateway/issues/102)
presence and release; [#103](https://github.com/flashdim/tgstation-gateway/issues/103)
stream enforcement (implemented on PR #112); [#104](https://github.com/flashdim/tgstation-gateway/issues/104)
landing; [#105](https://github.com/flashdim/tgstation-gateway/issues/105)
deployment validation (operator-reported verification documented in
`auth/README.md`, including per-slot temporary tokens).

## 4. Private deployment readiness

Make the single-host system practical to operate without presenting it as
public or multi-host infrastructure.

- Validate multiple real clients, including simultaneous logins and gameplay,
  against the configured server. Resolve or clearly document shared-IP and
  computer-ID limitations without bypassing server bans.
- Test resource exhaustion, disconnects, container crashes, host
  restarts and cleanup of session data. Verify credentials and player data do
  not leak between sessions or into logs, images or caches.
- Document installation, upgrades, capacity planning, troubleshooting,
  backup/recovery expectations and the external access-control contract.
- Review isolation, dependency updates and redistribution/hosted-use terms for
  BYOND and other third-party components before publishing or deploying.

**Exit:** demonstrate the documented private deployment with multiple
players, measured limits and recovery procedures; disclose remaining risks and
unsupported configurations.

## Later considerations

Multi-host scheduling, high availability, multiple server destinations and
other scaling features are outside the first deployment target. Revisit them
only after the single-host milestones establish actual requirements.
