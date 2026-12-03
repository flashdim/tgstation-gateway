# Player container

`player/` builds the desktop container that runs one BYOND client for a
managed slot. `Dockerfile` installs the Selkies desktop, the selected Wine
runtime, BYOND, and the project's launch and session scripts in
`container/`.

## Runtime components

- `container/download-wine.sh` and `container/wine-proton.env` retrieve and
  verify the pinned standalone Proton-based Wine runtime.
- `container/install-client.sh`, `install-byond.sh`, and
  `install-graphics.sh` prepare the Wine prefix, BYOND client, and graphics
  libraries.
- `container/run-client.sh` supervises the BYOND pager. The connector scripts
  start Dream Seeker for a configured server when the slot has a saved BYOND
  key and a connected Selkies viewer.
- The remaining scripts and desktop files configure Plasma, X11 integration,
  health checks, and the Reset Session action.

Reset Session restarts the supervised pager and cleans up the existing Wine,
BYOND, Dream Seeker, and WebView2 processes before launching a fresh pager.
The connector starts Dream Seeker again only when a viewer is connected and
the configured account has a matching saved key.

The image purges optional desktop applications shipped by the Selkies base
before installing runtime dependencies. This keeps the KDE6/XWayland, Selkies,
audio, Proton Wine, Winetricks, WebView2, BYOND, and graphics pieces needed by
the player while avoiding unrelated desktop software.

The manager creates one player container and isolated persistent data volumes
per slot. The player image does not host a game server. Its active Wine runtime
is checksum-pinned Proton Wine; Ubuntu Wine packages provide runtime
dependencies. Graphics setup uses BYOND's bundled DirectX setup and a pinned
DXVK version.

The image is a building block for the managed deployment; a standalone player
deployment is not supported. Use `manager/seccomp.json` for direct Docker runs
so the seccomp policy matches the managed player containers. Selkies display
and streaming settings are supplied by the manager; their Compose defaults are
listed in the [root README](../README.md).
