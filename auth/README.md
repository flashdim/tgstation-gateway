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

The gateway issues browser sessions as secure, HTTP-only cookies. Slot joins
and releases are explicit requests; a controller lease is distinct from a
viewer grant. The gateway rejects client-supplied identity and role headers,
and revokes associated grants and streams when sessions or clients are
invalidated.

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
TLS, network restrictions, or host security. Keep the auth data volume and
issued client keys private. Do not expose the Docker API or player backends to
clients. Player desktops and their data are shared by authorized viewers of a
slot; this design does not create per-user desktops or BYOND accounts.
