# Changelog (introvert/camoufox)

One entry per browser release, newest first. Each entry says what was fixed and how
the release was checked against the one before it (docs/RELEASING.md). The release
notes on GitHub are made from the entry.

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
