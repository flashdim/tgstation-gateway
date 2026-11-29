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

