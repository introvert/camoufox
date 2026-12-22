# Per-context fingerprint patches

`CAMOU_CONFIG` sets one identity for the whole browser. The per-context patches
let each Playwright context carry its own, so one Camoufox process can run many
sessions that do not correlate. The launchers use them through `NewContext()`
([Python](../python/README.md#one-browser-many-identities),
[TypeScript](../typescript/README.md#one-browser-many-identities)); this page is
for people working on the patches or driving the browser without a launcher.

## The setters

Each per-context patch adds a function to `window`. A setter stores its value
for the calling window's context, and is gone before any page script runs
(`window-setter-seal.patch`).

| Function | Patch | What a page sees |
|---|---|---|
| `setTimezone(tz)` | `timezone-spoofing.patch` | `Date`, `Intl.DateTimeFormat` and every other time API |
| `setScreenDimensions(w, h)` | `screen-spoofing.patch` | `screen.width`, `screen.height`, matching CSS media features |
| `setScreenColorDepth(depth)` | `screen-spoofing.patch` | `screen.colorDepth` |
| `setWindowPosition(x, y)` | `screen-spoofing.patch` | `screenX`, `screenY`, `screenLeft`, `screenTop` |
| `setNavigatorPlatform(platform)` | `navigator-spoofing.patch` | `navigator.platform` |
| `setNavigatorOscpu(oscpu)` | `navigator-spoofing.patch` | `navigator.oscpu` |
| `setNavigatorHardwareConcurrency(cores)` | `navigator-spoofing.patch` | `navigator.hardwareConcurrency` |
| `setNavigatorAppVersion(appVersion)` | `navigator-spoofing.patch` | `navigator.appVersion`, in workers too |
| `setNavigatorUserAgent(ua)` | `navigator-spoofing.patch` | `navigator.userAgent`, in workers too |
| `setWebRTCIPv4(ip)` | `webrtc-ip-spoofing.patch` | ICE candidates, SDP, `getStats()` |
| `setWebRTCIPv6(ip)` | `webrtc-ip-spoofing.patch` | The same, for IPv6 |
| `setWebGLVendor(vendor)` | `webgl-spoofing.patch` | `UNMASKED_VENDOR_WEBGL` |
| `setWebGLRenderer(renderer)` | `webgl-spoofing.patch` | `UNMASKED_RENDERER_WEBGL` |
| `setWebGLConfig(json)` | `webgl-spoofing.patch` | The GPU's limits, extensions and shader precisions: a JSON object of the `webGl:*` and `webGl2:*` config keys, which replaces the launch's for the context (`{}`: the host's) |
| `setFontList(fonts)` | `font-list-spoofing.patch` | Which fonts exist (comma-separated, case-insensitive) |
| `setSpeechVoices(voices)` | `speech-voices-spoofing.patch` | `speechSynthesis.getVoices()` (one name per line, or a JSON `{"speechd": grid}` for a Linux identity) |

Supporting patches, with no setter of their own:

| Patch | Provides |
|---|---|
| `anti-font-fingerprinting.patch` | The context id on each font group |
| `cross-process-storage.patch` | `RoverfoxStorageManager`, the per-context store, with the IPC that makes a value set in one process readable in every other, and the guard and removal every setter uses |
| `per-context-consistency.patch` | What follows from a context's own values: `navigator.appVersion` derived from its user agent (windows and workers), that user agent on worker and service worker requests, which have no browsing context to carry Playwright's override, and a per-context locale ("de-DE") expanded to the list a Firefox set to it reports ("de-DE, de") in `Accept-Language` and `navigator.languages`. A list ("de, en-US, en") is kept as given: its first entry is the locale of `Intl` in every realm and of ICU, and the app locale is negotiated from the whole list. That locale is also stored per context, for what has no browsing context to carry it (service workers, worker scripts, shared and service worker requests), and becomes the default locale of the context's content processes, which isolated worlds, worklets and form widgets read. The parent also makes it those processes' app locale, the language of Firefox's own strings (`validationMessage`, XML parse errors, form controls): it sends them that locale's chrome and app locales, at launch or when the context's locale arrives, and keeps its shared string bundles, which are in the launch's language, from them |

There is no canvas pixel noise, no audio noise and no glyph-spacing noise: each
produces output no real machine does ([`ci/tribal-rules.yml`](../ci/tribal-rules.yml)). A
browser launched with `canvas_noise=True` returns random canvas readback, as
`privacy.resistFingerprinting` does, for every context.

## Using the setters

Call them from `addInitScript`, which runs before page scripts on every new
page, frame and navigation. The `typeof` guards keep the script harmless on a
build without the patches.

```javascript
import { firefox } from "playwright-core";

const browser = await firefox.launch({ executablePath: "/path/to/camoufox-bin" });
const context = await browser.newContext();
await context.addInitScript((v) => {
  const w = window;
  if (typeof w.setTimezone === "function") w.setTimezone(v.timezone);
  if (typeof w.setScreenDimensions === "function") w.setScreenDimensions(v.width, v.height);
  if (typeof w.setNavigatorPlatform === "function") w.setNavigatorPlatform(v.platform);
  if (typeof w.setWebRTCIPv4 === "function") w.setWebRTCIPv4(v.webrtcIp);
}, {
  timezone: "America/New_York",
  width: 1920,
  height: 1080,
  platform: "Win32",
  webrtcIp: "203.0.113.1",
});
const page = await context.newPage();
await page.goto("https://example.com");
await browser.close();
```

Values set this way must still describe one plausible machine. The launchers'
`draw_context_identity()` (`fingerprints.py`) draws them together and
`render_context_identity()` builds this script and the context options; prefer
them to hand-picked values.

## Architecture

### Storage

All setters share `RoverfoxStorageManager`, a mutex-protected key-value store
keyed by `userContextId` (each Playwright context is a Firefox container with
its own id).

| Step | Write path |
|---|---|
| 1 | The setter resolves `userContextId` from the window's `BrowsingContext`. |
| 2 | The value goes into the in-process cache. |
| 3 | It is also written as a pref with the `roverfox.s.` prefix (every type serialized as a string). |
| 4 | In a content process, it is sent to the parent with sync IPC (`SendRoverfoxStoragePut`). |
| 5 | Navigator, screen, timezone and WebGL also store it under id 0, for workers that cannot resolve their context. Fonts, voices and WebRTC do not. |

| Tier | Read path |
|---|---|
| 1 | The in-process cache |
| 2 | Firefox prefs, which Firefox syncs to every content process (main thread only) |

Off the main thread (workers, HarfBuzz, the compositor) only tier 1 is read;
the main thread keeps it a mirror of every `roverfox.s.` pref. There is no
read from the parent: a put reaches the parent synchronously, and the pref
update it sends each content process is queued ahead of any later document
load there, so a document never needs it. Asking the parent cost the first
read of each unset key 16-54 ms, which a page can time.

Getters a page can call in a loop (navigator, screen, timezone, WebGL vendor
and renderer) read through `GetUint`, `GetBool` and `GetString`
taking a prefix literal and the id (`"nav_hwc_", id`). Each thread memoizes
those answers, keyed by prefix and id, until any write in the process bumps a
generation counter, so a repeat read builds no key and takes no lock and costs
what the stock getter does.

### Cross-process storage

`cross-process-storage.patch` adds a sync message to `PContent.ipdl`,
`RoverfoxStoragePut`. The parent accepts only pref names starting with
`roverfox.s.`. Put is synchronous so the value is in the
parent before any worker process starts. The patch also adds `roverfox.s.` to
`sDynamicPrefOverrideList` in `Preferences.cpp`, because Firefox otherwise
strips dynamically created string prefs from content processes.

Files: `dom/base/RoverfoxStorageManager.cpp/h`, `ContentParent.cpp/h`,
`PContent.ipdl`, `ipc/ipdl/sync-messages.ini`, `modules/libpref/Preferences.cpp`.

### Setter guard and removal

Every setter uses the same three `RoverfoxStorageManager` helpers:

| Helper | Used by | Does |
|---|---|---|
| `IsSetterOffered` | The setter's WebIDL `Func=` guard | False once the window is sealed or the context has used the setter |
| `MarkSetterUsed` | The setter, or its manager's `Set*` | Records the use in the shared store, so later documents of the context, in any process, are never offered it |
| `RemoveSetter` | The setter, after it runs | Deletes the name from the calling global |

### Context resolution and lookup order

Windows resolve the id from `BrowsingContext`, which exists before the
DocShell or Document attributes are populated:

```cpp
if (BrowsingContext* bc = win->GetBrowsingContext()) {
  userContextId = bc->OriginAttributesRef().mUserContextId;
}
```

Workers use `WorkerPrivate::GetOriginAttributes()`. A spoofed getter checks the
per-context value first, then `CAMOU_CONFIG` through `MaskConfig`, then the
real value.

### Prefs that make it work

[`browser/settings/camoufox.cfg`](../browser/settings/camoufox.cfg):

| Pref | Why |
|---|---|
| `fission.autostart = true` | Disabled Fission is detectable; cross-process storage makes per-context values work with it |
| `fission.webContentIsolationStrategy = 0` | Cross-site iframes stay in their parent's process. Set by Juggler when a driver is attached; otherwise Firefox's default |

`dom.ipc.processCount` and `dom.ipc.processPrelaunch.enabled` are not overridden: a prelaunched process takes its context's values like any other (measured 2026-10-26, 3 contexts x 3 rounds).

## Patch details

| Patch | Hooks | Notes |
|---|---|---|
| `timezone-spoofing.patch` | SpiderMonkey `DateTimeInfo` per realm (`JS::SetRealmTimeZoneOverride`), `nsGlobalWindowOuter::SetNewDocument`, `WorkerPrivate::GetOrCreateGlobalScope` | The only patch inside SpiderMonkey. Re-applied on navigation and in dedicated, shared and service workers; also sets a process-wide override. Invalid IDs throw `TypeError`. `document.lastModified` and XSLT `date:date-time()` format local time in C++, so they take the zone's offset for that instant from ICU (`TimezoneManager::ExplodeLocalTime`) instead of the host C runtime; a zone ICU cannot load crashes the content process with `timezone_invalid`. |
| `screen-spoofing.patch` | `nsScreen::GetRect`, `nsDeviceContext`, `nsMediaFeatures.cpp` | CSS `device-width` and `color` agree with `screen.*`. |
| `navigator-spoofing.patch` | `Navigator::GetPlatform`, `GetOscpu`, `HardwareConcurrency`, `GetUserAgent`, `GetAppVersion` (a context's appVersion comes from its user agent, through `per-context-consistency.patch`); the `WorkerNavigator` versions of platform, cores, UA and appVersion | Falls back to `navigator.*` in `CAMOU_CONFIG`. |
| `webrtc-ip-spoofing.patch` | `SanitizeSDPForIPLeak`, `CandidateReady`, candidate `.address`/`.relatedAddress`, `getStats()`, `UpdateDefaultCandidate`, `NrSocketBase::CreateSocket` | Forces `default_address_only` while spoofing; loopback, link-local and private addresses are left alone. UDP candidate ports come from the ephemeral range of the identity's OS (`MaskConfig::SpoofedEphemeralPorts()`), so a Windows identity on Linux never shows a Linux port. |
| `webgl-spoofing.patch` | `ClientWebGLContext::GetParameter`, `GetShaderPrecisionFormat`, `IsSupported`, `GetSupportedExtensions` | Per context: vendor, renderer, and the parameters, extensions and shader precisions of that GPU, else `CAMOU_CONFIG`'s. Works from `OffscreenCanvas` in workers. |
| `font-list-spoofing.patch` | `gfxPlatformFontList::MaskedFontListBlocks`, which `FindAndAddFamiliesLocked`, `GlobalFontFallback` and `local()` sources consult | A context's list replaces the launch `fonts` list for its documents; it does not narrow it. Chrome documents and contexts without a list keep the launch list. A thread-local context id, set by an RAII guard in `FontFaceSet::Check/Load`, `gfxFontGroup::EnsureFontList` and `gfxFontGroup::FindFontForChar`, avoids changing ~50 signatures; a `local()` source with none set (a direct `FontFace` load) takes the font set's document's context. A fallback lookup under a context's list is not cached process-wide. The list is in the shared store, so it holds in every content process. An `OffscreenCanvas` in a worker takes the worker's context (`anti-font-fingerprinting.patch`); other worker lookups are not filtered. |
| `speech-voices-spoofing.patch` | `SpeechSynthesis::GetVoices` | Shows the registered voices the context lists, in its order: a speech-dispatcher grid's in the order stock registers it (`SpeechVoicesManager::SpeechdVoicesInOrder`). The launcher registers the launch's voices and, as `voices:pool` and `voices:pool:speechd` (each Ubuntu release's grid), every voice a context's draw can take (`voice-spoofing.patch`); a page outside such a context sees only the launch's. |

Global-only patches (no setter) read `CAMOU_CONFIG` at startup:

| Patch | Config keys | Effect |
|---|---|---|
| `geolocation-spoofing.patch` | `geolocation:latitude`, `geolocation:longitude`, `geolocation:accuracy` | Returns these coordinates and grants the permission. Per context, use Playwright's `geolocation` option. A position given without an accuracy, here or per context, reports the width of its coordinates' last decimal place in metres, as no device reports 0. |
| `locale-spoofing.patch` | `locale:*`, `navigator.language` | `navigator.language`, `Accept-Language`, `Intl`, the OS locale. Per context, use Playwright's `locale` (`per-context-consistency.patch`). |
| `force-default-pointer.patch` | `navigator.maxTouchPoints` | CSS `pointer` reports a fine pointer on desktop. |

Every patch that reads `CAMOU_CONFIG` is listed in
[`browser/patches/patch-dependencies.md`](../browser/patches/patch-dependencies.md).

## Build notes

| Topic | Rule |
|---|---|
| `SOURCES` vs `UNIFIED_SOURCES` | Manager `.cpp` files go in `SOURCES`, because unified builds that include `RoverfoxStorageManager.h` hit `mozilla::dom::mozilla::dom::`. `RoverfoxStorageManager.cpp` and `TimezoneManager.cpp` compile unified. |
| `EXPORTS` | Each patch adds its own `EXPORTS.mozilla.dom += [...]` next to its `SOURCES`, to avoid conflicts in the sorted list. |
| WebIDL | Each setter has its own `partial interface Window` block. |

## Where the launcher's values come from

`NewBrowser` puts one identity in `CAMOU_CONFIG`; `NewContext` builds a
per-context init script. fpgen draws both by default.
`fingerprint_preset=True` (or `preset=` for `NewContext`) opts into recorded
real-device presets instead:

| Bundle | Firefox | Presets (macOS / Windows / Linux) |
|---|---|---|
| `fingerprint-presets-v150.json` | 149 and newer (`PRESETS_V150_MIN_FF`) | 285 (58 / 168 / 59) |
| `fingerprint-presets.json` | older | 113 (25 / 71 / 17) |

The User-Agent's version is rewritten to the running browser's.

| Value | Source |
|---|---|
| UA, platform, cores, oscpu | fpgen or the preset; UA version set to the browser's |
| Screen, color depth | fpgen or the preset |
| WebGL | The preset's GPU, or one fpgen recorded for Firefox on that OS, weighted by its share and checked against the machine (`coherence.gpu_fits_machine()`); `webgl_for_gpu()` adds its parameters, extensions and shader precisions |
| Fonts | `_generate_random_font_subset()`: one OS-version base plus measured additions ([FONTS.md](FONTS.md)); never from presets |
| Voices | `draw_voice_config()`, from `voice-manifests.json`, seeded by the identity and drawn for the locale; never from presets. A Linux identity's voices come from the same Ubuntu release as its fonts, sent as a `voices:speechd` grid (languages x variants) that `MaskConfig::ExpandSpeechdGrid` expands: ~14000 voice objects do not fit in the environment. macOS uses the list measured on macOS 27 with its system voice default; Windows its OneCore packs. `voices:pool` holds every voice of the manifests for the OSes a context may claim, and `voices:pool:speechd` every Ubuntu release's grid |
| Timezone | The preset, or `timezone` in `CAMOU_CONFIG` (from geoip); with a proxy, `NewContext` takes the exit IP's |
| Locale | Playwright's `locale`; with a proxy, a new identity draws one for the exit IP's country, as geoip does at launch, and a stored one keeps its own. A tag ("de-DE") also gives the languages a Firefox set to it reports ("de-DE, de"); a list ("de, en-US, en") is the languages as given, and its first entry the locale of `Intl` and Firefox's own strings |
| WebRTC IP | `NewContext`'s `webrtc_ip` or the proxy's exit IP, to the IPv4 or IPv6 setter; an invalid address raises `InvalidIP` |
| Geolocation | The `geolocation` argument, via Playwright; with a proxy, the exit IP's position |

## Changing identity without a restart

A new context is the unit of identity: `NewContext()` gives it another user
agent, OS, GPU, screen, window, locale, timezone, position, WebRTC IP, fonts and
voices on a running browser, and every scope of its pages (iframes, dedicated,
shared and service workers, the isolated world) and every request agrees
(`context-identity-swap.py`). A page reads what a browser launched with that
identity reports (`context-relaunch-parity.py`). The identity is drawn as a
launch draws one, from the same fpgen model and pools. Playwright's own
`new_context()` draws nothing, and its pages report the launch's identity. An existing context keeps the identity it was
created with: the setters are offered once, so a page cannot change it, and its
cookies, storage, cache and open pages would tie the old identity to the new one.

### A context identity

What `NewContext` puts in a context is one JSON object, the same in both
launchers:

```json
{"salt": "8027429394483719053", "config": {"navigator.userAgent": "...", "fonts": ["..."], "...": "..."}}
```

`config` holds the per-context keys of the table below, and the device's other launch keys (below). `salt`
is the 64-bit value every seeded draw of the identity keys from (fonts, voices,
the GPU and its WebGL tables), together with the user agent, platform, screen
and cores (`identity_seed()`). `draw_context_identity()` makes one and
`render_context_identity()` turns one into the init script and context
options, so a stored identity renders to the same script on every replay, with
only the user agent's Firefox version following the running browser.

Changing a stored identity (`overrides`, `locale`, `timezone`, ...) keeps every
value except the changed ones and what is drawn from them
(`_forget_derived()`): another user agent, platform or screen is another
machine, whose appVersion, oscpu, fonts, voices and GPU are drawn again from the
same salt; another `webGl:vendor`/`webGl:renderer` brings that GPU's recorded
tables; another locale draws the voices again. The result then goes through
`coherence.apply()` as a launch draw does. Keys every context of a browser
shares raise instead of being silently ignored, as do a user agent and a
platform of two OSes, a value of another type than the one it replaces, and a
stored identity on a browser with other cores (or, on a phone launch, another
pixel ratio). Besides the context's values, `config` keeps the rest of that
device's launch config (its avail area, encodings), so launching with it
reports the same values.

A browser from `firefox.connect()` has no launch config to say what it shares.
`NewContext` asks it once (`MACHINE_PROBE`): the cores, the pixel ratio, the
OS, the GPU, and whether its canvas is covered, read as two readbacks of one
drawing that differ. An uncovered browser binds its contexts to its OS and GPU,
as a launch without `canvas_noise` does.

### Every launch key, per context

How each config key a launch draw sets reaches a context. Checked on
v159.0-beta.43 by opening contexts of each OS on one browser and reading the
values in the page.

| Key | Mechanism |
|---|---|
| `navigator.userAgent`, `platform`, `oscpu`, `appVersion` | Setter. `headers.User-Agent` follows from Playwright's `userAgent`, which the launcher sets to the same string |
| `navigator.hardwareConcurrency` | Setter, held to the browser's cores (above) |
| `navigator.language`, `languages`, `headers.Accept-Language`, `locale:*` | Playwright's `locale` (`per-context-consistency.patch`). `Intl` in the page and in workers takes the context's locale |
| `navigator.maxTouchPoints`, the `pointer`/`hover` media features | Playwright's `hasTouch` and `isMobile`, which the launcher sets for a phone identity |
| `screen.width`, `height`, `colorDepth`, `pixelDepth` | Setters; `pixelDepth` reports `colorDepth` |
| `screen.availWidth`, `availHeight` | Derived by Firefox from the context's screen, for a desktop context. A phone context on a desktop launch reports its window's height instead (below) |
| `window.screenX`, `screenY` | Setter |
| `window.outerWidth`, `outerHeight`, `innerWidth`, `innerHeight` | Playwright's `viewport`: the launcher sets the inner size to the outer size less the browser chrome, and the outer size follows |
| `window.devicePixelRatio` | Playwright's `deviceScaleFactor`, set when the identity records a ratio (a preset, a phone, an override, or a draw on a browser that renders at one). Pages render at it, not only report it. A launch that sets `layout.css.devPixelsPerPx` (a phone's ratio, or a desktop's display scale) renders every page at it, so a drawn context claims it, and a phone context must |
| `mobile` (meta viewport, phone layout) | Playwright's `isMobile`, for an Android user agent (`PageTarget._usesRDM`) |
| `timezone` | Setter |
| `geolocation:*` | Playwright's `geolocation`, with the permission granted |
| `webrtc:ipv4`, `webrtc:ipv6` | Setters |
| `webGl:*`, `webGl2:*` | Setters (`setWebGLVendor`, `setWebGLRenderer`, `setWebGLConfig`) |
| `fonts` | Setter |
| `voices`, `voices:speechd` | Setter, choosing among the launch's `voices:pool` and `voices:pool:speechd` |
| `mediaDevices:*` | Launch only (below) |
| `AudioContext:*` | Launch only: the output device's rate, latency and channels, which the machine has one of |
| `navigator.doNotTrack`, `globalPrivacyControl`, `headers.Accept-Encoding` | Launch only: browser settings, not draws |
| `window.history.length` | Not spoofed: a new context has a real history of 1 |
| `canvas:seed`, `audio:seed`, `fonts:spacing_seed`, `canvas:aaOffset`, `canvas:aaCapOffset`, `battery:*` | Removed and inert (`properties.json`): nothing reads them, so two launches that differ only in them present the same device |

A phone context on a browser launched as a desktop renders at the context's
`deviceScaleFactor`, but reports `screen.availHeight` and `window.outerHeight`
from the window rather than the identity's values. A phone identity belongs on a
phone launch (`os="android"`), where every value matches.

### What contexts of one browser share

Each context is a Firefox container (`userContextId`), and origin attributes
keep its cookies, storage, HTTP cache, service workers and connections apart
from every other context's. With Fission, a site in one context gets a content
process of its own, since the process key includes the container. What every
context shares is the browser itself: the build, the prefs, the parent and GPU
processes, the fonts installed for the launch's OS, and the launch-only keys
above. Two contexts of one browser therefore read as two people on one machine,
not as two machines. Caches that warm with use and are kept per process rather
than per context, such as the GPU process's shader cache and the system font
list, could in principle be timed from one context to learn what another
loaded; that has not been measured. `performance.timeOrigin` is the document's
own navigation start, and no API reports how long the process has run.

A few values stay the launch's for every context:

| Value | Why |
|---|---|
| Media devices (`mediaDevices:*`) | Enumerated once per process by the media backend, with no context to ask |
| Whether WebGL2 exists (`webgl.enable-webgl2`) | A browser-wide pref; recorded GPUs nearly all have it |
| `Accept-Encoding`, `navigator.doNotTrack`, `globalPrivacyControl` | Launch settings, not identity draws |
| `navigator.hardwareConcurrency` | A page can time parallel workers to count the cores the browser runs on (`fix_hardware_concurrency`) |
| A phone launch's device | The whole browser renders at its pixel ratio (`layout.css.devPixelsPerPx`): text measured at another device's was a mismatch |

## Known limitations

These patches control what APIs report. They cannot change how the host OS
renders, so some signals still show the real OS:

| Signal | Why |
|---|---|
| Text rendering | Core Text, DirectWrite and FreeType rasterize the same font differently, which shows in canvas hashes |
| GPU rasterization | Canvas and WebGL output carry the host GPU driver's rasterization |
| System colors | `Highlight`, `HighlightText` and `AccentColor` follow the launch's OS (docs/HOST-PARITY.md), not each context's; a macOS identity's `AccentColor` is Gecko's default rather than macOS's `controlAccentColor` |
| Shader precision behaviour | Actual precision follows the real driver even when the reported formats are spoofed |
| Fonts of another OS | A context's font list only chooses among the fonts the process can reach. On Linux that is the fontconfig written at launch for the launch identity's OS, so a context whose list names another OS's fonts cannot render them, and the missing names fall back like an absent font |

Run each identity on the OS it claims. The per-context patches make each
context a different person on the same OS, not a different OS. Where that is
not possible, launch with `canvas_noise=True`: canvas and WebGL readback then
return random data, which covers the two rasterization rows above. A browser
launched without it gives its contexts the host's OS and GPU, and `NewContext`
raises for another OS or GPU.

The settings that make a Windows identity on another host behave as Windows
([HOST-PARITY.md](HOST-PARITY.md): CRT math, keyboard, behaviour prefs,
scrollbars) are prefs and launch config, not per-context setters. They follow
the OS the browser was launched with: every context on a browser launched as
Windows gets them, and no context on a browser launched as another OS does.
`NewContext` does not refuse the mix, since a launch without `os` draws its OS
and the refusal would depend on the draw.
