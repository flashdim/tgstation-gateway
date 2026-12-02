# Landing page

`landing/` serves the gateway's browser-facing landing page and optional
read-only status panels. Its Docker image contains the server, browser assets,
and locally stored artwork.

## Responsibilities

- `server.py` validates startup configuration, serves the page, and generates
  slot data from the configured deployment.
- `sessions.py` polls configured private Selkies endpoints for streaming-viewer
  occupancy in standalone deployments.
- `status.js` and the optional `GATEWAY_QUERY_HOST`/`GATEWAY_QUERY_PORT` pair
  provide a read-only BYOND game-server status panel.
- `index.html`, `page.js`, `wizard.js`, `narsie.js`, and `style.css` implement
  the page and its browser interactions. `assets/` contains its local images
  and attribution.

The landing page lists configured slots and builds their links; it does not
proxy player traffic, assign authenticated ownership, or report player
container health. Viewer occupancy indicates connected streaming sessions,
not whether a player is using the game. Failed or stale observations remain
unknown rather than being reported as open.

With the optional ownership gateway enabled, the page automatically initializes
an anonymous guest token and keeps it in per-tab `sessionStorage`. No login is
required; the token is not proof of a trusted user. See
[`auth/README.md`](../auth/README.md) for expiry, browser requirements and the
operator's admission-control responsibilities. The page independently polls
its read-only ownership endpoint. Play, Reconnect, and Watch reflect ownership
even when viewer occupancy differs; unknown ownership disables joining. An
explicit action sends a join request, and the gateway determines the role and
authorized same-origin stream route. The owner sees the server-reported
reconnect countdown while no controller is connected; it reaches zero when the
gateway closes the idle slot. Status and asset requests do not claim a slot.
Without the optional gateway, links retain their local-only behavior: `#shared`
is a viewer hint, not an access control boundary.

In authenticated deployments the gateway polls Selkies with its existing
per-slot master credentials and exposes only boolean or unknown occupancy at
the authenticated `/_gateway/occupancy` endpoint. Selkies credentials and player
session details never reach the landing page. Failed or stale observations remain
UNKNOWN and do not affect ownership or joining.

## Configuration

The managed Compose deployment supplies `GATEWAY_PLAY_HOST`,
`GATEWAY_PLAY_SCHEME`, `GATEWAY_SLOT_COUNT`, `GATEWAY_ACCOUNT_PREFIX`,
`GATEWAY_SLOT_PATH`, `GATEWAY_DEPLOYMENT_ID`, and
`GATEWAY_SLOT_STATUS_ORIGIN`. It optionally supplies `GATEWAY_QUERY_HOST` and
`GATEWAY_QUERY_PORT` to enable the game status panel. Defaults and setup are
listed in the [root README](../README.md); configuration and routes are
assembled by the [root Compose file](../compose.yaml).

### Link previews

`index.html` carries Open Graph and Twitter card tags so pasting the site URL
into Discord and similar services shows a title, description and
`assets/preview.png` (1200×630; see `assets/ATTRIBUTION.md`). Crawlers need
absolute URLs, so set `GATEWAY_PUBLIC_URL` to the site's public origin, for
example `https://play.example.test`. It must be an `http(s)` origin without
path, query or credentials; invalid values stop startup. The server substitutes
it into `{{PUBLIC_URL}}` placeholders in `/` and `/index.html`. When unset, the
tags that need absolute URLs (`og:url`, `og:image`, `twitter:image`, canonical
link) are omitted; the base URL is never derived from request headers.

Crawlers fetch the page and image without cookies or credentials. Access control
is external: if the operator's proxy requires authentication for `/`, previews
will not render. Exempt `/` and `/assets/preview.png` (at least) from
authentication; they expose only static page content, and slot routes stay
protected. Platforms cache previews, so changes can take time to appear; use the
Discord or Open Graph debuggers to refresh and verify.

Status origins are operator-configured private player backends. They must be
reachable from the landing container and must not be derived from browser
input. The landing page is not an authorization boundary: protect it and all
player routes at the operator's proxy.
