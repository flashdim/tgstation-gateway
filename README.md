# tgstation-gateway

An experimental, single-host gateway for streaming the standard Windows BYOND
client in a browser. The game server is configured by the operator and runs
outside this project. The managed deployment starts one isolated player
container per configured slot; use it for one slot as well as multiple slots.
Interactive gameplay compatibility has not been fully verified.

## Architecture

```mermaid
flowchart LR
    Browser --> Landing["Landing page"]
    Landing -. "slot link" .-> Proxy["Operator's Traefik"]
    Proxy --> Player["Managed player container"]
    Player --> Desktop["Selkies + KDE Plasma"]
    Desktop --> Wine["Proton Wine + BYOND"]
    Wine --> Game["Operator's BYOND server"]
    Manager["Slot manager"] -->|"Docker API"| Player
    Auth["Optional authorization gateway"] -.-> Proxy
```

| Module                          | Responsibility                                                                         |
| ------------------------------- | -------------------------------------------------------------------------------------- |
| [`landing/`](landing/README.md) | Renders slot links and optional occupancy and game-server status.                      |
| [`manager/`](manager/README.md) | Creates and reconciles one player container per slot and configures its Traefik route. |
| [`player/`](player/README.md)   | Builds and configures the Selkies desktop, Wine runtime, and BYOND client.             |
| [`auth/`](auth/README.md)       | Optional login, session, slot-ownership, and controller/viewer gateway.                |

Traefik, its TLS setup, external access controls, and the BYOND game server are
operator-provided. The manager has privileged Docker daemon access. The default
Compose configuration does not authenticate users; protect the landing page
and every player route before allowing access. The guest ownership configuration
is intended for a trusted group and does not provide private desktops or data
per player.

## Set up a deployment

Requirements:

- Docker Engine and Docker Compose.
- Traefik with its Docker provider, a configured HTTPS entrypoint, and an
  existing Docker network shared with this deployment. The default network name
  is `public`.
- A DNS hostname for the gateway and an operator-configured BYOND server
  reachable from each player container.

From a checkout, configure the required values and start the unauthenticated
stack:

```sh
export GATEWAY_PLAY_HOST=play.example.org
export BYOND_SERVER=game.example.org:1337
docker compose -f compose.yaml up -d
```

The manager starts the configured player containers and registers their routes
with Traefik. For a guest ownership deployment, configure Traefik's address on
the shared network and a private random secret of at least 32 bytes, then use
both root Compose files:

```sh
export GATEWAY_PLAY_HOST=play.example.org
export BYOND_SERVER=game.example.org:1337
export GATEWAY_AUTH_PROXY_IP=172.20.0.2
export GATEWAY_SELKIES_MASTER_SECRET="$(openssl rand -hex 32)"
docker compose -f compose.yaml -f compose.auth.yaml build manager
docker compose -f compose.yaml -f compose.auth.yaml up -d
```

The landing page automatically issues a per-tab guest bearer token without
login. This tracks ownership, not trusted users or admission; protect the public
initialization endpoint and player routes with any required external access
controls. See [`auth/README.md`](auth/README.md) for token expiry, browser
requirements, and legacy key-login compatibility.
It also documents shutdown/recovery, secret rotation, retained player data and
the operator-reported real-world fixed-slot verification.
Do not expose backend networks or Docker access to players. Configure the
operator's external network boundary and TLS before sharing either deployment.

## Compose environment

Set values in the shell or a Compose `.env` file in the repository root.
Required values are marked **required**. These defaults describe the root
`compose.yaml`; `compose.auth.yaml` adds the authentication settings below.

| Variable                                        | Default                                             | Purpose                                                                                       |
| ----------------------------------------------- | --------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `GATEWAY_PLAY_HOST`                             | **required**                                        | Public DNS name served by Traefik.                                                            |
| `BYOND_SERVER`                                  | **required**                                        | Operator's game-server host and port, for example `game.example.org:1337`.                    |
| `GATEWAY_DEPLOYMENT_ID`                         | `tgportals`                                         | Stable, unique deployment and Compose project identity.                                       |
| `GATEWAY_SLOT_COUNT`                            | `4`                                                 | Number of managed slots, from 1 to 99.                                                        |
| `GATEWAY_TRAEFIK_NETWORK`                       | `public`                                            | Existing Docker network shared with Traefik.                                                  |
| `GATEWAY_TRAEFIK_ENTRYPOINT`                    | `https`                                             | Traefik entrypoint used by the gateway routes.                                                |
| `GATEWAY_PLAY_SCHEME`                           | `https`                                             | Scheme in the landing page's slot links.                                                      |
| `GATEWAY_ACCOUNT_PREFIX`                        | `LGplayer`                                          | Fixed prefix for generated per-slot account names.                                            |
| `GATEWAY_SLOT_PATH`                             | `/{account}/`                                       | Fixed route template for each slot.                                                           |
| `GATEWAY_SLOT_STATUS_ORIGIN`                    | `http://{deployment}-player{number}:8080`           | Private origin used by landing occupancy polling.                                             |
| `GATEWAY_QUERY_HOST`                            | empty                                               | Optional host for the landing page's game-server status panel.                                |
| `GATEWAY_QUERY_PORT`                            | empty                                               | Optional BYOND status-query port; set with `GATEWAY_QUERY_HOST`.                              |
| `GATEWAY_PUBLIC_URL`                            | empty                                               | Public base URL for link-preview meta tags (see landing README).                              |
| `GATEWAY_PLAYER_IMAGE`                          | `ghcr.io/flashdim/tgstation-gateway-player:latest`  | Player image used by the manager.                                                             |
| `GATEWAY_LANDING_IMAGE`                         | `ghcr.io/flashdim/tgstation-gateway-landing:latest` | Landing-page image.                                                                           |
| `GATEWAY_MANAGER_IMAGE`                         | `ghcr.io/flashdim/tgstation-gateway-manager:latest` | Manager image.                                                                                |
| `GATEWAY_IMAGE_POLICY`                          | `pull`                                              | Manager image policy: `pull` or `local`.                                                      |
| `SELKIES_WAYLAND`                               | `true`                                              | Use the Selkies Wayland desktop; `false` selects X11.                                         |
| `SELKIES_MODE`                                  | `websockets`                                        | Selkies streaming mode.                                                                       |
| `SELKIES_AUTO_GPU`                              | `true`                                              | Enable Selkies automatic GPU selection.                                                       |
| `SELKIES_USE_CPU`                               | `false`                                             | Force CPU encoding.                                                                           |
| `SELKIES_ENCODER`                               | `h264enc`                                           | Selkies video encoder.                                                                        |
| `SELKIES_FRAMERATE`                             | `60`                                                | Stream frame rate.                                                                            |
| `SELKIES_VIDEO_BITRATE`                         | `8000`                                              | Video bitrate.                                                                                |
| `SELKIES_AUDIO_BITRATE`                         | `128000`                                            | Audio bitrate.                                                                                |
| `SELKIES_SCALING_DPI`                           | `96`                                                | Client display scaling DPI.                                                                   |
| `SELKIES_ENABLE_RESIZE`                         | `true`                                              | Allow the browser to resize the desktop.                                                      |
| `SELKIES_GAMEPAD_ENABLED`                       | `false`                                             | Enable gamepad input.                                                                         |
| `SELKIES_MICROPHONE_ENABLED`                    | `false`                                             | Enable microphone input.                                                                      |
| `SELKIES_WEBCAM_ENABLED`                        | `false`                                             | Enable webcam input.                                                                          |
| `SELKIES_FILE_TRANSFERS`                        | `none`                                              | File-transfer policy.                                                                         |
| `SELKIES_PRINTING_ENABLED`                      | `false`                                             | Enable printing.                                                                              |
| `SELKIES_UI_TITLE`                              | `LazorGator Party`                                  | Selkies interface title.                                                                      |
| `SELKIES_UI_SHOW_LOGO`                          | `false`                                             | Show the Selkies logo.                                                                        |
| `SELKIES_UI_SHOW_CORE_BUTTONS`                  | `false`                                             | Show core Selkies controls.                                                                   |
| `SELKIES_UI_SIDEBAR_SHOW_*`                     | `false`                                             | Sidebar controls are disabled by default; see `compose.yaml` for the individual variables.    |
| `SELKIES_MANUAL_WIDTH`, `SELKIES_MANUAL_HEIGHT` | empty                                               | Optional fixed desktop dimensions.                                                            |
| `GATEWAY_MANAGER_GPU`                           | `false`                                             | Give managed players access to host `/dev/dri`; see [`manager/README.md`](manager/README.md). |
| `DRI_RENDER_GID`                                | empty                                               | Optional host render-node group ID for GPU access.                                            |

The optional game-status panel queries the configured DreamDaemon host; it is
separate from the public player-streaming hostname. Occupancy reports connected
streaming viewers, not authenticated ownership or in-game activity.

### Authenticated Compose settings

| Variable                        | Default                                          | Purpose                                                                              |
| ------------------------------- | ------------------------------------------------ | ------------------------------------------------------------------------------------ |
| `GATEWAY_AUTH_PROXY_IP`         | **required**                                     | Traefik's exact address on the private network shared with the auth service.         |
| `GATEWAY_SELKIES_MASTER_SECRET` | **required**                                     | Private random secret of at least 32 bytes for manager-to-player Selkies operations. |
| `GATEWAY_AUTH_IMAGE`            | `ghcr.io/flashdim/tgstation-gateway-auth:latest` | Auth gateway image.                                                                  |
| `GATEWAY_CLIENT_AUTH`           | `true`                                           | Enables auth-aware landing and manager behavior in the overlay.                      |
| `GATEWAY_PLAYER_NETWORK`        | `<deployment-id>-backend`                        | Private player network created by the auth overlay.                                  |

### On-demand pausing (optional, requires the auth overlay)

Disabled by default. When enabled, the manager pauses unused player containers
and resumes them when an authenticated player joins. Paused containers keep
their memory; see [`manager/README.md`](manager/README.md#pausing-and-on-demand-resume)
for behavior, limits and unverified compatibility.

| Variable                       | Default              | Purpose                                                                                                      |
| ------------------------------ | -------------------- | ------------------------------------------------------------------------------------------------------------ |
| `GATEWAY_PAUSE_IDLE_SECONDS`   | `0` (disabled)       | Pause a slot after this many seconds without viewers; at least `60`. Requires `GATEWAY_CLIENT_AUTH=true`.    |
| `GATEWAY_STOP_PAUSED_SECONDS`  | `0` (never stop)     | Stop a container that has been paused this long, releasing its memory; `0` or at least `60`.                 |
| `GATEWAY_MAX_ACTIVE_SLOTS`     | `GATEWAY_SLOT_COUNT` | Maximum unpaused, running slots; a resume beyond it is refused.                                              |
| `GATEWAY_WAKE_TIMEOUT_SECONDS` | `120`                | Time allowed for a resumed container to become healthy before the resume fails and the container is stopped. |

The auth Compose file also enables `GATEWAY_CLIENT_AUTH` and builds the manager
image locally. Do not reuse `GATEWAY_DEPLOYMENT_ID` for separate deployments.
The manager recreates its owned player containers when its settings change;
their BYOND documents and data volumes are retained.

## Project status

The player image, landing page, manager, and optional auth gateway are
experimental components. The project does not host a game server, provide
multi-host orchestration, or automatically establish an external identity or
TLS boundary. The operator reports real-world authenticated fixed-slot
verification, including temporary per-slot token assignment; see the
[verification record and operator runbook](auth/README.md#verification-record-and-repeat-checks).
Interactive gameplay and compatibility across other deployments/browsers remain
unverified. See [`ROADMAP.md`](ROADMAP.md) for goals and acceptance criteria.
