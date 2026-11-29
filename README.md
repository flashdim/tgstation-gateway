# tgstation-gateway

<p align="center">
  <a href="https://github.com/flashdim/tgstation-gateway/actions/workflows/ci.yml"><img src="https://github.com/flashdim/tgstation-gateway/actions/workflows/ci.yml/badge.svg?branch=main" alt="Build status"></a><br>
  <img src="https://img.shields.io/badge/Status-mostly%20broken-red?style=flat-square" alt="Status: mostly broken">
  <img src="https://img.shields.io/badge/Gameplay-risky-orange?style=flat-square" alt="Gameplay: risky">
  <img src="https://img.shields.io/badge/Copilot-Robusted-blueviolet?style=flat-square" alt="Copilot: Robusted"><br>
  <a href="https://www.docker.com/"><img src="https://img.shields.io/badge/Docker-2496ED?style=flat-square&amp;logo=docker&amp;logoColor=white" alt="Docker"></a>
  <a href="https://github.com/selkies-project/selkies"><img src="landing/assets/selkies-logo.png" alt="Selkies" height="24"></a>
  <a href="https://www.byond.com/"><img src="landing/assets/byond-logo.png" alt="BYOND" height="24"></a>
  <a href="https://github.com/Kron4ek/Wine-Builds"><img src="https://img.shields.io/badge/Proton%20Wine-10.0--4-722F37?style=flat-square&amp;logo=wine&amp;logoColor=white" alt="Proton Wine 10.0-4"></a>
</p>

The repository provides an experimental BYOND player image and a fixed-slot manager. Deploy through the multi-slot stack, configuring one or more slots; the player image runs one desktop per slot and does not host a game server. A complete authenticated gameplay session has not been verified.
<img src="docs/landing-desktop.png" alt="Landing page rendered by the CI landing-screenshot job">

## Architecture

```mermaid
flowchart LR
    Browser["Player browser"] -->|"opens page"| Landing["Landing page<br/>(slot links)"]
    Landing -.->|"selected slot URL<br/>(browser follows link)"| Proxy["Operator proxy<br/>(access control, TLS)"]
    Proxy -->|"slot 1 path"| Selkies1
    Proxy -->|"slot N path"| SelkiesN
    subgraph Players["Player containers (one per slot)"]
        subgraph Player1["Player container: slot 1"]
            Selkies1["Selkies streaming<br/>(video, audio, input)"] --> Desktop1["KDE Plasma<br/>(KWin, Wayland or X11)"]
            Desktop1 --> Wine1["Proton Wine 10.0-4<br/>+ DXVK"]
            Wine1 --> Client1["BYOND client<br/>(Dream Seeker)"]
        end
        subgraph PlayerN["Player container: slot N"]
            SelkiesN["Selkies streaming<br/>(video, audio, input)"] --> DesktopN["KDE Plasma<br/>(KWin, Wayland or X11)"]
            DesktopN --> WineN["Proton Wine 10.0-4<br/>+ DXVK"]
            WineN --> ClientN["BYOND client<br/>(Dream Seeker)"]
        end
    end
    Landing -.->|"optional status query"| Server
    Client1 -->|"BYOND protocol"| Server["Operator-configured<br/>BYOND game server"]
    ClientN -->|"BYOND protocol"| Server
```

The game server is outside this repository. The dashed arrow shows the browser
following a selected slot URL to the proxy; the landing page does not forward
player traffic. The manager creates one player container per configured slot
and registers its route with Traefik. Access control and TLS remain operator
responsibilities.

## Deploy managed slots

Use the multi-slot deployment for one slot or more. It requires Docker Compose,
an existing Docker network shared with Traefik, a public hostname and an
operator-configured BYOND server. For a one-slot deployment:

```sh
export GATEWAY_PLAY_HOST=play.example.org
export GATEWAY_SLOT_COUNT=1
export BYOND_SERVER=game.example.org:1337
docker compose -f examples/compose.traefik.yaml up -d
```

Increase `GATEWAY_SLOT_COUNT` to add slots. The player image remains
manager-independent as a build artifact and for image-level testing; the
standalone single-player Compose deployment is not supported. See
[Managed slots behind Traefik](#managed-slots-behind-traefik) for network,
access-control and lifecycle requirements.

## Landing page and occupancy

The managed stack includes the landing page. It validates slot configuration
at startup and generates `slots.js` and `slots.json` from configuration and
live viewer observations; no configuration file is mounted.

| Variable                     | Default                                   | Meaning                                                                        |
| ---------------------------- | ----------------------------------------- | ------------------------------------------------------------------------------ |
| `GATEWAY_PLAY_HOST`          | required                                  | DNS name served by Traefik                                                     |
| `GATEWAY_PLAY_SCHEME`        | `https`                                   | Public scheme used in slot links                                               |
| `GATEWAY_SLOT_COUNT`         | `4`                                       | Number of slots, 1–99; use `1` for one managed slot                            |
| `GATEWAY_ACCOUNT_PREFIX`     | `LGplayer`                                | Slot accounts are the prefix plus a two-digit number (`LGplayer01`)            |
| `GATEWAY_SLOT_PATH`          | `/{account}/`                             | URL path per slot; `{account}` and `{number}` are substituted                  |
| `GATEWAY_DEPLOYMENT_ID`      | `tgportals`                               | Stable deployment identity; use a unique value per deployment on a Docker host |
| `GATEWAY_QUERY_HOST`         | empty                                     | Game server DNS name or IPv4 address, as seen by the landing container         |
| `GATEWAY_QUERY_PORT`         | empty                                     | Game server BYOND port, 1–65535                                                |
| `GATEWAY_SLOT_STATUS_ORIGIN` | `http://{deployment}-player{number}:8080` | Private Selkies origin template                                                |
| `GATEWAY_SLOT_STATUS_PATH`   | slot path                                 | Private Selkies path prefix                                                    |

Occupancy comes from each player's prefixed `/api/sessions` endpoint, not
container health, BYOND player counts, or the unused session lifecycle registry.
The landing server polls these endpoints and the browser refreshes all slots
every five seconds. A nonempty session list shows **IN USE** (red, Watch);
an empty list shows **OPEN** (green, Play). Missing configuration, failed queries,
invalid responses, or observations older than 20 seconds show **UNKNOWN**,
never OPEN. Large deployments or slow/unreachable players can delay updates.
This reports connected streaming viewers, not authenticated ownership or game
activity. Watch adds `#shared` to the player link to select Selkies' viewer mode.
Play and Open player use the configured link unchanged. Status can lag, and
`#shared` is not an authorization boundary: anyone authorized for a slot can
also open its controller. If other viewers keep a disconnected owner's slot
marked IN USE, the authorized owner can open the configured player URL without
`#shared` to reconnect; the landing page does not identify or reclaim owners.
Actual viewer and reconnect behavior still requires deployment verification.

Only the operator configures status origins; they must identify trusted player
backends reachable from the landing container. No browser-supplied destination,
identity header, credentials, or session ID is used. HTTPS origins require a
trusted certificate; HTTP is intended for trusted container networks. Responses
expose only slot configuration and boolean/null occupancy, never Selkies session
details or private backend addresses. Do not publish additional backend ports or
weaken external authorization to enable polling.

The status path must match the player's Selkies subfolder, independently of
the public slot URL and any proxy path rewriting. The manager configures the
per-slot path and private origin. To verify manually, connect a viewer to each
slot, check IN USE on an already-open landing tab, disconnect and check OPEN,
then stop a player and check UNKNOWN. These paths are covered with HTTP
fixtures; real Selkies deployment behavior remains to be verified by the operator.

Set both query variables to enable the game status panel. These identify the
DreamDaemon game server, not the player-streaming host in `GATEWAY_PLAY_HOST`
or the TGS API. For example, set `GATEWAY_QUERY_HOST=game.example.org` and
`GATEWAY_QUERY_PORT=1337` in the Compose environment. The landing container
must be able to reach that host and TCP port. `localhost` refers to the landing
container itself, not the Docker host. Leave both empty to disable querying.

The panel polls the tgstation `?status` World Topic using the MIT-licensed
`byond-wire` 0.1.2 client, whose wheel and hash are pinned. The query
does not need BYOND or TGS credentials. A valid response shows the map,
connected clients, round time, and the reported `popcap` (∞ if zero, `?` if
absent).
The cap is tgstation's maximum of its configured soft, hard, and extreme
thresholds, not necessarily a strict connection limit. Time is unavailable
before the round starts. Errors, invalid replies and stale data show
**unavailable**, not offline. A successful response proves only that the
status query answered, not that joining or gameplay works. Compatibility with
the operator's actual game build remains to be verified.

For example, to list two managed slots at
`https://play.example.org/LGplayer01/` and
`https://play.example.org/LGplayer02/`:

```sh
GATEWAY_PLAY_HOST=play.example.org \
GATEWAY_SLOT_COUNT=2 \
GATEWAY_DEPLOYMENT_ID=my-gateway \
BYOND_SERVER=game.example.org:1337 \
docker compose -f examples/compose.traefik.yaml up -d
```

With more than one slot, `GATEWAY_SLOT_PATH` must contain `{account}` or
`{number}` so each slot has a distinct link. Prefixes contain 1–24 ASCII letters,
digits, `_` or `-`. Paths permit ASCII letters, digits, `.`, `_`, `~`, `/`, `-`
and the two placeholders; `.` and `..` segments, repeated slashes, percent
encoding, query strings and fragments are rejected. These checks validate the
landing configuration, not requests to the proxy. The landing page only builds
these links; the manager configures Traefik to route each path to its
corresponding player. Invalid values stop the landing container at startup
with an error naming the variable. Startup logs list each generated slot URL.

## Managed slots behind Traefik

`examples/compose.traefik.yaml` starts the landing page and a slot manager.
The manager creates one persistent player container per slot, registers its
route using Traefik Docker labels, and reconciles missing or stopped
containers. Traefik terminates HTTPS and routes `/LGplayer01/` and subsequent
slot paths directly to their corresponding players. No gateway ports are
published. Players start asynchronously; check manager logs and player health
before use.

**The default generated Traefik routes do not authenticate or authorize users.**
Anyone who reaches them can control every slot and access its persistent
data. Cloudflare proxying alone is not authentication. Protect every landing
and player route with an external access boundary and prevent direct-origin
bypasses. A middleware on the landing route alone does not protect player
routes; apply the boundary to all paths, for example on the Traefik
entrypoint. This example connects the landing and player containers to the
existing `public` network so they can resolve
`tgstation`. **Any container on that network can also connect directly to
player streams**, bypassing Traefik. Use it only with trusted containers and
operators; Docker and host administrators can also reach the backends.
Traefik-to-backend traffic is HTTP. For Cloudflare-to-origin protection, use
Full (strict) with a valid Traefik certificate.

For the optional authenticated gateway, see the
[slot ownership contract](ROADMAP.md#optional-authenticated-slot-ownership-contract)
and [design issue #99](https://github.com/flashdim/tgstation-gateway/issues/99).
The selected login design uses operator-issued client keys, with no SSO or
external identity provider required. The auth overlay routes player paths
through the Go role gateway and isolates player containers from the Traefik
network; the default deployment remains unauthenticated. The Selkies 2.2.1
base-image probe confirmed role credentials and live WebSocket revocation in
isolation; do not treat that probe or the fixture integration tests as proof of
complete gameplay compatibility. `#shared` does not enforce viewer permissions.

**The manager has unrestricted Docker daemon access**, equivalent to host root.
It is a privileged component, not a player-accessible API. Only the manager
mounts the Docker socket; the landing page and player containers do
not. Do not mount that socket in other services or use this deployment on an
untrusted Docker host.

From a repository checkout, with Docker Engine 28 or newer, Docker Compose 2.23.1 or newer and an existing
`public` network shared by Traefik and the BYOND server:

```sh
export GATEWAY_PLAY_HOST=www.lazorgator.party
export GATEWAY_TRAEFIK_NETWORK=public GATEWAY_TRAEFIK_ENTRYPOINT=https
export GATEWAY_DEPLOYMENT_ID=tgportals
export GATEWAY_SLOT_COUNT=1
export BYOND_SERVER=tgstation:1337
export GATEWAY_QUERY_HOST=tgstation GATEWAY_QUERY_PORT=1337
# Use the development tags if a latest release is not available.
export GATEWAY_IMAGE=ghcr.io/flashdim/tgstation-gateway:dev
export GATEWAY_LANDING_IMAGE=ghcr.io/flashdim/tgstation-gateway-landing:dev
export GATEWAY_MANAGER_IMAGE=ghcr.io/flashdim/tgstation-gateway-manager:dev
docker compose -f examples/compose.traefik.yaml up -d
docker compose -f examples/compose.traefik.yaml ps --all
docker compose -f examples/compose.traefik.yaml logs manager
docker ps -a --filter label=io.tgstation-gateway.deployment=tgportals
```

`GATEWAY_QUERY_HOST` and `GATEWAY_QUERY_PORT` are optional and control the
landing page's status panel. Set the image variables to the desired release or
PR development tags. Keep `GATEWAY_DEPLOYMENT_ID` unique and stable: it names
the Compose project, Traefik route and persistent account volumes. It must
contain 1–48 lowercase letters, digits, underscores or hyphens and start with
a letter or digit. Do not override the Compose project name with `-p` or
`COMPOSE_PROJECT_NAME`, run multiple managers for the same deployment, or
reuse a project belonging to another deployment. The manager defaults to
`ghcr.io/flashdim/tgstation-gateway-manager:latest`; select `:dev` or
`:dev-pr83` for a development build. To update an existing tag, pull the
manager image and recreate the manager container. Set these variables in the
shell or a Compose `.env` file, not just in the landing container's environment.

Remove the old `tgstation-landing` Traefik labels or stop that deployment
before enabling the new routes: two routes for the same host can conflict.
Traefik's Docker provider must discover the landing and player containers on
the shared network. Its certificate, HTTPS redirects and access-control
middleware remain operator responsibilities. If updating a previous PR
version that ran a Caddy router, stop and remove that old router container;
otherwise its orphaned route can intercept landing traffic. For a dedicated
Compose project, `docker compose -f examples/compose.traefik.yaml up -d
--remove-orphans` removes the old Compose router, but can also remove other
orphan services in that project. Inspect them before using it.

Set `GATEWAY_SLOT_COUNT` to 1–99 and rerun `docker compose ... up -d` after
changing it. The manager removes extra owned containers but retains their BYOND
and data volumes until those slots are configured again. It
refuses containers or volumes with conflicting ownership labels. Changing the
BYOND server, player image, network, hostname or Traefik entrypoint recreates
the affected player containers.
By default (`GATEWAY_IMAGE_POLICY=pull`), the manager pulls the configured
player image on every startup; restart it to update an existing image tag. The
registry must be reachable and accessible to the manager, which does not
automatically use the host's Docker login credentials. To use a locally built
or privately pre-pulled image instead, build or pull it on the Docker host,
set `GATEWAY_IMAGE` to its exact local tag or digest and set
`GATEWAY_IMAGE_POLICY=local` before running Compose. In local mode the manager
never pulls and fails before changing players if the image is missing. To
update it, build or pull the new image on the host and restart the manager.
Ensure the host image supports `linux/amd64`, as required by managed players.
**A new manager startup recreates all configured owned player containers,
retaining their BYOND documents and data volumes.** This interrupts active sessions but
preserves saved logins, settings and player data. Before making changes, the
manager validates ownership of all configured containers and volumes. If
startup is interrupted, retries resume that startup without resetting players
already recreated for it. The startup journal is stored in the Compose
`manager_lock` volume; deleting that volume during an interrupted startup loses
the progress record. Volumes left behind by missing containers are reused
after checking their ownership labels. Unowned containers and volumes are
rejected, not deleted. Subsequent reconciliation passes only start stopped
players or recreate missing or changed ones, also retaining their volumes.
Managed players use WebSocket mode, the project's seccomp profile, an 8 GiB
memory limit and a 6 GiB shared-memory limit per player. These are not measured
recommendations. The manager forwards its `SELKIES_` environment variables to
every player. Set these in the shell or Compose `.env` file and rerun
`docker compose -f examples/compose.traefik.yaml up -d` to apply changes;
players are recreated with their data retained. For additional Selkies settings,
add them to the manager service's environment in a Compose override. The
manager always assigns `SELKIES_SUBFOLDER` per slot, ignoring any supplied
value, so Traefik routing and health checks remain aligned. Changing streaming
settings or enabling devices and file transfer may require additional proxy
configuration and security review. Container startup does not establish
playable sessions.

Log in once through each player's desktop using its intended BYOND account
(`LGplayer01`, `LGplayer02`, etc.). If the pager starts as Guest, use **Logout**
or **Ctrl+L**, then **Login**. Enter credentials yourself and check **Save password**
and **Automatically login when program starts**. The saved login remains in that
player's BYOND documents volume across container recreation and manager restarts. To rotate
credentials, sign out and save the replacement through that player's pager.
Until a matching `key.txt` exists, only the pager runs. After saving the login,
click **Reset Session** (or disconnect and reconnect) to start Dream Seeker.

The key-file check is not proof of an authenticated session: saved keys for
multiple accounts can coexist, and the pager may still be signed in as Guest
or another account. The launcher does not fill dialogs, send account shortcuts,
or verify which account is active. Check the pager and the game account yourself.

Password-file provisioning and the native login helper have been removed.
When upgrading, remove `examples/compose.traefik.passwords.yaml` from your Compose
commands and unset `GATEWAY_SECRET_DIRECTORY` and `BYOND_PASSWORD_FILE`.
The manager now sets `BYOND_ACCOUNT` to each slot's account name. Use the player
and manager images from the same revision.
**Stop the old manager before upgrading:** restarting the old manager still
erases player volumes. Do not use `down -v` or delete player volumes when updating.
Previously erased login data cannot be recovered by this change.

For each managed slot, the manager copies
`drive_c/users/steamuser/Documents/BYOND` from its ownership-validated legacy
`-wine` volume into a separate `-byond` volume once, after stopping the old
player. It retains the old volume as a sensitive backup. Interrupted copies are
retried before the player starts; a symlinked legacy Documents or BYOND directory
is rejected and requires operator inspection. Back up the old volumes before
upgrading and verify each saved login and settings afterward. Data elsewhere in
the old Wine prefix is not migrated. Remove a legacy volume only after verification
and according to your data-retention policy; it may contain credentials.

The managed player mounts only the BYOND documents volume into the image's Wine
prefix, so recreating a player uses the BYOND installation and Wine prefix from
the new image. A container restart without recreation does not replace its image.

The launcher sets BYOND's `userpath` to `C:\users\steamuser\Documents\BYOND\`.
Treat BYOND documents, legacy Wine volumes and their backups as sensitive: they contain saved credentials.
Use dedicated accounts, restrict access to each desktop, and never commit credentials
or put them in environment variables, command lines, Compose files, images or logs.

For managed players, Docker health checks the Selkies endpoint, not Dream
Seeker. This lets Traefik route to the desktop even if the BYOND pager needs
interactive login or the game client has stopped. A healthy slot does not
prove that BYOND has launched or connected. If Selkies becomes unhealthy,
Traefik may route the slot URL to the landing page's 404 instead.

For an Intel/AMD GPU available through `/dev/dri` on the Docker daemon host,
enable optional player GPU access with the GPU Compose override:

```sh
docker compose -f examples/compose.traefik.yaml \
  -f examples/compose.traefik.gpu.yaml up -d
```

The override enables `GATEWAY_MANAGER_GPU` and bind-mounts `/dev/dri` read-only
into the manager for group-ID detection; it does not grant the manager GPU
device permissions. With exactly one render node, `DRI_RENDER_GID` is detected
automatically. If no render node or multiple render nodes are present,
the manager exits with an explicit error unless you set `DRI_RENDER_GID`
in the shell or Compose `.env` file. Obtain that override with
`stat -c '%g' /dev/dri/renderD128`, using your intended GPU's render node.
The manager passes `/dev/dri:/dev/dri` and that supplementary group to
every player, not to the landing container. GPU access is disabled
by default. Changing the GPU setting or group ID requires a manager restart,
which recreates configured players while retaining their volumes as described above.
Enabling it requires `/dev/dri` on the daemon host;
Compose refuses a missing bind-mount source rather than creating it.
Use both Compose files for subsequent GPU deployment commands.
This exposes all host DRI devices to
players and increases their access to the host graphics driver. It does not
provide NVIDIA Container Toolkit support or guarantee DXVK compatibility;
check player logs and health after enabling it.

The manager-created player containers and their named volumes are **not**
Compose services or Compose-managed volumes. `docker compose down` stops the
manager and landing page but does **not** stop or remove the players; `down -v`
does not delete their data. Inspect and deliberately stop/remove them and their
volumes separately when no longer needed.

The generated Traefik middleware strips cookies, authorization and known
Cloudflare Access credential headers before forwarding, but does not validate
them. Before sharing access, verify your external authorization, direct-origin
restrictions, all slot routes, WebSocket reconnects and gameplay. Integration
tests use mock backends; real Cloudflare, media and gameplay remain unverified.

#### Optional authenticated controller/viewer gateway

The optional `examples/compose.traefik.auth.yaml` overlay adds a Go
authentication and streaming gateway. It is the only public route to managed
player containers in this mode: Traefik sends player HTTP and WebSocket paths
through the gateway, while players use a private deployment-specific network
without direct Traefik routes. The gateway authenticates the host-only login
cookie itself; ForwardAuth also protects the landing page. The deployment
without this overlay does not provide authenticated ownership.

Configure a dedicated Docker network and a stable exact `GATEWAY_AUTH_PROXY_IP`
for Traefik. Require HTTPS on all auth, stream and landing routers, and set a
private random `GATEWAY_SELKIES_MASTER_SECRET` of at least 32 bytes.
Backend HTTP traffic and the Docker API are privileged: do not attach
untrusted containers, publish backend ports, or let players reach Docker or
container addresses. Host and Docker administrators can bypass this boundary.
The player-side viewer watcher and its pre-launch recheck authenticate their
loopback Selkies session polls using the slot's private master token. Failed
observations do not start or stop Dream Seeker.
Traefik must not trust forwarded headers from untrusted clients (do not enable
`forwardedHeaders.insecure`); restrict any trusted upstream proxy explicitly.
Do not log cookies, authorization headers, login bodies or identity headers.
If the BYOND server shares the backend network, it must also be trusted.

The overlay builds the manager locally from this checkout and uses the
published auth image by default. Set `GATEWAY_AUTH_IMAGE` to a GHCR tag for a
development/versioned image or to `tgstation-gateway-auth:local` for the local
image. Stop the previous manager and remove or stop its owned player
containers before enabling the overlay, so no old unauthenticated routes
remain. Then run:

```sh
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml build manager
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml pull auth
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml up -d
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml run --rm --no-deps auth issue
```

Set `GATEWAY_SELKIES_MASTER_SECRET` in the operator's secret environment
before starting the stack. Send each issued login key to its client privately;
it is displayed once and cannot be recovered. The client signs in at
`/_gateway/login`. Each browser receives a separate 24-hour session; the same
key maps to the same client ID. Keep the persistent `auth_data` volume private
and back it up securely. Do not put keys in URLs, shell history, images, logs
or browser application storage. An operator can replace a lost key or revoke
a client:

```sh
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml run --rm --no-deps auth rotate CLIENT_ID
docker compose -f examples/compose.traefik.yaml -f examples/compose.traefik.auth.yaml run --rm --no-deps auth revoke CLIENT_ID
```

**Upgrading from the Python auth service:** its `/data/auth.db` SQLite store is
not migrated to the Go gateway's `/data/gateway.json`. The gateway refuses to
use auth state while an `auth.db` entry exists beside the configured state
file, even if `gateway.json` already exists. This also applies to a custom
`--db`/`GATEWAY_AUTH_DB` directory. Do not work around the check by pointing
the gateway at an empty directory: that silently loses the old identities.

To explicitly reset and reissue:

1. Block public access, stop the old auth service, gateway and manager, and
   stop their managed player containers. Identify the exact `auth_data` Docker
   volume used by the deployment (inspect the auth container's mounts before
   removing it); do not remove player Wine volumes. Securely back up that
   entire volume offline, including SQLite journal/WAL files, if rollback or
   audit is required. Treat the backup as sensitive.
2. Remove **only** the identified auth volume with `docker volume rm VOLUME_NAME`
   and restart the Compose stack, which creates a fresh auth volume. For a
   custom state directory, instead securely archive or remove all its auth
   state, including `auth.db`, its journal/WAL/SHM files and `gateway.json`,
   while all services are stopped. This is a destructive reset, not migration.
3. Use the `issue` command above once per client and deliver each new key
   privately. Update any operator records of client IDs, verify login and
   access before reopening the service, and ask clients to sign in again.

All previous keys, client IDs and browser sessions become invalid, including
any issued into `gateway.json` before the reset; old IDs cannot be rotated or
revoked in the new store. Do not restart the old service against the backup
while the replacement is accessible, since doing so could revive old keys.

Rotation and revocation invalidate all sessions for that client. Sign out at
`/_gateway/logout` to invalidate only the current browser session. In each
case, the gateway removes the affected grant, updates Selkies' token table and
closes established streams. If it cannot confirm teardown within five seconds,
the slot remains quarantined. With the gateway unavailable, protected routes
fail closed. Login attempts are globally rate-limited, so temporary denial of
sign-in is possible; apply additional operator-managed protections if needed.

`GET /_gateway/ownership` reports each configured slot as `free`, `yours`,
`occupied` or `unknown`. An origin-checked JSON `POST
/slots/{account}/join` with `{"intent":"play"}` claims a free slot or reconnects
its owner; `{"intent":"watch"}` returns a viewer role only for an occupied
slot and never claims a free slot. `POST /slots/{account}/release` with `{}` is
owner-only. The response exposes only the role and same-origin stream path.
Grants bind the session, client, slot, role and lease generation.

The gateway provisions opaque per-session Selkies secure-mode tokens and
delivers them only on private upstream HTTP requests and WebSocket
subprotocols. It ignores browser-supplied identity, role, authorization and
Selkies token fields; denies unknown/admin API routes and viewer access to
file, recording and other privileged operations; checks the upstream
`AUTH_SUCCESS` role before exposing an upgraded stream; and counts only
confirmed controller WebSockets. Selkies 2.2.1 enforces viewer input denial.
Controller release or loss of the last controller grant quarantines the slot,
closes tracked viewer and controller sockets, and replaces the slot token table.
The slot is not reopened until Selkies rejects the revoked tokens and its
master-authenticated `/api/sessions` endpoint reports no active streams. If
another controller grant survives a browser session's logout or expiry, the
gateway revokes that session's token and streams while retaining the lease and
other controller sessions. If revocation cannot be confirmed, the slot is
quarantined. Viewer logout/revocation removes only that grant and closes its
stream; viewers are never promoted. Gateway startup clears the token table and
confirms no active streams before reopening claims.

Selkies applies token-table changes asynchronously. The gateway therefore
closes its own established connections, probes revoked credentials against
Selkies, and waits for backend session removal before releasing a slot; a
successful token-table API response alone is not a fencing acknowledgment.
Run one gateway instance per deployment. Player containers share the same
desktop, BYOND account and persistent data across viewers and successive
controllers, so this is intended only for a trusted group, not private
per-user desktops or data.

Go and Docker/Traefik fixture tests exercise role assignment, forged
credentials and URLs, privileged API denial, cross-slot isolation, WebSocket
role verdicts, revoked sessions and established-socket closure. The optional
`tests/test_selkie_gateway.py` integration test runs against the supported
Selkies image when `GATEWAY_TEST_SELKIES_IMAGE` is set. It verified controller
keyboard input reaches X11, viewer input is denied, privileged viewer APIs are
rejected, and release fences an established stream. For example:

```sh
GATEWAY_TEST_SELKIES_IMAGE='ghcr.io/selkies-project/selkies-egl-desktop:26.04@sha256:cee92447ae1445c0af4c26a73e32caa7d7cf31aed51b5c5e6549d94cc8fa8c9e' \
  python3 -m unittest discover -s tests -p 'test_selkie_gateway.py' -v
```

This verifies the Selkies role boundary, not browser media, the full BYOND
player image, gameplay, or host security. Verify those separately before
deployment; access controls beyond this single-host boundary and protection
from host/Docker administrators remain operator responsibilities.

#### Recovery and operator cleanup

Use the same Docker context, deployment ID, account prefix and other settings
as the original deployment. Save the generated configuration securely outside
`/tmp` if it is needed after a reboot; it contains host paths and settings. The
generation command above writes to a temporary file and replaces the previous
file only on success. Never run `up` after a failed generation. Inspect
`docker compose -f /tmp/gateway-compose.json config` and `docker compose -f
/tmp/gateway-compose.json ps -a` before applying changes. Re-run the generation
and `up -d --remove-orphans` command above to recreate missing services, start
manually stopped ones, or apply a reviewed configuration. Inspect `ps -a` and
service logs afterward. A failed `up` can leave a partially changed deployment:
diagnose the error, restore the intended settings and rerun `up`; Compose does
not roll back automatically.

`--remove-orphans` removes containers for services no longer in that Compose
project, not just gateway-labelled containers. Ensure the project is dedicated
to this deployment before using it. Changing the deployment ID creates a
different project rather than recovering the old one; changing the account
prefix creates different account volumes. Reducing the count removes the extra
services but retains their Wine and data volumes. Increasing it again with the
same deployment ID and prefix reuses those volumes, including any previous
login. Before assigning an account to someone else, stop its service and
explicitly handle both volumes and any backups according to your data policy.

To find volumes, use the project name in the generated file and run
`docker volume ls --filter label=com.docker.compose.project=<project>`. Inspect
the current account mounts with `docker inspect` on the corresponding container
and `docker volume inspect <volume-name>`; retain an inventory of account-to-volume
names before reducing the count or changing the prefix. Orphans are not listed
in the new service configuration. For a still-configured account, remove its
stopped container with `docker compose -f /tmp/gateway-compose.json rm -s
player01` (substitute the intended service) before removing its volumes.
After verifying the exact volume names, backups and that no container uses
them, remove only the intended volumes with `docker
volume rm <wine-volume-name> <data-volume-name>`. Do not use global volume prune.
`down -v` is a destructive project-wide operation, not a way to select an
individual account. Protect Docker access from players and other untrusted users.

For a **disposable test host**, record the deployment ID, container IDs, both
volume names and separate non-sensitive markers in each account's Wine and data
volumes, plus an unrelated deployment and its marker. Test a service process
exit, an explicit stop, an unhealthy service, external container removal and
repeated `up`. Then restart the Docker daemon and separately reboot the host.
After each, inspect `ps -a`, health and logs; check that non-stopped services
return, stopped services remain stopped until `up`, each marker stays with its
account, and the unrelated deployment is unchanged. Check count reduction,
restoration and deliberate removal of selected orphan volumes as well. Do not
restart the daemon or host on a shared production system just to run this test.
Daemon/host restart and real browser disconnect/reconnect have not been verified
by the fixture tests. For the latter, disconnect and reconnect an authenticated
browser on a test deployment and check the same container and BYOND process
remain; record the result separately from startup or gameplay checks.

The landing page lists configured account links and observed viewer occupancy,
not container health or authenticated ownership. Protect the landing and every
Traefik player route with the operator's access boundary, including WebSockets
and viewer access. An account name or path alone is not proof of ownership.
Do not expose Docker or unauthenticated streams to players.

#### External boundary verification

Before granting player access using an external proxy, the operator must select
and configure a TLS and authorization boundary. Bind player and landing ports only
to loopback, restrict host and Docker access, and ensure the boundary is the
only player-accessible route. Loopback does not protect against other users or
processes on the Docker host. The boundary must authenticate every request,
map a trusted identity to its assigned account, and authorize that account
before forwarding HTTP, WebSocket upgrades and viewer access. Reject unknown
accounts and paths. Do not accept client-supplied identity headers, account
names or session IDs as proof; remove or overwrite such headers at the
trusted boundary. Configure TLS and certificate renewal there.

On a disposable deployment with two distinct test identities and two player
slots, verify the operator's actual boundary before use:

1. Confirm each identity reaches only its assigned slot over HTTPS and that
   the intended WebSocket upgrade and stream use the same authorization.
   Verify the proxy's path rewriting and the browser's actual requests, not
   just the landing links.
2. Try unauthenticated, expired and cross-account requests, unknown paths,
   forged identity headers and WebSocket upgrades. They must be rejected
   before reaching either player endpoint; use non-sensitive backend request
   counts or equivalent evidence to verify this. Repeat for viewer access.
3. From an untrusted network, try direct player and landing ports, including
   applicable IPv4 and IPv6 addresses. Confirm they cannot bypass the boundary.
   Check host firewall and proxy configuration as well as Compose bindings.

Record the proxy, identity provider, transport, versions, configuration and
results without recording credentials or player data. These remain operator
acceptance checks for the actual deployment. A passing HTTP check
alone does not verify streaming or a WebSocket authorization decision.

Stock Selkies uses a three-second reconnect grace for a disconnected display,
not a timeout for a connected but inactive user. Viewers can keep a shared
capture running; teardown may be delayed by other connections. Neither the
container nor BYOND is deleted on disconnect. The desktop **Reset Session**
shortcut remains a deliberate manual restart. Real disconnect/reconnect
behavior and gameplay still require manual verification.

On a test deployment, record the image and BYOND versions, browser, display
mode, transport and timestamps for each observation separately:

| Manual check                                                                                  | Result in this project             |
| --------------------------------------------------------------------------------------------- | ---------------------------------- |
| Authenticated BYOND login and joining the configured server                                   | Not verified                       |
| Browser stream, input, audio and game-scene/WebView rendering                                 | Not verified as a complete session |
| Disconnect and reconnect before and after the grace period; same container and BYOND process  | Not verified                       |
| A second authorized viewer stays connected while the controller disconnects, then disconnects | Not verified                       |
| Two simultaneous accounts, server-reported IP/computer IDs and ban enforcement                | Not verified                       |

For disconnect tests, record observed timings and capture behavior, not just
container health. Repeat with and without a viewer; do not assume that the
documented grace period guarantees a particular teardown time. Separately
record actual gameplay results and failures; fixture, startup and health checks
do not establish login, streaming, viewing or playability.

The acceptance criteria in [#56](https://github.com/flashdim/tgstation-gateway/issues/56)
remain open. Closed issues #61–#68 and merged PRs #73 and #76 are historical
implementation records, not evidence that the manual checks passed. The
outstanding audit is tracked in [#78](https://github.com/flashdim/tgstation-gateway/issues/78);
do not close it without follow-up issues for unresolved checks and a report
on #56. In particular, actual boundary and direct-bypass verification, live
Selkies reconnect/viewer timing, daemon and host restart, real credential
rotation and cleanup, and resource exhaustion remain unverified. Complete
real login and gameplay verification first, as required by the roadmap, and
record the environment and results separately from the fixtures.

For credential rotation on a disposable deployment, record non-sensitive
markers in both accounts' volumes, sign out in the intended account's pager,
enter and save its replacement credentials, and recreate that service.
Verify only the intended account receives the replacement, its data persists,
and the other account is unchanged; do not log credentials. For resource exhaustion, use a
disposable host with bounded test workloads and monitoring; record the
triggered limit, service and host behavior, retained data and recovery after
restoring capacity. Do not intentionally exhaust a shared or production host.
Neither procedure has been verified against the player image.

The fixed account volumes retain login and desktop data across container
recreation. Never reassign an account's data to a different person without an
explicit operator-controlled cleanup.

The image prefix is initialized at build time and then copied into each new
Wine volume. Consequently, any machine identifiers, registry values, or
login state present in that template would also be cloned. The build installs
BYOND without operator credentials; this has not established that Wine or
BYOND generates unique machine/computer IDs per clone or that every possible
login artifact is absent. Do not build or cache a prefix used for a real
login. Compare two fresh clients and inspect the server's reported IDs and ban
behavior before deployment; shared IPs or cloned identities may collide.
Never alter identifiers to evade bans. Results and any compatibility issues
remain unverified.

See `landing/assets/ATTRIBUTION.md` for artwork sources and licenses.
The landing image publishes `dev` for main-branch CI builds and `dev-pr<number>`
for same-repository pull requests. Releases publish a version tag matching the
release and `latest` for non-prereleases. CI development tags are pushed before
image validation and may refer to a build that later fails validation.

## Start a game when a viewer connects

Session behavior:

- **Container start:** only the BYOND pager (`byond.exe`) starts, in the system tray.
- **Reset Session** (taskbar): kills all BYOND, Dream Seeker and WebView2
  processes, sets `auto-login on` in BYOND's `cfg/pager.txt` and `graphics-hwmode on`
  and `guest-login off` in `cfg/seeker.txt` (retaining other settings), and
  restarts the pager. The watcher then starts `dreamseeker.exe` targeting
  `BYOND_SERVER` only if a viewer is connected and
  `$WINEPREFIX/drive_c/users/steamuser/Documents/BYOND/key.txt` has a nonempty,
  complete `BEGIN KEY <account>` / `END KEY` block matching `BYOND_ACCOUNT`
  case-insensitively. Without that key only the pager starts; log in and save the
  password.
- **Selkies client disconnects:** only Dream Seeker is stopped; the pager stays.
- **Selkies client connects or reconnects:** only Dream Seeker is started, under
  the same key check, if it is not already running. Launch attempts hold the
  session cleanup lock until a Dream Seeker process is observed; a failed or
  timed-out start is retried while a viewer remains connected. The watcher
  reconciles each successful viewer observation, including after watcher or
  pager restarts. Viewer presence is checked again after the cleanup lock is
  acquired; if Selkies cannot be queried, a new game is not started. Starts
  wait for pager configuration, a running pager and a WebView2 renderer started
  for the pager (up to about a minute before the pager service restarts).
  Dream Seeker shares the pager's WebView2 profile; in testing, starting it
  while the pager's WebView2 was still initializing left browser panes such as
  chat, stat panels and popups blank. This is a startup heuristic: process
  observation does not confirm pager login, initialization, or connection to
  the server.

The manager sets both `BYOND_SERVER` and the slot's `BYOND_ACCOUNT`. An invalid
server prevents Dream Seeker from starting but leaves the pager running. Any
Selkies client, including a viewer, counts as connected; Dream Seeker stops
only when no client remains. The check confirms only that a key block is
present, not that BYOND authenticated or selected that account. The player
healthcheck requires the pager and Selkies, not Dream Seeker, so waiting for a
viewer or saved login does not make the desktop unhealthy.

### Diagnosing disconnects and chat storage

Each managed player is configured with up to 6 GiB in `/dev/shm` and an 8 GiB
total memory limit. Shared memory is charged against the total limit; these
ceilings are not reservations or measured requirements, and increasing them
has not been shown to fix disconnects. Ensure the host has enough memory for
all active players and adjust limits to suit measured use.

During a reproduction, identify the affected player container and compare
`docker exec <player> df -h /dev/shm`, `docker stats <player>`, and
`docker inspect -f '{{.State.OOMKilled}} {{.State.ExitCode}}' <player>`
with the time of the failure. A full `/dev/shm` or an OOM kill is useful
evidence; neither is implied by a handshake error. Inspect container and game
server logs, server availability, DNS and network reachability separately.
Logs and diagnostics can contain player information; handle them as sensitive.

The reported `byond-client-storage/iframe.html` error concerns a remote chat
storage resource loaded by the game UI; this gateway does not supply or select
that URL. Check DNS, HTTPS reachability and certificate trust from the player
environment, then verify the resource in the actual BYOND WebView: a successful
`curl` alone does not establish that the iframe or its storage works. Compare
the timing of chat errors with server-side disconnect logs; the reports do not
establish that one causes the other. Hosting a replacement requires an
operator-controlled game UI that can be configured to use it, compatible
origin/storage behavior, and appropriate upstream licensing and security
review. This project does not rewrite the URL or intercept TLS.

Retest login, joining, chat, disconnect and reconnect against the actual game
server while recording resource usage and failures. The new limits, startup
smoke tests and process health checks do not prove interactive play or resolve
the reported issue; the root cause and chat storage compatibility remain
unverified.

## Customize the session

The panel pins only **Reset Session**. Use it to stop BYOND and Wine so the
supervised client can restart. Before starting BYOND, the service waits for
the current Plasma session's panel configuration, the registered tray host,
and an X11 tray selection owner. If they do not become ready, the service
logs a timeout and retries under supervision. Each service launch first stops
the Wine server for its prefix, then terminates and checks for remaining
BYOND and WebView2 processes owned by the container user. This also covers processes reparented
after a client exits. Cleanup is serialized, and the launcher refuses to
start BYOND if it cannot confirm shutdown. Because the process cleanup is
user-wide rather than prefix-specific, do not run unrelated BYOND or WebView2
sessions as the same user in the player container.

WebView2 runs multiple browser and renderer processes for BYOND's embedded
web interfaces; their presence during a session is expected and disabling
them may break those interfaces. To verify cleanup with a real game, record
the WebView2 PIDs and memory use, reset repeatedly via the shortcut and
browser reconnect, and confirm old PIDs disappear while new interfaces work.
This has not yet been verified in a real gameplay session.

The system tray scales icons with panel height
and always shows audio volume. Clipboard, Camera Indicator, Disks & Devices,
Keyboard Layout, Lock Keys Status, Disk Quota, Input Method, Media Player,
Notifications, Trashcan, and Weather Report are disabled. The digital clock is
also present in the panel. Tray preferences are applied to the Plasma 6 system
tray containment at login.

Fresh Plasma sessions use Breeze Dark colors, a dark Plasma theme, Breeze
window decorations, dark icons and Breeze cursors. The bottom panel is
centered, fits its contents, dodges application windows, is opaque and
non-floating, and is 64 pixels high. Its task manager displays window labels
with icons and pins Reset Session. These are first-run defaults; the shortcut
and tray settings are reapplied at login.
Other changes made in Plasma remain in the session's user configuration,
which is discarded with the container.

The defaults are installed in `/etc/xdg/kdeglobals`, `/etc/xdg/plasmarc`
and `/etc/xdg/kcminputrc`. The first-run panel and wallpaper layout is
`/usr/share/plasma/look-and-feel/org.kde.breezedark.desktop/contents/layouts/org.kde.plasma.desktop-layout.js`.
Operators can mount
replacement configuration files read-only before starting a fresh container,
or change the appearance and panel in Plasma. If selecting a different global
look-and-feel, its own first-run layout may replace the gateway panel layout.

The first-run desktop uses a Plasma slideshow of the images in
`landing/assets/wallpapers/`, including **Glory to Nanotrasen** by **partheosis** and
the **Space Station 13** logo by **Wirewraith**. See `landing/assets/ATTRIBUTION.md` for
sources and licenses (also installed at
`/usr/share/tgstation-gateway/wallpaper-attribution.md` in the image).
Images are centered at their original size against a black background. This
first-run default applies to fresh containers; existing Plasma settings are not
overwritten. Plasma's default slide interval is 15 minutes. To add
images to the built-in collection, place them in `landing/assets/wallpapers/`, record
their attribution and license, and rebuild the image.

To replace the collection, create a customized player image with the desired
wallpapers and attribution, then select that image through `GATEWAY_IMAGE`.

### Desktop verification

The layout and panel properties were queried in fresh **desktop-only** test
containers based on the pinned Selkies image, in both X11 and Wayland.
Screenshots, the wallpaper slideshow, and the BYOND window's geometry and
usability while the panel dodges windows have **not** been manually
verified in the complete player image. To verify, start a fresh container in
each display mode, capture the desktop and panel before and while an
application window overlaps the panel, verify that the slideshow changes
images, then connect to a test server and
capture the game window with the panel dodging it. Record the image digest,
display mode, screenshots and any failures separately from startup or health
checks. Run these checks by deploying one managed slot (`GATEWAY_SLOT_COUNT=1`),
not by starting a standalone player container.

Selkies follows the browser's display size by default. Common stream and
display settings can be overridden with `SELKIES_MODE` (default `websockets`;
set `webrtc` to use WebRTC instead),
`SELKIES_FRAMERATE` (default `60`),
`SELKIES_VIDEO_BITRATE`, `SELKIES_AUDIO_BITRATE`, `SELKIES_ENABLE_RESIZE`, and
`SELKIES_SCALING_DPI`.

The WebSocket default has not yet been verified through a reverse proxy in an
interactive session. WebRTC may require additional network
configuration; an HTTP reverse proxy alone does not necessarily carry its media.

To use a fixed size, set these variables in the shell or Compose `.env` file
and restart the manager:

```sh
SELKIES_MANUAL_WIDTH=1280 SELKIES_MANUAL_HEIGHT=720 \
  docker compose -f examples/compose.traefik.yaml up -d
```

The Selkies interface title and sidebar controls can be overridden with
`SELKIES_UI_*` environment variables in the shell or Compose `.env` file.
File transfers and printing default to disabled (`SELKIES_FILE_TRANSFERS=none` and
`SELKIES_PRINTING_ENABLED=false`).

## Build locally

Build the player image from this repository, then tell the manager to use the
local image:

```sh
docker buildx build --load --platform linux/amd64 -t tgstation-gateway-player .
GATEWAY_IMAGE=tgstation-gateway-player GATEWAY_IMAGE_POLICY=local \
  docker compose -f examples/compose.traefik.yaml up -d
```

The package layer upgrades available OS packages, removes selected applications
and unneeded dependencies, and installs the pinned Wine packages. The upgrade
fails if it would need to remove packages; the Wine pins must remain available
in the Ubuntu repositories. Package versions depend on repository state at
build time. Use `--no-cache` when rebuilding to refresh the package layer;
Docker may otherwise reuse an older layer.
The Selkies-patched KWin packages are held at the base image's versions to
preserve its Wayland compositor; dependent packages may also be kept back.
Update the pinned base image to refresh them.
The unused Steam apt sources are removed with the Steam launcher.

The image uses checksum-pinned standalone Proton Wine 10.0-4 as its active
runtime. Ubuntu Wine 10 packages supply runtime dependencies; Wine's executable
comes from the Proton archive. Graphics setup runs BYOND's bundled DirectX
installer and verifies its `d3dx9_43.dll` against the bundled CAB. Graphics
setup also installs checksum-verified DXVK 3.1.1.

At runtime, all Wine debug channels (including errors) are disabled with
`WINEDEBUG=-all`. Selkies logs and launcher error messages remain visible.
Build-time Wine errors are still logged.

## Important limitations

- This is an early experiment. Fixed account containers and their persistent data are not yet verified with real gameplay or authenticated routing.
- BYOND rendering and gameplay are not fully verified. A successful start does not guarantee that every game or interface will work correctly.
- The default managed routes do not authenticate or authorize users. Do not expose them directly to the internet; configure and verify an external access boundary before sharing access.

See the [roadmap](ROADMAP.md) for planned work and known gaps.
