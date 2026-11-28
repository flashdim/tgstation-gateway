# Roadmap

## Goal and boundaries

The long-term goal is to enable players to use the standard Windows BYOND client
in a browser to play one operator-configured tgstation server. The first
multi-player deployment targets one Docker host, with a fixed number of
always-running player containers permanently assigned to accounts. Keep the
game server and tgstation-server separate; neither is managed by this project.

The current repository provides a single-player BYOND image, an optional
landing-page prototype with validated slot configuration, a Compose generator
for fixed account containers, an optional two-account nginx boundary example,
and a fixed-slot manager with direct Traefik routes. The manager starts persistent
players but does not assign or authorize users. Landing now polls configured
private Selkies endpoints for viewer occupancy, with unknown status on failed
or stale observations; this is fixture-tested, not verified in a real deployment.
Landing links do not establish authenticated ownership or report container health. Routing and lifecycle
fixtures use mock backends; a complete authenticated gameplay session and the
operator's actual deployment remain unverified.

This is a private, self-hosted solution. Access control and connection security
are the operator's responsibility outside the project. The gateway must still
isolate sessions and provide a clear, enforceable boundary for those external
controls. Do not assume a particular proxy or identity provider.

Milestones are ordered by dependency, not dates. An item is complete only when
its acceptance criteria are demonstrated and documented. Exact implementation
choices and performance targets remain open until supported by measurements.

## 1. Player image foundation — in progress

Provide an independently usable, single-player Wine/BYOND image.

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
