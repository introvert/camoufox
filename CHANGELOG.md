# Changelog (introvert/camoufox)

One entry per browser release, newest first. Each entry says what was fixed and how
the release was checked against the one before it (docs/RELEASING.md). The release
notes on GitHub are made from the entry.

## 162.0-beta.50 (unreleased)

Firefox 162.0, upstream daijro/camoufox through `ab13759`, open pull requests up to #1185, and
the browser-side fixes merged upstream through `eb3f995` (2026-12-21) listed below.

### Fixed
- **Firefox 162.0.** The patch stack applies to clean 162.0 sources, 82/82 with no
  fuzz (`make verify-patches`). Nine patches were regenerated: Firefox 162 counts a
  worker's evaluating scripts itself (the Playwright ScriptLoader hunks are gone), a
  content mouse event also answers the parent's new `ReplyMouseEvent`, and
  `nsBaseHashtable::GetWeak()` is `GetRawPtr()`. PGO profiles and the contentaccessible
  manifest (regenerated from stock 162.0) are pinned to 162.0. The Remote Settings dumps
  are 161.0.1's, which are also what 162.0 selects: on 2026-12-09 the server had no
  record filtered to 162, and the newest lists apply from 161.0a1 on. macOS builds use
  the 27.2 SDK, the oldest Firefox 162 accepts (Mozilla's `macosx64-sdk-27.2` toolchain).
  Stock 162 no longer lets a page load `chrome://global/content/` files, and
  `contentaccessible-parity` expects that now.
- **A context's locale on Firefox 162.** 162 lets only the parent set a browsing
  context's `languageOverride`, and only to one language tag. Juggler set it from the
  content process and swallowed the error, so every context would have reported the
  launch's `navigator.languages` and Accept-Language. The parent sets it now, and a
  language list is accepted when every entry is a tag. `context-locale-follows` covers it.
- **A context's own user agent wins over a launch-wide one in the window.** With
  `navigator.userAgent` in the launch config and Playwright's `user_agent` on a context,
  the header carried the context's value and `navigator.userAgent` the launch's. The
  window and its workers now read the context's first, as the header does.
  `navigator-user-agent-global-config` covers it.
- **Workers follow a context's font list and canvas protection.** A `FontFace` with
  `local()` in a worker saw the host's fonts under `setFontList`, and a canvas
  `ImageBitmap` posted to a worker gave `VideoFrame.copyTo` the raw pixels. Both now
  take the worker's own context and decision. `context-font-local-routes` and
  `video-frame-canvas-protection` cover them.
- **The audio guards compare with stock Firefox of the same release.** Firefox 162
  computes decibels to gain with `expf` instead of `powf`, which moves every Web Audio
  graph with a compressor, so the values recorded on 152-161 no longer describe stock.
  `audio-matches-stock` renders its probe in stock 162 on the same host, and
  `cpu-vendor-estimates` reports a key stock 162 moved as unverified for the other
  architecture until that is recorded again.
- **No container label in the URL bar on Firefox 162.** 162 moved containers into a
  Rust store, so juggler could no longer mark its containers non-public, and every
  Playwright context showed "JUGGLER <id>" beside the address. Contexts are policy
  containers now, the one kind Firefox creates non-public. `visible-automation-cues`
  caught it and covers it.
- **WebAuthn client capabilities follow the presented OS** (daijro/camoufox#1180). A
  Windows identity on Linux read four `getClientCapabilities()` keys as false. The fork
  also answers them true for an Android identity, as Firefox for Android does.
- **A canvas-sourced VideoFrame is protected like getImageData()** (daijro/camoufox#1179).
- **`decodingInfo()` agrees with `canPlayType()`** for spoofed codecs (daijro/camoufox#1185).
- **The window reports a launch-wide `navigator.userAgent`** set without a context value
  (daijro/camoufox#1182).
- **A direct `FontFace` `local()` load respects a context's font list**
  (daijro/camoufox#1178, adapted: the fork's existing check takes the context from the
  font set's document).
- **Closing a context while its page opens no longer wedges `new_page()` everywhere**
  (daijro/camoufox#1176).
- Juggler: Playwright 1.65's `legacyInterceptor` download option is accepted (#1171);
  traces carry frame snapshots on pages with adopted style sheets (#1177); locators
  pierce closed shadow roots under `forceScopeAccess` (#1181); `route_web_socket()`
  fails loudly under world isolation instead of silently not routing (#1183).
- CI: the native gate fails on a skip outside its allowlist (#1184). `patchstack.py
  verify` replays CRLF and Latin-1 patches correctly.
- **A Mac renders at its Retina scale** (launcher, `python/` and `typescript/`). A
  drawn `devicePixelRatio` was kept only when it was a zoom no display offers, so the
  MacBook screens fpgen draws for most macOS identities (1512x982, 1728x1117, ...)
  reported a ratio of 1, which no MacBook has. Headless or on a virtual display, a
  ratio the OS offers is now the scale the browser renders at, as a phone's is; a
  headful window keeps the monitor's. Offline macOS draws: 15 of 20 at 2, against 1
  of 30 before. `test_launch_geometry.py` and `launch.test.ts` cover both modes.
- **The launcher installs this fork's own browser** (`repos.yml` Official is
  `introvert/camoufox`). It fetched daijro/camoufox's newest release, which has none of
  this fork's patches; upstream's 159.0-beta.52 (2026-12-21) installed without an
  executable the launcher could find, and launches without `executable_path` failed.
  Draft releases, which a token with push rights is shown, are skipped.
- **A PowerVR Android phone has an ARM CPU** (launcher). The PowerVR GPU was missing
  from the ARM GPU table, so about one Android identity in eleven drew an Intel CPU and
  rendered x86 audio, canvas and Opus. A test checks every recorded Android GPU.
- **`isUserVerifyingPlatformAuthenticatorAvailable()` is true on a macOS identity**, as
  on every stock Mac, and an unadjusted pointer lock without a gesture fails with
  `NotAllowedError` on Windows and macOS identities, as there (daijro/camoufox#1249's
  standalone parts). Unlike upstream's, a Linux or Android identity on a Windows host
  says unadjusted movement is unsupported, as those OSes' widgets do. `webauthn-uvpaa-macos` and `pointer-lock-unadjusted` fail on beta.49.
- **Plugin update requests name the Firefox version** (#1277). The OpenH264 and Widevine
  update URL carried `161.0.1-beta.49`, which the update server answers 400 to, so a
  build never updated its plugins and sent a request stock never sends.
  `update-url-firefox-version` fails on beta.49.
- **Reader View's page check runs as in stock** (#1250), so the window's global names
  come in stock's order; it was pinned off. `release-rollouts` also checks that
  `Request.body` and `Request.duplex` exist (Firefox 162's default).
- **An unknown font family resolves to the identity OS's default sans** (#1281). The
  Windows and macOS fontconfigs lacked fontconfig's sans-serif fallback, so on a Linux
  host the browser's own tabs and menus drew in Cascadia Code. Pages are unchanged.
- Memory (#1272, #1273): uBlock Origin's startup garbage is collected within seconds
  (about 220 MB held instead of 480), and with software rendering an idle window frees
  its render targets (about 20 MB each).
- Juggler: `goto()` reaches Firefox's own about: pages (#1189); screencast frames show the
  page as scrolled (#1190). Linux launches no longer create an empty `~/camoufox`
  (#1192). The SIMD translators behind `general.cpu_identity` handle `vmovlps`, `movhps`
  and shifted `add`/`sub` immediates (#1265; no current translation used them).
- Selection colors: a Windows or macOS identity on a Linux host showed GTK's `Highlight`
  (`rgb(53, 132, 228)`), light and dark. `Highlight`, `HighlightText` and Windows'
  `AccentColor` are now stock Firefox's for the claimed OS; every other system color
  already matched Firefox 162's own. Checked on beta.49 with the launcher change against
  fpgen's Firefox records of each OS (docs/HOST-PARITY.md).
- A Linux host with no sound server now gets a warning: `AudioContext` reported 0 output
  channels there. A PulseAudio null sink at 48 kHz gives 2 and 48000 (checked on beta.49);
  the READMEs say how.
- A launch's window is now sized for its identity's chrome (`outerHeight - innerHeight`),
  as a context's already was. It was sized for the toolbars as they measure, which
  differ: 74 CSS pixels in a window up to about 700 tall, so a 528-tall identity read
  `outerHeight` 516; and a fraction of a pixel at some ratios (85.5 at 2, 85.33 at 1.5 and
  3), so a Mac read `innerHeight` one over and other ratios `outerHeight` one short.
  `context-relaunch-parity` failed on both. Where the toolbars are shorter, the content
  stays pinned to the identity's size below them until a page goes fullscreen or the
  window is resized. Checked on beta.49 with the new module:
  outer and inner match the identity at ratios 1, 1.25, 1.5, 2 and 3, and at 528 tall
  (beta.49 itself reads 516, and 956 at 2).

### Not taken from upstream
- daijro/camoufox#1174 makes an HTTP/2 `RST_STREAM(NO_ERROR)` after headers end the
  response as Chromium does. Stock Firefox fails it, so a server could tell Camoufox
  from the Firefox it claims (`network-errors-are-firefoxs` in ci/tribal-rules.yml).
- The camoucore launcher move and its follow-ups, as before, and upstream's rename to
  Camoucat (#1239 and on). #1164's Windows import library backport is in Firefox 160
  and later.
- Real Firefox font lists from BrowserForge (#1283) need camoucore's driver data.
- Headless drawing on the GPU with a desktop window's frame (#1246, #1269) replaces the
  virtual displays this fork's mobile mode and guards rely on.
- From #1249: voices' word boundaries and a removed frame's colorDepth change
  `voice-spoofing` and `zz-stock-cost-parity`, which this fork reworked for per-context
  voices. They need a port of their own.

### Not done yet
- A fresh `remote_settings.py pin` (same selection, newer list contents).
- The ARM64 CPU reference (`cpu-probe/results`) is 159.0's: canvas keys since 160 and
  Web Audio since 162 go unverified for an ARM64 identity on x86-64.
- The regression check against beta.49 (docs/RELEASING.md step 4).
- Firefox 162.0.1 (released 2026-12-16). The stack applies to its sources once
  `media-device-spoofing` takes 162.0.1's chrome-caller argument (86/86 with no fuzz,
  checked from the `FIREFOX_162_0_1_RELEASE` tag); the PGO and Remote Settings pins and
  the contentaccessible manifest need Mozilla's servers.

## 161.0.1-beta.49 (2026-12-08)

Firefox 161.0.1, upstream daijro/camoufox through `c7bc213`.

### Fixed
- **A context keeps its device across a COOP page.** A page that sends
  `Cross-Origin-Opener-Policy` replaces the tab's top browsing context, and Firefox carries
  only the user agent over to the new one. A `NewContext(os="android")` phone on a desktop
  launch then reported `maxTouchPoints` 0, a fine pointer and `devicePixelRatio` 1 on such a
  page (www.whatismybrowser.com sends `same-origin`) and on every page the tab loaded after
  it. A desktop context lost its scale factor the same way. beta.47 and beta.48 alike.
  Juggler re-applies the context's overrides when the tab switches process, as upstream
  Playwright does since r1584. `mobile-mode` now loads a COOP page in a phone context: it
  fails on beta.48 and passes on beta.49.
- **A phone context on a desktop launch at a display scale** (launcher only, so the
  `python/` and `typescript/` packages, PR #45). `NewContext(os="android")` raised "No
  recorded phone has a device pixel ratio of 1.25" whenever the launch drew a 1.25 or 1.5
  display scale: 24 of 60 Linux launches here. The phone now renders at its own ratio.

### Checked against beta.48
Full guard suite on beta.48 and on beta.49 (both uBO seeded), one after the other on the
same host (2026-12-04), Linux x86_64. beta.48 ran at load average 5-10; another user's
jobs raised it to 110-150 (64 cores) during beta.49's run and the reruns.
`ci.compare_guard_runs`: **no unwaived regression**, 118/120 pass on beta.49.

| group | beta.48 | beta.49 |
|---|---|---|
| spoofing | 42/43 | 43/43 |
| automation | 31/31 | 31/31 |
| stock parity | 46/46 | 44/46 |

- **Fixed:** `mobile-mode`, the COOP check added in this release (above).
- **Waived, host load:** `driven-click-count` and `getter-cost-parity` failed on beta.49.
  Rerun twice on each build, alternating builds under the same load: `getter-cost-parity`
  failed 4/4 on beta.48 and 4/4 on beta.49; `driven-click-count` passed 1/4 on beta.48
  and 2/4 on beta.49. beta.49 changes only a Juggler listener, outside both paths.

Sites, beta.49 on Linux x86_64 with each persona, against beta.48's results: no change
(whatismybrowser names the claimed OS; sannysoft fails only "Chrome (New)"; CreepJS
6-13% like headless; BrowserScan 80-90%). A `NewContext(os="android")` phone keeps
`devicePixelRatio`, 5 touch points, a coarse pointer and its window size through
www.whatismybrowser.com and every page loaded after it, in the same tab and in a new one.

PR #46's CI passed the build, Python, TypeScript, the three guard groups, Playwright,
memory growth and the packaged install. ARM64 and macOS builds are not tested here.

## 161.0.1-beta.48 (2026-12-03)

Firefox 161.0.1, upstream daijro/camoufox through `c7bc213`.

### Fixed
- **Firefox 161.0.1.** PGO profiles, Remote Settings dumps and the contentaccessible
  manifest are pinned to 161.0.1. The manifest was regenerated from the stock 161.0.1
  build, and four file hashes changed. The patch stack applies to clean 161.0.1 sources.
- **Memory stays bounded when pages keep opening and closing** (daijro/camoufox#1162).
  Juggler minimizes the parent's memory every tenth closed page. Before, the parent grew
  by about 10 MB per page, with no bound: 3.2 GB after 300 pages.
- **A fresh profile no longer waits 4-7 s for uBlock Origin** (daijro/camoufox#1159). The
  bundled uBO starts from a selfie shipped in the package, instead of compiling its lists
  while it holds the page's requests. The workflow half is not in this fork: a local
  release seeds every package, and `ubo-seeded-start` checks the result
  (docs/RELEASING.md step 3).

### Already in the fork
- daijro/camoufox#1158: the locale is computed once and thread-safely, the
  Accept-Language dirty flag is cleared first, and plain `http://` keeps its own
  Accept-Encoding. Its tests are taken; they pass on the fork's patches.

### Not taken from upstream
- **The launchers' move to CamouBrowser/camoucore** (daijro/camoufox#1149 and follow-ups).
  This fork keeps its own `python/` and `typescript/` launchers: the Android persona and
  the window and iframe fixes live there. Upstream's other changes since `41ca0e4` are
  the move's plumbing and comment updates, with no browser change.
- camoucore `63f6113`: the launcher half of #1140, a warning when a context proxy carries
  the browser's own traffic. This fork routes that traffic on purpose (#1065).
- daijro/camoufox#1157 renames CI artifacts in workflow files. #1161 is a draft.

### Checked against beta.47
Full guard suite on beta.47 and on beta.48 (uBO seeded), one after the other on the same
host (2026-12-03), Linux x86_64. The host was shared with another user's load (load
average about 130 on 64 cores), so the timing guards were rerun on both builds.
`ci.compare_guard_runs`: **no unwaived regression**, 116/120 pass on beta.48.

| group | beta.47 | beta.48 |
|---|---|---|
| spoofing | 43/43 | 43/43 |
| automation | 30/31 | 30/31 |
| stock parity | 42/46 | 43/46 |

- **Waived, host load:** `driven-click-count` and `driven-key-repeat` failed once each
  on beta.48. Rerun twice on each build, each passed once and failed once on beta.47 and
  on beta.48 alike.
- **Fail on both:** `getter-cost-parity`, whose own control getters differ 2x between
  stock and Camoufox on this host, so the guard calls its check vacuous here (it passes
  on CI). `ubo-seeded-start` fails on beta.47 by design: it carries no seed.
- **`ubo-seeded-start` on beta.48** passed 1 of 4 runs here, on its kept-profile request
  limit (4 s). Every request's wait was logged on both builds under the same load:

  | longest same-origin wait | beta.47 | beta.48 |
  |---|---|---|
  | fresh profile | 10 s or more; uBO filtered after 19.5 s or not at all | 1.3-3.1 s; filtered after 2.3-4.4 s |
  | kept profile | 10.2-10.4 s | 7.4-8.1 s |

  On the kept profile, both builds hold requests while uBO reads its stored selfie, then
  release them together; beta.48 does it sooner. This is an improvement over beta.47 in
  every case, so it is not a regression. The 4 s limit comes from CI runners (0.3 s
  there), which cannot seed yet and skip the guard.
- `context-relaunch-parity` failed once on CI (a window 12 px taller in the context than
  on relaunch). Rerun: it passed on CI, and 3/3 locally on beta.48; beta.47 fails it 1 of
  3 the same way, so it is older than this release.
- **Fixed on beta.48 only:** `contentaccessible-parity`, `firefox-version-pin` and
  `stock-gpu-parity` pin Firefox 161.0.1, which beta.47 (161.0) is not.

Unit tests: `ci/tests` 358 passed, 1 skipped. On CI (PR #44), the build, Python, the three
guard groups, Playwright, memory growth and the packaged install passed. ARM64 and macOS
builds are not tested here.

## 161.0-beta.47 (2026-11-30)

Firefox 161.0, upstream daijro/camoufox through `41ca0e4`.

### Fixed
- **Humanized clicks inside an offset iframe land on their target** (daijro/camoufox#1150,
  #1143). The frame's offset was added twice in the isolated realm, so a small target was
  missed and `click()` timed out. Reproduced on beta.46: the click misses without the fix
  and lands 3/3 with it, with and without `main_world_eval`.
- **A caller's window size survives the drawn identity** (#40). Setting only the
  inner or only the outer size kept that size; the other side follows from the drawn
  frame and chrome sizes, within plausible bounds. The drawn screen is at least as
  large as the window. Before, `startup-size-hold-yields`, `startup-size-frame-extents`
  and `context-relaunch-parity` failed intermittently.
- Windows builds name Camoufox, not Mozilla, in their version resources (daijro/camoufox#1138;
  Linux and macOS builds are unaffected).
- The build preflight uses `gmake` when the host's `make` is too old (daijro/camoufox#1137).

### Not taken from upstream
- daijro/camoufox#1140 (browser traffic on the first context proxy): #1065, merged upstream,
  covers the same case.
- daijro/camoufox#1146 is a draft. daijro/camoufox#1117 edits workflow files, which this
  fork cannot push yet.

### Skiplist
- Five upstream Playwright tests on `grid.html` (`test_bounding_box` and its locator twin,
  async and sync, and `test_should_screenshot_with_mask`) pass again and leave
  `ci/skiplist.yml`. Firefox 161 removed `HeadlessLookAndFeelGTK.cpp`, which forced classic
  scrollbars in headless mode. Headless Linux now draws GTK's overlay scrollbars, as stock
  Firefox 161 does. Measured on the bare binary: 0 px gutter on beta.46 and beta.47 alike,
  so this came with Firefox 161 and is not a change in beta.47.

### Checked against beta.46
Full guard suite on beta.46 and beta.47, one after the other on the idle build host
(2026-11-30), Linux x86_64. `ci.compare_guard_runs`: **no guard changed outcome**.

| group | beta.46 | beta.47 |
|---|---|---|
| spoofing | 43/43 | 43/43 |
| automation | 30/30 | 30/30 |
| stock parity | 46/46 | 46/46 |

Unit tests: `ci/tests` 345 passed. On CI (PR #41), Python, TypeScript, TypeScript (browser),
the three guard groups and the packaged install passed. ARM64 and macOS builds are not tested
here.

## 161.0-beta.46 (2026-11-29)

Firefox 161.0, upstream through `85d48b0` (#39).

### Fixed
- **WebRTC behind a SOCKS5 proxy works again.** Firefox 161 removed the socket process
  and runs ICE in the content process. The UDP ASSOCIATE relay now runs in the parent,
  next to the socket it relays, and the STUN filter still checks each datagram's real
  destination.
- **The tracking-protection lists load again.** `161.0-beta.46` compares below `161.0a1`,
  which dropped every Remote Settings record meant for 161. Filters now see the Firefox
  version.
- Pinned the PGO profiles, Remote Settings dumps, the contentaccessible manifest and
  the CPU reference for 161.
- From upstream: `document.lastModified` and XSLT dates use the claimed timezone (#1135);
  the baseline avail rect is kept when you set the screen or window (#1136); a Mac's core
  count is bounded by its GPU (#1104); a request redirected to a non-HTTP channel no longer
  leaks its page (#1147); main-world, worker-promise, NetworkObserver, search-region,
  context-proxy and native-line-break fixes.

### Checked against beta.45
spoofing 41/43, automation 29/30, stock parity 42/46 on Linux x86_64.
- **Fail on 160.0.1 too:** `getter-cost-parity`, `startup-size-hold-yields`,
  `driven-move-coalescing`.
- **Passed on rerun:** `context-relaunch-parity`, `startup-size-frame-extents`,
  `main-world-eval-globals`, `driven-click-count`.

## 160.0.1-beta.45 (2026-11-24)

Firefox 160.0.1, upstream through `f24d59c` (#38).

### Fixed
- From upstream:
  - human input settings and the myuri upgrade (#1112)
  - the closed-page leak, driven key-repeat bursts and the macOS launch hang (#1116)
  - the release pipeline builds a commit that was already tested (#1121; workflow files
    not included)

### Checked
spoofing 41/41, automation 29/29, stock parity 45/45. `ubo-lists-frozen`,
`driven-move-coalescing` and `getter-cost-parity` failed under build load and passed when
rerun on an idle machine.

## 160.0.1-beta.44 (2026-11-20)

Firefox 160.0.1, upstream through `4c909d6` (#37).

### Fixed
- Firefox 160.0.1: PGO profiles, contentaccessible manifest and Remote Settings dumps
  pinned. The patch stack replays 78/78 on clean sources.
- From upstream:
  - driver-only humanize with myuri
  - the driver hidden from stacks
  - input timestamps on the OS tick
  - an ARM Linux identity draws llvmpipe
  - GPU-probe budget fixes
- Android persona: Fenix system colors, a fixed-width `monospace`, no
  `navigator.serial`/`getDisplayMedia`/`SpeechRecognition`, `screen.mozOrientation`
  follows the orientation override.

### Checked
spoofing 41/41, automation 29/29, stock parity 45/45. With no CPU claim, all 99
cpu-probe keys match stock 160.0.1. Unit tests: ci 332, Python 1044, TypeScript 38 files,
Juggler 4.
- **Known gap:** five canvas keys of an emulated ARM64 identity stay unverified until
  stock 160 is recorded on ARM64.
