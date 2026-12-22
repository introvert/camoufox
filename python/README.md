<div align="center">

# camoufox (Python)

#### The Python launcher for the Camoufox anti-detect browser.

</div>

`camoufox` drives the Camoufox browser through Playwright. On every launch it
draws a complete device identity from [fpgen](https://github.com/scrapfly/fingerprint-generator),
a model of real-world traffic, checks that the parts agree with each other, and
hands it to the browser, which spoofs it in C++. With a proxy and `geoip=True`
it also matches timezone, locale, geolocation and the WebRTC IP to the proxy's
exit IP.

The TypeScript package ([`typescript/`](https://github.com/daijro/camoufox/tree/main/typescript)) is a port of this one
with the same options. Notes for AI coding agents are in
[`AGENTS.md`](https://github.com/daijro/camoufox/blob/main/AGENTS.md#using-camoufox).

## Install

```bash
pip install -U "camoufox[geoip]"
camoufox fetch
```

| Requirement | Value |
|---|---|
| Python | 3.11 or newer |
| Playwright | below 1.63 (installed as a dependency) |
| `geoip` extra | needed for `geoip=`; downloads the [GeoIP All-in-One](https://github.com/daijro/geoip-all-in-one) database, refreshed once it is a week old |

`camoufox fetch` installs the browser build this release is paired with, and
fpgen's model, pinned by sha256. Without it, the first launch downloads both.
It reads the build's release with one GitHub API call and exits non-zero
when it installs nothing. On a shared CI runner, set `GITHUB_TOKEN` to raise
GitHub's API rate limit.
Run `fetch` as the user that owns the Python environment if the browser will
run as someone else, for example while building a Docker image.
`camoufox remove` deletes everything that was downloaded.

## Usage

Camoufox returns ordinary Playwright objects, so existing Playwright code works
once the launch is changed.

### Sync and async

```python
from camoufox.sync_api import Camoufox

with Camoufox(headless=True) as browser:
    page = browser.new_page()
    page.goto("https://example.com")
```

```python
import asyncio
from camoufox.async_api import AsyncCamoufox

async def main():
    async with AsyncCamoufox(headless=True) as browser:
        page = await browser.new_page()
        await page.goto("https://example.com")

asyncio.run(main())
```

### Proxy with a matching location

```python
from camoufox.sync_api import Camoufox

with Camoufox(
    proxy={"server": "http://proxy.example.com:8080", "username": "user", "password": "pass"},
    geoip=True,
) as browser:
    page = browser.new_page()
    page.goto("https://example.com")
```

`geoip=True` looks up the exit IP through the proxy, then sets timezone,
locale, geolocation and the WebRTC IP from it. Pass an IP string instead to
skip the lookup.

Without a proxy, sites can reach this machine over IPv6. IPv6 stays on when the
machine's IPv6 address geolocates where the IPv4 identity does. Otherwise, the
browser behaves as on an IPv4-only network, and a `LeakWarning` says why.

### Persistent profile

```python
from camoufox.sync_api import Camoufox

with Camoufox(persistent_context=True, user_data_dir="profiles/alice") as context:
    page = context.new_page()
    page.goto("https://example.com")
```

With `persistent_context=True` the context manager yields a `BrowserContext`,
not a `Browser`.

### One browser, many identities

`NewContext()` gives each context its own identity (navigator, screen, WebGL,
fonts, voices, timezone, WebRTC IP), applied through
`add_init_script` before any page script runs.
Each call draws a new identity the way a launch does, from the same fpgen model
and font and voice pools, and a page in the context reads what a browser
launched with that identity reports. Playwright's own `browser.new_context()` draws
nothing: its pages report the launch's identity, so all such contexts are one
device.

```python
from camoufox.sync_api import Camoufox, NewContext

with Camoufox(headless=True, canvas_noise=True) as browser:
    alice = NewContext(browser, os="windows")
    bob = NewContext(
        browser,
        os="macos",
        proxy={"server": "http://proxy.example.com:8080", "username": "user", "password": "pass"},
    )
    alice.new_page().goto("https://example.com")
    bob.new_page().goto("https://example.com")
```

| `NewContext` argument | Effect |
|---|---|
| `identity` | A stored identity to open the context as, from `NewIdentity()` or an earlier context's `camoufox_identity` ([below](#storing-and-changing-an-identity)). Without it, a new identity is drawn. |
| `overrides` | Config keys to set in the identity; the rest is drawn to agree with them ([below](#storing-and-changing-an-identity)). |
| `preset` | Use this fingerprint preset dict instead of an fpgen draw. |
| `os` | `"windows"`, `"macos"`, `"linux"` or `"android"` for the drawn identity. On a browser without canvas noise, the host's OS, and anything else raises `ValueError`; `"android"` draws from the Linux pools, so a Linux host can render it. `"android"` also opens the context with `is_mobile` and `has_touch` ([Firefox for Android](#firefox-for-android)). |
| `ff_version` | Firefox major version claimed in the User-Agent. Defaults to the browser's own. |
| `webrtc_ip` | IPv4 or IPv6 address WebRTC reports. |
| `proxy` | Per-context proxy, in Playwright's format. The context is placed where the proxy exits: `webrtc_ip`, `timezone_id`, `locale` and `geolocation` each default to the exit IP's, looked up through the proxy unless all four are given, and `InvalidIP` is raised if the lookup fails. |
| `geolocation` | `{"latitude": ..., "longitude": ...}`; also grants the `geolocation` permission. |
| `locale` | Playwright's: a tag (`"de-DE"`, reported as `de-DE, de`) or a language list (`"de, en-US, en"`) whose first entry is the locale. The context's speech voices are drawn for it. Part of the identity. |
| `timezone_id` | Playwright's, an IANA timezone. Part of the identity. |
| anything else | Passed to Playwright's `new_context()`, overriding the generated value. `storage_state` restores cookies and storage saved with `context.storage_state()`. |

`AsyncNewContext()` is the async twin.

#### Storing and changing an identity

An identity is plain JSON: a `salt` and the `config` it put in the context.
`context.camoufox_identity` holds the one a context was opened as, and
`NewIdentity()` draws one, or changes one, without opening a context. Opening a
context with a stored identity gives its pages the same values again, on this
browser or a later one on the same machine, so a returning visitor is the same device. Save the
storage with it to keep the visitor's cookies too:

```python
import json
from camoufox.sync_api import Camoufox, NewContext, NewIdentity

with Camoufox(headless=True) as browser:
    context = NewContext(browser, locale="fr-FR", timezone_id="Europe/Paris")
    context.new_page().goto("https://example.com")
    saved = {"identity": context.camoufox_identity, "storage": context.storage_state()}
    json.dump(saved, open("visitor.json", "w"))

with Camoufox(headless=True) as browser:
    saved = json.load(open("visitor.json"))
    context = NewContext(browser, saved["identity"], storage_state=saved["storage"])
```

Passing a stored identity with other arguments changes only what they set and
what is drawn from it; every other value is kept:

| Change | Also drawn again |
|---|---|
| `locale` | The speech voices, for the new language |
| `timezone_id`, `geolocation`, `webrtc_ip` | Nothing |
| `proxy` | The timezone, geolocation and WebRTC IP follow the exit; the stored locale is kept |
| `overrides` of the user agent, platform or screen | Another machine: `appVersion`, `oscpu`, the fonts, voices and GPU, from the identity's own salt, so the same change always draws the same values |
| `overrides` of `webGl:vendor` and `webGl:renderer` | That GPU's recorded WebGL tables |

```python
german = NewIdentity(browser, saved["identity"], locale="de-DE")
tokyo = NewContext(browser, saved["identity"], timezone_id="Asia/Tokyo")
```

`overrides` takes the keys in `camoufox.fingerprints.CONTEXT_IDENTITY_KEYS`
and the `webGl:` and `webGl2:` keys, and prints a `LeakWarning`
(`i_know_what_im_doing=True` silences it): a value no real device reports is
still a fingerprint. It raises `ValueError` for:

- a key every context of a browser shares (below);
- a user agent and a platform of two OSes: override both;
- a value of another type than the one it replaces;
- a stored identity on a browser whose cores, or phone pixel ratio, differ from
  the ones it was drawn with, since a page measures the browser's.

The identity's `config` holds what the context sets, and the rest of the launch
config of the same device, so a launch with it reports the same values. Editing
it by hand skips the redraw; use `overrides`.

What the browser has one of, every context of it shares: the cores a page can
measure (`navigator.hardwareConcurrency`), and the pixel ratio the whole
browser renders at: on a phone launch (`os="android"`) the device, and headless or on
a virtual display the drawn desktop's display scale (a MacBook's 2).
The media devices, `Accept-Encoding`, `navigator.doNotTrack` and
`globalPrivacyControl` are launch settings too. A browser from
`firefox.connect()` that the launcher did not start is asked for its cores, pixel
ratio, OS and GPU once, by a page in a throwaway context.

Canvas noise belongs to the browser, not the context (see
[The canvas on another OS](#the-canvas-on-another-os)). On a browser without it,
every context claims the host's OS and GPU too, since its canvas renders there.
Contexts with other OSes, like the ones above, need `canvas_noise=True`.

The browser's own OS also decides some things for all its contexts. A browser
launched as Windows on a Linux or macOS host (`os="windows"`, or drawn so)
computes `Math` as the Windows CRT does and uses Windows' keyboard shortcuts
(on a Linux host; on macOS only the editor caret style), middle-click and
scrollbars ([docs/HOST-PARITY.md](../docs/HOST-PARITY.md)).
Those are browser settings, so a macOS context on it has them too, and a
Windows context on a browser launched as another OS has the host's. `NewContext`
does not refuse the mix. Pass `os` at launch for the OS whose behaviour matters,
or use one browser per OS.

### The canvas on another OS

A page can draw a canvas or a WebGL scene and read the pixels back. Those pixels
come from the real OS, driver and GPU, whatever the identity claims.

- **On the host's OS**, the launcher starts the browser once, unspoofed and with
  the same display, reads the GPU Firefox reports, and the identity claims it.
  The pixels then agree with the identity. A host that renders in software (no
  working GPU driver, as on most servers) claims its software renderer, such as
  `llvmpipe` on Linux. Firefox reads the name and the pixels from one GL context,
  so a machine with a broken driver reports the software renderer too, and a GPU
  name over software pixels never happens on a real machine.
- **On another OS, or with another GPU** (`webgl_config`, a preset's GPU, or a
  host GPU fpgen never recorded), the pixels would show the real one. Camoufox
  then turns on the canvas protection of `privacy.resistFingerprinting`, and
  only that:
  canvas and WebGL readback return random data, as in LibreWolf, Tor Browser
  and Mullvad Browser. Stock Firefox does not do this, so the launch prints a
  `LeakWarning`; the browser reads as a privacy-hardened Firefox rather than a
  stock one.

`canvas_noise=True` turns the protection on for any OS, `canvas_noise=False`
never.

WebGPU follows the same rule. `navigator.gpu` exists only where Firefox on the
claimed device has it (Windows and Apple Silicon Macs), and the adapter is the
host's only when the identity claims the host's GPU. Otherwise
`requestAdapter()` returns `null`, as Firefox does for a blocked or software GPU.

### Headless modes

| `headless=` | What runs | Notes |
|---|---|---|
| `False` (default) | A normal window | Needs a display. |
| `True` | Firefox headless | Camoufox patches the headless tells it knows about. |
| `"virtual"` | A headed browser on a private Xvfb display | Linux only, needs `Xvfb` and `setpriv` (util-linux). Handled by `Camoufox`, `AsyncCamoufox`, `NewBrowser` and `launch_server`. The display is 1x1 unless `CAMOUFOX_VIRTUAL_DISPLAY_SIZE` (e.g. `1920x1080x24`) says otherwise. Xvfb has no GPU: canvas and WebGL render in software. |
| `"virtual-gpu"` | A headed browser on a private, headless Xorg server bound to one GPU | Linux only, needs Xorg and the card's driver. Canvas and WebGL render on the card. Handled like `"virtual"`. See [The GPU display](#the-gpu-display). |

#### The GPU display

```python
from camoufox.sync_api import Camoufox

with Camoufox(headless="virtual-gpu", gpu="0000:01:00.0", os="linux") as browser:
    page = browser.new_page()
```

- **The card is named, never guessed.** `gpu=` (or `CAMOUFOX_GPU`) takes a PCI
  address, which is the stable choice, or an index in PCI address order, a
  render or card node (`renderD128`, `/dev/dri/card1`), `vendor:device` ids
  (`10de:2c02`) or a vendor name (`nvidia`). With several GPUs and no selector
  the launch raises `AmbiguousGpuSelection`; `GpuNotFound` and `NoGpuFound`
  mean what they say. `python -m camoufox gpu-xorg-config` lists the GPUs when
  the choice is ambiguous.
- **Without root, set the machine up once per card.** Xorg then runs through
  the setuid `Xorg.wrap`, which takes a config only from `/etc/X11` and needs
  `allowed_users=anybody` and `needs_root_rights=yes` in
  `/etc/X11/Xwrapper.config`. Stock Debian and Ubuntu ship
  `allowed_users=console`, which refuses a launch from ssh, systemd or a
  container. One command installs Xorg and the wrapper (with `apt-get`;
  elsewhere it says what to install), sets those two lines and installs the
  card's config. It is safe to run again:
  ```bash
  python -m camoufox gpu-setup 0000:01:00.0 | sudo sh
  ```
  A launch that fails for want of any of this ends its error with that
  command. The settings let any local user start a root X server.
  `gpu-xorg-config` prints just the card's config. As root, nothing is
  installed: a temporary config is used instead.
- **It leaves your desktop alone.** The server drives no monitor, shares the
  current VT and exits when the browser closes. If the active VT changes while
  it starts, the launch switches back, stops the server and raises
  `GpuVtTakeover`.
- **The launch checks the browser renders on the card.** A page draws WebGL
  and the launch waits up to 30 s (`CAMOUFOX_GPU_WAIT_S`) for the kernel to
  account GPU work to the browser. If it never does, the browser is closed and
  `GpuSoftwareFallback` is raised; `require_gpu=False` warns instead. There is
  no fallback to Xvfb.
- **The identity claims that card.** On the host's OS the identity claims the
  GPU Firefox reports, read on this display, so it is the card's and not the
  desktop's (see [The canvas on another OS](#the-canvas-on-another-os)).
- The browser gets `DISPLAY` and the X11 backend, and nothing that chooses a
  GL driver. These prefs default on, and `firefox_user_prefs` wins:
  `gfx.webrender.all`, `layers.acceleration.force-enabled`,
  `gfx.x11-egl.enabled`, `gfx.canvas.accelerated` and
  `gfx.canvas.accelerated.force-enabled`.

Every error here is a `VirtualDisplayError`.

Every page is its own window, and headed windows stack, so all but the newest
page's window are covered. Camoufox keeps covered windows rendering, as headless
does, so nothing that waits for a frame (`mouse.wheel`, for one) hangs on them.
With many animated pages open that is several times the CPU of rendering only
the top one. `firefox_user_prefs={"camoufox.windows.forceActive": False}` lets covered
windows throttle as stock Firefox does,
and a frame-waiting call on one can then hang.

#### Sound on a server

A Linux machine with no sound server gives the browser no output device, and
`AudioContext` then reports `destination.maxChannelCount` 0, which no desktop
or phone does. The launch warns about it. A PulseAudio or PipeWire null sink is
enough for the browser to report a device's values (2 channels, 48000 Hz here):

```bash
pulseaudio --daemonize=yes --exit-idle-time=-1 -n \
  --load=module-native-protocol-unix --load="module-null-sink rate=48000"
```

### Remote server

Run Camoufox in one process and connect from any language Playwright supports:

```python
from camoufox.server import launch_server

launch_server(headless=True, geoip=True, port=1234, ws_path="camoufox")
```

It prints the websocket endpoint. Connect with
`playwright.firefox.connect("ws://localhost:1234/camoufox")`. A persistent
context cannot be served.

### Your own Playwright instance

`NewBrowser()` launches on a Playwright instance you already have, and
`launch_options()` returns the keyword arguments for
`playwright.firefox.launch()`:

```python
from playwright.sync_api import sync_playwright
from camoufox import NewBrowser, launch_options

with sync_playwright() as playwright:
    browser = NewBrowser(playwright, os="linux", headless=True)
    browser.close()

    browser = playwright.firefox.launch(**launch_options(os="linux", headless=True))
    browser.close()
```

Prefer `NewBrowser()`: it also defaults new pages to `no_viewport` when the
window size is spoofed, and to the host's own color scheme and motion settings.
It also allows the first launch five minutes instead of Playwright's 30 seconds,
because that launch builds fontconfig's cache of the bundled fonts. A `timeout`
you pass is kept.

## Launch options

`Camoufox`, `AsyncCamoufox`, `NewBrowser`, `AsyncNewBrowser`, `launch_server`
and `launch_options` all take these keyword arguments. Any other keyword is
passed to Playwright's `firefox.launch()` (or `launch_persistent_context()`).

| Option | Type | Default | Effect |
|---|---|---|---|
| `os` | `str` or `list[str]` | fpgen's real-world mix | `"windows"`, `"macos"`, `"linux"`, `"android"`, or a list to pick from. See [Firefox for Android](#firefox-for-android). |
| `headless` | `bool`, `"virtual"` or `"virtual-gpu"` | `False` | See [Headless modes](#headless-modes). |
| `gpu` | `str` or `int` | `CAMOUFOX_GPU`, or the only GPU | The card for `headless="virtual-gpu"`. See [The GPU display](#the-gpu-display). Not taken by `launch_options`. |
| `require_gpu` | `bool` | `True` | With `headless="virtual-gpu"`, fail the launch when the browser does not render on the card; `False` warns. Not taken by `launch_options`. |
| `proxy` | `dict` | none | Playwright proxy: `server`, `username`, `password`, `bypass`. A `socks5://` proxy can have a username and password too (RFC 1929), which Playwright alone refuses; the same holds for `NewContext()` and `new_context()`. |
| `geoip` | `bool` or `str` | none | `True` finds the public IP (through `proxy` if set); a string uses that IP. Sets timezone, locale, geolocation and the WebRTC IP. Without a proxy, also decides whether IPv6 stays on. Needs the `geoip` extra. |
| `geoip_db` | `str` | the `camoufox set --geoip` choice | GeoIP database name, e.g. `"GeoIP AIO by daijro"`. |
| `locale` | `str` or `list[str]` | from `geoip`, else the drawn identity's | Locale(s), e.g. `"en-US"` or `["fr-FR", "en-US"]`. The first is used for `Intl`. |
| `humanize` | `bool \| dict` | off | Driver-side human input. The browser has none of its own: each Playwright input call is one event. `True` runs `myuri()` on every channel. A dict picks `myuri()`, `myuri(part=fn)` or `raw()` from `camoufox.humanize` per channel (`mouse`, `keyboard`, `scroll`; an omitted one is `myuri()`), plus an integer `seed` in [0, 2\*\*32) for its stream and myuri's `settings` (speeds, mistakes, pauses; [Human input](../README.md#human-input)). |
| `screen` | `camoufox.fingerprints.Screen` | the real display when headed | Bounds the generated screen: `Screen(max_width=1920, max_height=1080)`. |
| `window` | `(int, int)` | generated | Fixed outer window size. |
| `fonts` | `list[str]` | none | Extra font families on top of the OS's own. |
| `custom_fonts_only` | `bool` | `False` | Use only `fonts`, not the OS fonts. Warns: the font set no longer matches the OS. |
| `addons` | `list[str]` | none | Paths to extracted Firefox addons (folders with a `manifest.json`). |
| `exclude_addons` | `list[DefaultAddons]` | none | Default addons to leave out, e.g. `[DefaultAddons.UBO]`. |
| `block_images` | `bool` | `False` | Block image loading. Warns: some WAFs detect it. |
| `block_webrtc` | `bool` | `False` | Disable WebRTC entirely. |
| `block_webgl` | `bool` | `False` | Disable WebGL. Warns: many WAFs check for it. |
| `webgl_config` | `(vendor, renderer)` | `CAMOUFOX_WEBGL_CONFIG`, else drawn | Use one GPU fpgen has recorded for Firefox on `os` (see `camoufox.webgl.firefox_gpus`); any other pair raises `ValueError`, except on a phone ([Firefox for Android](#firefox-for-android)). Warns for a discrete GPU behind a screen too small for one, and for a software renderer. Needs `os`. The `CAMOUFOX_WEBGL_CONFIG` environment variable (`"Vendor\|Renderer"`) sets a default for every launch; a preset's or the config's own GPU wins over it. |
| `cpu` | `{'arch': 'x86' or 'arm', 'manufacturer': str}` | follows the GPU and cores, else x86 drawn | The CPU the identity computes as: canvas, Web Audio, Opus, relaxed-SIMD wasm and NaN signs differ between x86-64 and ARM64, and canvas and Opus between Intel and AMD. A manufacturer alone implies its arch. Per OS: macos x86 `intel`, arm `apple`; windows x86 `intel`/`amd`, arm `qualcomm`; linux x86 `intel`/`amd`, arm `apple`, `qualcomm`, `broadcom`, `nvidia`, `ampere`, `rockchip`, `mediatek`, `amlogic`, `allwinner`. A pair no machine on the OS has, or one the GPU contradicts, raises `ValueError`; without `os`, the OS is drawn among those with a recorded GPU for the CPU. By default an Apple GPU is Apple ARM, an Intel iGPU or Intel Mac Intel, a Radeon iGPU AMD, and 10, 14, 18, 22 or 28 logical cores Intel; otherwise x86, 81% Intel. ARM64 is emulated on an x86-64 host, and Intel or AMD x86-64 on an ARM64 host. |
| `canvas_noise` | `bool` | on for another OS or GPU | Random canvas and WebGL readback, as in LibreWolf. Warns. See [The canvas on another OS](#the-canvas-on-another-os). |
| `disable_coop` | `bool` | `False` | Turn off Cross-Origin-Opener-Policy so elements in cross-origin iframes (such as the Turnstile checkbox) can be clicked. Warns. |
| `main_world_eval` | `bool` | `False` | Allow `page.evaluate("mw:...")` and `mw:` init scripts to run in the page's own world. |
| `allow_addon_new_tab` | `bool` | `False` | Let addons open tabs. |
| `enable_cache` | `bool` | `False` | Keep Firefox's page and request caches. Uses more memory. |
| `pin_cpu_cores` | `bool` | `False` | Linux and Windows: pin the browser to as many cores as `navigator.hardwareConcurrency` claims, so a page timing parallel workers measures the same number. Costs CPU and serializes concurrent launches. |
| `fingerprint` | fpgen fingerprint `dict` | drawn | Use this fpgen fingerprint instead of drawing one. Warns. |
| `fingerprint_preset` | `bool` or `dict` | `None` | Opt into a recorded real-device preset instead of fpgen: `True` picks a random bundled one, a dict uses that one. |
| `ff_version` | `int` | the browser's own | Firefox version to claim. Warns: a mismatch with the engine is detectable. |
| `config` | `dict` | none | Raw Camoufox properties ([`properties.json`](https://github.com/daijro/camoufox/blob/main/browser/settings/properties.json)). Overrides the generated identity; manual identity keys warn. A value you set is always used; one no real machine with the rest of the identity reports prints a `LeakWarning` naming it, which `i_know_what_im_doing` does not silence. |
| `firefox_user_prefs` | `dict` | none | Extra Firefox prefs. |
| `args` | `list[str]` | none | Extra browser command-line arguments. |
| `env` | `dict` | a copy of the environment | Environment variables for the browser. |
| `executable_path` | `str` or `Path` | the installed build | Use this binary. `CAMOUFOX_EXECUTABLE_PATH` sets it too. Raises with `browser`. |
| `browser` | `str` | the paired build | Launch another installed build: `"official/beta.20"`, `"beta.20"` or `"134.0.2-beta.20"`. Never downloads; warns like `camoufox set`. |
| `virtual_display` | `str` | none | Use an existing X display, e.g. `":99"`. |
| `i_know_what_im_doing` | `bool` | `False` | Silence the leak warnings above. |
| `debug` | `bool` | `False` | Print the config sent to the browser. |

`NewBrowser` and `AsyncNewBrowser` also take `persistent_context` and
`from_options` (a dict from `launch_options()` to use as is).

### The PDF viewer

`config={"pdfViewerEnabled": False}` claims a Firefox without a PDF viewer:
`navigator.pdfViewerEnabled`, `navigator.plugins` and `navigator.mimeTypes`
move together, and the launcher sets `pdfjs.disabled` so PDFs download instead
of rendering inline. `navigator.plugins` (a bool) moves the plugin and MIME
lists alone, with a warning, since no real Firefox splits them.

### Firefox for Android

`os="android"` draws a Firefox for Android phone instead of a desktop:

```python
from camoufox.sync_api import Camoufox

with Camoufox(os="android", headless=True) as browser:
    page = browser.new_page()
    page.goto("https://example.com")
```

A mobile user agent on its own only changes what the server sends; the page's
scripts then ask the browser, which answers like a desktop. Mobile mode (the
`mobile` config key, set for `os="android"` or any Android user agent) makes
the browser answer like the phone:

- `(pointer: coarse)` and `(hover: none)`, touch events with Android's legacy
  touch APIs, and `navigator.maxTouchPoints` of 5
- `<meta name="viewport">` is obeyed, and a page without one, or wider than the
  screen, is zoomed out to fit. Playwright's clicks and viewport screenshots
  follow the zoom; `config={"mobile:zoom": False}` turns zooming off
- `window.orientation`, `onorientationchange` and a portrait `screen.orientation`
- a window exactly as wide as the phone's screen, `window.open()` opening a
  tab of that size, and new pages opened with `has_touch`, so `page.tap()` and
  `page.touchscreen` work
- overlay scrollbars, Android's API surface (`navigator.share` present,
  WebCodecs and Web MIDI absent, ...), the phone's default microphone and its
  front and back cameras, and the phone's device pixel ratio when headless or
  on a virtual display

A user agent passed in `config` picks the OS the rest of the identity is drawn
for, so `config={"navigator.userAgent": <a Firefox for Android UA>}` alone draws
a phone, with `navigator.appVersion` taken from that user agent. An `os` that
names a different OS is overridden, with a `LeakWarning`.

fpgen records no Firefox for Android, so the phone (screen, window, device
pixel ratio, user agent, platform) is drawn from `android-devices.json`, a
handful of real devices recorded by BrowserForge. Fonts are Android's (Roboto,
the Noto families, Noto Color Emoji) as far as the bundle has them, with
Firefox for Android's default fonts and a Roboto `system-ui`. The WebGL vendor
and renderer are a recorded phone's (Adreno, Mali or PowerVR, by their share in
BrowserForge's records), so the canvas is covered as for any GPU not the host's
(`canvas_noise=False` keeps it stock). Speech voices come from the Linux pool
and the rest of WebGL is the host's, with a `LeakWarning`: fpgen records no
phone voices or GPUs. `webgl_config=("Qualcomm", "Adreno (TM) 540, or similar")`
names another phone GPU; one outside `android-devices.json` gets a warning.

`NewContext(browser, os="android")` gives one phone context in a desktop
browser, through Playwright's `is_mobile` and `has_touch`. `is_mobile` on any
other context is ignored, with a warning. Every field a Firefox for Android
check can read, and how to set each one:
[docs/android-persona-fields.md](https://github.com/introvert/camoufox/blob/main/docs/android-persona-fields.md).

## CLI

`camoufox <command>`, or `python -m camoufox <command>`.

| Command | Options | What it does |
|---|---|---|
| `fetch [VERSION]` | | Install the paired build (or, after `set`, the latest in the chosen channel), or `VERSION` without making it active. A named or paired build is read from its own release; anything else syncs first. Exits non-zero when nothing is installed. |
| `sync` | `--spoof-os auto\|mac\|win\|lin`, `--spoof-arch auto\|x86_64\|i686\|arm64` | Refresh the list of available builds from every repository. |
| `set [SPECIFIER]` | `--geoip`, `--release` | Pin a build (`official/stable/134.0.2-beta.20`) or follow a channel (`official/stable`). No specifier opens a picker. `--geoip` picks the GeoIP database instead; `--release` goes back to the paired build. |
| `active` | | Print the active build. A build that is chosen but not downloaded is marked `(not fetched)`. |
| `list [installed\|all]` | `--path` | List installed builds, or every available one, as a tree. |
| `remove [VERSION]` | `--select`, `-y/--yes` | Remove one build, pick one interactively, or (with no argument) the whole data directory. |
| `version` | | Package versions (Camoufox, fpgen, Playwright), the active build and whether it is the latest in its channel, the GeoIP database, and storage paths and sizes. |
| `path` | | Print the data directory (`~/.cache/camoufox` on Linux). |
| `test [URL]` | `--executable-path PATH` | Open a headed browser with the Playwright inspector. |
| `server` | | Start a Playwright server with default options and print its websocket endpoint. |
| `gpu-setup [GPU]` | | Print the root script that sets this machine up for `headless="virtual-gpu"` on the card `GPU` names (or `CAMOUFOX_GPU`). Run it with `\| sudo sh`. |
| `gpu-xorg-config [GPU]` | | Print the Xorg config `headless="virtual-gpu"` needs for the card `GPU` names (or `CAMOUFOX_GPU`). |

`set` and `fetch` read builds from these repositories (`repos.yml`):

| Name | Repository |
|---|---|
| Official | `introvert/camoufox` |
| CoryKing | `coryking/camoufox` |
| JWriter20 | `JWriter20/camoufox` |

https://github.com/user-attachments/assets/992b1830-6b21-4024-9165-728854df1473

### Which browser build is used

Each release of this package is paired with the one browser build it was built
and tested with. `camoufox fetch` installs that build and every launch uses it,
even when other builds are installed and even when the paired build is a
prerelease. A launch with the paired build missing downloads it first, so
upgrading the package never runs a browser it was not tested with.

`camoufox set` overrides the pairing. The choice is kept, and each launch warns
that the build differs from the paired one. `camoufox set --release` goes back.
The `browser` launch option overrides it for one launch, the same way: the named
build must already be installed, and nothing is downloaded.

Every browser release declares the interface it speaks, and the package refuses
one it cannot drive: `sync` leaves it out, `fetch` refuses it, and a launch
fails, each saying which package upgrade is needed. Once a sync has seen such a
build, every launch warns that the package needs upgrading.

A development checkout (installed from the repository, not from PyPI) is
paired with nothing and follows its channel, `official/stable` by default.

## Development

From the repository root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r ci/requirements.txt -e 'python[geoip]'
.venv/bin/python python/scripts/pin-fpgen-model.py
.venv/bin/python -m ci.run_pythonlib
```

`ci.run_pythonlib` runs `python/tests/`, the same job CI runs. Which suite covers
which change is in [`AGENTS.md`](https://github.com/daijro/camoufox/blob/main/AGENTS.md#testing).

## Licence

MIT ([`LICENSE`](https://github.com/daijro/camoufox/blob/main/python/LICENSE)). The browser itself is MPL-2.0.
