# Player manager

`manager/` contains the privileged, single-host slot manager and its supporting
deployment files:

- `slot-manager.sh` creates and reconciles one persistent player container per
  configured slot using the Docker CLI.
- `Dockerfile` packages the manager script and the project's seccomp profile.
- `seccomp.json` is the profile applied to manager-created players. It keeps
  Docker's default restrictions and permits the 32-bit `socket` syscall needed
  by Wine.
- `compose.gpu.yaml` is an optional GPU-access override for the root deployment
  Compose file.

The manager validates project ownership before changing containers or volumes.
It assigns each slot a stable account and route, preserves BYOND documents and
player data when recreating owned containers, and reconciles configured slots.
It does not manage the game server or containers outside its project ownership
boundary.

## Deployment and configuration

Use [`../compose.yaml`](../compose.yaml) for the standard deployment and add
[`../compose.auth.yaml`](../compose.auth.yaml) when enabling the authorization
gateway. The root README lists the Compose environment variables and defaults.
The manager requires Docker daemon access, which is effectively host-root
access; do not make that API available to players or untrusted containers.

The optional GPU override bind-mounts host `/dev/dri` read-only into the
manager so it can determine a render-node group. Enable it with:

```sh
docker compose -f compose.yaml -f manager/compose.gpu.yaml up -d
```

The manager passes the GPU devices and render group to managed players, not to
the landing or auth services. GPU access is disabled by default and exposes
host graphics devices to player containers. `GATEWAY_MANAGER_GPU` and
`DRI_RENDER_GID` control this behavior.

For direct Docker runs, use `manager/seccomp.json` as the seccomp profile so
Wine receives the same narrowly scoped syscall exception as managed players.

## Pausing and on-demand resume

Optional and off by default (`GATEWAY_PAUSE_IDLE_SECONDS=0`); it requires the
auth overlay, because only the auth gateway knows who may use a slot.

**Pause.** About every five seconds the manager asks each running player's
Selkies sessions endpoint (through `docker exec`, using the container's own
master token, so no secret appears on a command line) whether anyone is
connected. After `GATEWAY_PAUSE_IDLE_SECONDS` of continuous emptiness it runs
`docker pause`. A slot is never paused when the occupancy answer is an error
or malformed (unknown counts as in use), when the gateway holds a fresh lease
for it (an owner or grant exists, or a join is in progress), or when a resume
request is pending. The manager publishes `pausing` and re-checks the lease
and occupancy before pausing; the gateway touches the lease before reading the
state, so a concurrent join and pause cannot both miss each other.
Occupancy queries run in parallel; the final pre-pause check is limited to one
candidate per pass so slow endpoints do not serialize every slot's checks.
If `GATEWAY_STOP_PAUSED_SECONDS` is set, a container paused that long is
stopped (`docker stop`) so its memory is released; its volumes are retained.

**Resume.** The auth gateway never talks to Docker. After authenticating the
session and applying its ownership rules (only `play` joins on an unowned slot
for a client that holds no other slot), it writes a request file
`wake/LGplayerNN` into the shared `slot_control` volume. The manager is the
only process that touches Docker: it validates the request name and nonce,
checks the container's ownership labels, enforces `GATEWAY_MAX_ACTIVE_SLOTS`,
then runs `docker unpause` (or `docker start` for a stopped container, or
recreates an absent one) and records a pending resume per slot, so repeated
requests start at most one. The slot's state (`running`, `paused`, `stopped`,
`absent`, `pausing`, `starting`, `failed`, `limit`) is published to
`state/LGplayerNN`; the gateway ignores state older than 15 seconds. The
landing page shows "Resume" for parked slots and "Starting…" while it polls
`join`, which returns `202` until the slot is healthy.

The resume is complete when the container answers its health URL. If an
unpaused container is not healthy halfway through `GATEWAY_WAKE_TIMEOUT_SECONDS`
the manager falls back to `docker stop` and `docker start`. If it is still not
healthy at the timeout, or Docker refuses, the container is stopped, marked
parked (reconciliation will not restart it), `failed` is reported, and the next
click starts a new attempt. Volumes are never removed.

**Limits and operations.**

- A paused container still holds its memory (players are limited to 8 GiB
  each); pausing saves CPU and stream work only. Use
  `GATEWAY_STOP_PAUSED_SECONDS` to release RAM. Size the host for the slot
  count, not for `GATEWAY_MAX_ACTIVE_SLOTS`, unless stopping is enabled.
- `GATEWAY_MAX_ACTIVE_SLOTS` limits resumes. After a manager (re)start all
  slots are recreated and running, so more than the limit may run until they
  go idle.
- A manager restart clears parked/paused bookkeeping and recreates players as
  usual; a gateway restart loses pending resumes, which time out and can be
  retried. If the manager is down the published state goes stale; new unowned
  play joins are unavailable until fresh state is published.
- The control volume is shared only by the manager and auth gateway and must
  not be mounted into player or landing containers. Request files are untrusted
  input to the manager.
- Pausing is not available without the auth overlay, and it does not change
  server-side behavior: a paused client appears to the BYOND server as a stalled
  connection and may be disconnected.

**Not verified.** Whether a paused-then-unpaused Wine/BYOND/Selkies session
recovers (network connections, X11/Wayland state, WebView2, stale server
connections) has not been tested against real gameplay; automated tests use a
fake Docker CLI and a gateway fixture. Record manual results separately from
health checks. The stop/start fallback only triggers on a failed health check,
not on a visibly broken but healthy session; if unpausing proves unreliable,
set `GATEWAY_STOP_PAUSED_SECONDS` low or leave pausing disabled.
