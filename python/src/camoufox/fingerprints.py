import hashlib
import json
import math
import os
import re
import secrets
import unicodedata
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from random import Random, choice, choices, randrange
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

import orjson

from camoufox._warnings import WARNINGS_DATA, FallbackWarning, LeakWarning, _warn_from_caller
from camoufox import coherence
from camoufox.coherence import BROWSER_CHROME_HEIGHT, hardware_cpu, intel_mac_cores, is_mobile_config
from camoufox.ip import valid_ipv4, validate_ip
from camoufox.pkgman import LAUNCHER_CONSTANTS, load_yaml

# Load the fpgen mapping file
FPGEN_DATA = load_yaml('fpgen.yml')

# Camoufox's OS names, and the short keys the bundled data files use.
OS_KEYS = {'macos': 'mac', 'windows': 'win', 'linux': 'lin'}
OS_NAMES = {key: name for name, key in OS_KEYS.items()}
# The pools each OS draws its voices and GPU from. Firefox for Android takes
# the Linux ones: fpgen records no phone voices or GPUs. Its fonts are the fixed
# Android set (ANDROID_FONTS), rendered from the Linux bundle.
POOL_KEYS = {**OS_KEYS, 'android': 'lin'}


def platform_to_os(platform: str) -> str:
    """The OS a navigator.platform value presents, as a Camoufox OS name."""
    if platform == 'Win32':
        return 'windows'
    if 'Linux' in platform or 'linux' in platform:
        return 'linux'
    return 'macos'


def oscpu_for_platform(platform: str) -> Optional[str]:
    """The navigator.oscpu Firefox reports beside a navigator.platform value."""
    if platform == 'MacIntel':
        return 'Intel Mac OS X 10.15'
    return {'windows': 'Windows NT 10.0; Win64; x64', 'linux': 'Linux x86_64'}.get(platform_to_os(platform))


# fpgen's OS names, from Camoufox's.
_FPGEN_OS = {'lin': 'Linux', 'linux': 'Linux', 'mac': 'macOS', 'macos': 'macOS',
             'win': 'Windows', 'windows': 'Windows'}

# fpgen unpacks ~7 MB of model data on first use, so the generator is built on
# demand rather than at import: `import camoufox` must stay cheap for callers
# who never generate a fingerprint (they passed their own, or a preset).
_FP_GENERATOR = None


def _generator():
    global _FP_GENERATOR
    if _FP_GENERATOR is None:
        from .fpgen_model import load_fpgen

        _FP_GENERATOR = load_fpgen().Generator()
    return _FP_GENERATOR


@dataclass
class Screen:
    """A bound on the screen a generated fingerprint may claim: the generated
    screen must fit inside the given fields."""

    min_width: Optional[int] = None
    max_width: Optional[int] = None
    min_height: Optional[int] = None
    max_height: Optional[int] = None

    def as_conditions(self) -> Dict[str, Any]:
        """The bound, as fpgen conditions.

        fpgen takes a predicate per field and rejects a value the predicate
        refuses, so a range is a closure rather than a list of allowed values.
        """
        conditions: Dict[str, Any] = {}
        lo_w, hi_w = self.min_width, self.max_width
        lo_h, hi_h = self.min_height, self.max_height
        if lo_w is not None or hi_w is not None:
            conditions['screen.width'] = lambda w: (
                isinstance(w, int) and (lo_w is None or w >= lo_w) and (hi_w is None or w <= hi_w)
            )
        if lo_h is not None or hi_h is not None:
            conditions['screen.height'] = lambda h: (
                isinstance(h, int) and (lo_h is None or h >= lo_h) and (hi_h is None or h <= hi_h)
            )
        return conditions

# Bundled real fingerprint presets
PRESETS_FILE = Path(__file__).parent / 'fingerprint-presets.json'
PRESETS_V150_FILE = Path(__file__).parent / 'fingerprint-presets-v150.json'
# Firefox major version at which the v150 preset bundle becomes preferred.
PRESETS_V150_MIN_FF = 149
_PRESETS_CACHE: Dict[Path, Dict] = {}

# CreepJS OS marker fonts used for OS detection, always added back after the
# draw. Every name must be in fonts.json for its OS (browser/scripts/verify-fonts.py
# checks): a marker the bundle cannot render would be a reverse leak. On Linux
# the first three are also the families browser/bundle/fontconfig/linux/fonts.conf
# resolves sans-serif / serif / monospace to, so an identity without them would
# have no face behind any CSS generic; Arimo / Cousine / Tinos stay because a
# real Ubuntu answers "present" for them via its metric aliases.
_MACOS_MARKER_FONTS: List[str] = LAUNCHER_CONSTANTS['markerFonts']['mac']
_LINUX_MARKER_FONTS: List[str] = LAUNCHER_CONSTANTS['markerFonts']['lin']
_WINDOWS_MARKER_FONTS: List[str] = LAUNCHER_CONSTANTS['markerFonts']['win']


def _ensure_marker_fonts(fonts: List[str], markers: List[str]) -> None:
    """Add any missing marker fonts to the font list (in-place)."""
    existing = set(fonts)
    for m in markers:
        if m not in existing:
            fonts.append(m)


# OS font lists loaded from fonts.json
_OS_FONTS_CACHE: Optional[Dict[str, List[str]]] = None

def _load_os_fonts() -> Dict[str, List[str]]:
    """Load the full OS font lists from fonts.json."""
    global _OS_FONTS_CACHE
    if _OS_FONTS_CACHE is not None:
        return _OS_FONTS_CACHE
    fonts_path = os.path.join(os.path.dirname(__file__), 'fonts.json')
    with open(fonts_path, 'rb') as f:
        import orjson
        _OS_FONTS_CACHE = orjson.loads(f.read())
    return _OS_FONTS_CACHE


# Each OS's base font set: every family a stock install ships, intersected with
# the bundle, so it is always reported in full and never subsetted. Regenerate
# essential-fonts.json with fonts.json (`browser/scripts/gen-fonts-json.py
# --print-bases`). It holds the alias names fonts.conf rewrites only where
# every base of the OS carries them: on Windows the GDI-substitution and Light /
# Semilight names, on Linux the metric aliases whose target every base has.
with open(os.path.join(os.path.dirname(__file__), 'essential-fonts.json'), 'rb') as _f:
    _ESSENTIAL = json.loads(_f.read())
_ESSENTIAL_FONTS_WINDOWS: List[str] = _ESSENTIAL['win']
_ESSENTIAL_FONTS_MACOS: List[str] = _ESSENTIAL['mac']
_ESSENTIAL_FONTS_LINUX: List[str] = _ESSENTIAL['lin']

# Fonts only a Windows 11 base has (verified on a stock Windows 11, build
# 26200.9457). Every drawn Windows identity is Windows 11 and has them; the rest
# of the identity (overlay scrollbars in utils.launch_options) must agree.
WINDOWS_11_MARKER_FONTS = frozenset(LAUNCHER_CONSTANTS['windows11MarkerFonts'])


def drop_audio_seed(config: Dict[str, Any]) -> None:
    """
    audio:seed is gone: the browser renders audio as stock Firefox does. A
    caller's seed is dropped with a warning rather than sent to a browser that
    would noise with it (a released one) or ignore it (this one).
    """
    if 'audio:seed' in config:
        del config['audio:seed']
        _warn_from_caller(WARNINGS_DATA['audio_seed_removed'], FutureWarning)


def identity_salt(pinned: Any = None) -> int:
    """The entropy that makes identity_seed() belong to ONE identity.

    The presented values identity_seed() hashes are shared by many unrelated
    launches, so unsalted, every install would draw its fonts, voices, GPU,
    media devices and noise seeds from the same short list.

    Pass whatever the caller pinned the identity with -- an fpgen fingerprint,
    a preset dict, the caller's own config -- to get a salt that
    is stable across launches of that identity (daijro/camoufox#442, #765);
    pass nothing for a fresh identity, which gets a random salt.
    """
    if pinned is None:
        return secrets.randbits(64)
    if is_dataclass(pinned) and not isinstance(pinned, type):
        pinned = asdict(pinned)
    import orjson

    blob = orjson.dumps(pinned, option=orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS, default=str)
    return int.from_bytes(hashlib.sha256(blob).digest()[:8], 'big')


# The browser's version in a UA: "rv:158.0" and "Firefox/158.0".
_UA_VERSION = re.compile(r'(rv:|Firefox/)[0-9][0-9.]*')


def versionless_ua(user_agent: str) -> str:
    """The UA with the browser's version taken out, for identity_seed().

    Launching a saved identity on a newer browser rewrites its UA to the new
    engine version and changes nothing else about the machine. Hashing the
    version moved the seed with every Firefox release, so a pinned identity
    drew other fonts, voices, a different GPU and other media devices after
    each browser upgrade -- the change #442/#765 guard against within one
    version. The OS tokens stay: they tell identities apart.
    """
    return _UA_VERSION.sub(r'\1', user_agent)


def identity_seed(config: Dict[str, Any], salt: int = 0) -> int:
    """A seed for the per-identity draws (fonts, voices, GPU, media devices,
    noise seeds): a pure function of the presented identity and its salt.

    Two launches that present the same identity must present the same font and
    voice lists: a page that keeps cookies across launches and sees the font
    set or the voice list change under an otherwise identical device reads it
    as a spoofed browser (daijro/camoufox#442, #765, #378). The presented
    values alone are far too common to tell identities apart, so callers mix in
    identity_salt() (see there).
    """
    import zlib
    parts = [
        versionless_ua(str(config.get('navigator.userAgent', ''))),
        str(config.get('navigator.platform', '')),
        str(config.get('screen.width', '')),
        str(config.get('screen.height', '')),
        str(config.get('navigator.hardwareConcurrency', '')),
        # not the GPU: it is sampled after the font draw in launch_options
        str(salt),
    ]
    return zlib.crc32('|'.join(parts).encode('utf-8')) & 0xFFFFFFFF


def _rng(seed: Optional[int]) -> Random:
    """Seeded generator for a draw, or the module-level one when unseeded."""
    return Random(seed) if seed is not None else Random()


_FONT_GROUPS_CACHE: Optional[Dict[str, List[Dict[str, Any]]]] = None


def _load_font_groups() -> Dict[str, List[Dict[str, Any]]]:
    """The addition units per OS (font-groups.json, generated from the manifest
    by browser/scripts/gen-font-groups.py). Each entry is

        {"id", "kind", "prob", "fonts", ["requiresLocale"], ["sizes"]}

    and carries its OWN real-world probability, because that is what makes a
    drawn machine plausible: Office is on ~60% of Windows boxes and the
    Pan-European supplemental pack on ~2.8%, and a draw that treated them alike
    would put a font nobody has on a third of its identities."""
    global _FONT_GROUPS_CACHE
    if _FONT_GROUPS_CACHE is None:
        path = os.path.join(os.path.dirname(__file__), 'font-groups.json')
        try:
            with open(path, 'rb') as f:
                _FONT_GROUPS_CACHE = json.loads(f.read())
        except (OSError, ValueError) as e:
            FallbackWarning.warn(
                'Reading font-groups.json', 'an OS-version base with no font additions', e
            )
            _FONT_GROUPS_CACHE = {}
    return _FONT_GROUPS_CACHE


_FONT_BASES_CACHE: Optional[Dict[str, List[Dict[str, Any]]]] = None


def _load_font_bases() -> Dict[str, List[Dict[str, Any]]]:
    """The OS-VERSION bases per OS (font-bases.json, same generator).

    One machine runs one OS version and has that version's whole default font
    set, so a base is drawn entire, by weight, and never subsetted. Windows 11's
    base happens to be Windows 10's plus a few families, but macOS 26's is not a
    superset of Sonoma's -- Apple renamed Kefa to "Kefa III", added PingFang MO
    and respelled several Noto families (measured on macOS 26.6.2, build 25G83)
    -- so they are alternatives, not a core plus extras."""
    global _FONT_BASES_CACHE
    if _FONT_BASES_CACHE is None:
        path = os.path.join(os.path.dirname(__file__), 'font-bases.json')
        try:
            with open(path, 'rb') as f:
                _FONT_BASES_CACHE = json.loads(f.read())
        except (OSError, ValueError) as e:
            FallbackWarning.warn(
                'Reading font-bases.json', 'only the always-present core fonts as its OS base', e
            )
            _FONT_BASES_CACHE = {}
    return _FONT_BASES_CACHE


def _pick_release(os_key: str, rng: Any) -> Optional[Dict[str, Any]]:
    """Draw the OS version a machine runs (a font-bases.json entry) by its
    real-world weight. It is the identity's first draw, so the font list and
    the voice list -- both drawn from the same seed -- land on the same
    version."""
    bases = _load_font_bases().get(os_key) or []
    if not bases:
        return None
    roll = rng.random()
    cumulative = 0.0
    for base in bases:
        cumulative += base.get('weight', 0.0)
        if roll < cumulative:
            return base
    return bases[-1]


def _draw_units(os_key: str, rng: Any, exclude: Set[str],
                locale: Optional[str] = None) -> List[str]:
    """The additions this machine has, each unit judged on its own probability.

    A "bundle" unit is all-or-nothing: the software either installed its fonts
    or it did not. An "alacarte" unit is a category people install piecemeal, so
    it first has to be present at all and then contributes `sizes` of its
    members -- which is what stops a draw from reporting all 32 web fonts or
    none, neither of which is what a real machine looks like.
    """
    out: List[str] = []
    for unit in _load_font_groups().get(os_key, []):
        required = unit.get('requiresLocale')
        if required and not (locale or '').lower().startswith(required.lower()):
            # e.g. the Traditional-Chinese supplemental pack is on ~90% of zh-TW
            # machines and essentially no others; claiming it on an en-US
            # identity is the kind of mismatch a WAF checks for.
            continue
        if rng.random() >= unit.get('prob', 0.0):
            continue
        members = [f for f in unit['fonts'] if f not in exclude]
        if not members:
            continue
        if unit['kind'] == 'alacarte':
            sizes = unit.get('sizes') or [{'n': len(members), 'w': 1.0}]
            roll = rng.random() * sum(s['w'] for s in sizes)
            cumulative = 0.0
            count = sizes[-1]['n']
            for size in sizes:
                cumulative += size['w']
                if roll < cumulative:
                    count = size['n']
                    break
            count = max(1, min(count, len(members)))
            members = rng.sample(members, count)
        out.extend(members)
    return out


def _host_has_variant_fonts(target_os: str) -> bool:
    """Whether the host itself ships the OS-version font variant (native identities only)."""
    if target_os != 'windows':
        return False
    import os
    fonts_dir = os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts')
    # SegUIVar.ttf is Segoe UI Variable, present on every Windows 11 install and on no Windows 10.
    return os.path.exists(os.path.join(fonts_dir, 'SegUIVar.ttf'))


def _generate_random_font_subset(
    target_os: str,
    seed: Optional[int] = None,
    native: bool = False,
    locale: Optional[str] = None,
) -> List[str]:
    """
    Generate the font list of one plausible machine of the given OS.

    A real machine is one OS-version base plus whatever software the owner
    installed, so that is how this draws: one base by weight, in full and never
    subsetted, then each addition unit independently at its own measured
    probability (font-groups.json). The marker fonts are ensured last.

    `locale` gates the units a manifest marks `requiresLocale` -- the
    Traditional-Chinese supplemental pack is on ~90% of zh-TW machines and
    almost no others, so claiming it on an en-US identity is a mismatch a WAF
    can check.

    `native`: the identity is the host's own OS (macOS / Windows), where the
    browser uses the real system fonts and not the bundle. Only the OS base
    is claimed then: an "addition" the host does not have would be listed but
    fall back when measured, which a page can see (measured 2026-09-14 on a
    stock Mac mini: Fira Code / Lato claimed, rendered as Menlo).
    """
    rng = _rng(seed)
    os_fonts_data = _load_os_fonts()
    os_key = OS_KEYS.get(target_os, 'mac')
    full_list = os_fonts_data.get(os_key, os_fonts_data.get('mac', []))

    if target_os == 'windows':
        essential = set(_ESSENTIAL_FONTS_WINDOWS)
        markers = _WINDOWS_MARKER_FONTS
    elif target_os == 'linux':
        essential = set(_ESSENTIAL_FONTS_LINUX)
        markers = _LINUX_MARKER_FONTS
    else:
        essential = set(_ESSENTIAL_FONTS_MACOS)
        markers = _MACOS_MARKER_FONTS

    if native:
        result = [f for f in full_list if f in essential]
        result.extend(sorted(f for f in essential if f not in set(full_list)))
        # A native identity may run on a Windows 10 host, which cannot render
        # the Windows 11 families the base carries.
        if target_os == 'windows' and not _host_has_variant_fonts(target_os):
            result = [f for f in result if f not in WINDOWS_11_MARKER_FONTS]
        return result

    # One machine runs one OS version, and has that version's default font set
    # in full -- so the base is drawn whole, by weight, and never subsetted.
    release = _pick_release(os_key, rng)
    base = list(release['fonts']) if release else []
    if not base:
        # No generated base data: fall back to the always-present core so a
        # draw is still coherent rather than empty.
        base = [f for f in full_list if f in essential]
    result = list(base)
    chosen = set(result)

    # _ESSENTIAL_FONTS_* is the guaranteed floor underneath whichever base was
    # drawn. It adds the alias names every base of the OS carries but no base
    # lists as a family (the Linux metric aliases): they have no file of their
    # own, and they render for every identity, so every identity reports them.
    for font in full_list:
        if font in essential and font not in chosen:
            result.append(font)
            chosen.add(font)

    # Everything else is an addition, and each unit is judged on its own
    # real-world probability rather than by a flat sample: Office lands on ~60%
    # of Windows machines, the Pan-European pack on ~2.8%, msttcorefonts on
    # ~13.9% of Linux ones (all measured against the fpgen corpus). Units are
    # atomic, so a draw never produces a partial group -- a partial group is a
    # synthetic artifact no real machine shows (sundial "co-shipped families
    # not split").
    for font in _draw_units(os_key, rng, exclude=chosen, locale=locale):
        if font not in chosen:
            result.append(font)
            chosen.add(font)

    # Ensure marker fonts are present
    _ensure_marker_fonts(result, markers)

    return result


# Real Firefox speechSynthesis URI prefixes per backend.
#   macOS NSSpeechSynthesizer -> "urn:moz-tts:osx:<dotted-slug>"
#   Windows SAPI              -> "urn:moz-tts:sapi:<dotted-slug>"
#   Linux speech-dispatcher   -> "urn:moz-tts:speechd:<escaped-name>?<lang>"
#   (the browser builds the Linux URIs itself from `voices:speechd`)
_VOICE_URI_PREFIX = {
    'mac': 'urn:moz-tts:osx:',
    'win': 'urn:moz-tts:sapi:',
    'lin': 'urn:moz-tts:speechd:',
}


def _voice_uri_slug(name: str) -> str:
    """Stable dotted slug for mac/win URIs (shape-plausible, not catalog-exact)."""
    return re.sub(r'^\.|\.$', '', re.sub(r'[^a-z0-9]+', '.', name.lower()))


def _voice_uri(os_key: str, name: str, lang: str) -> str:
    """Build a voiceUri matching what real Firefox emits for the OS backend."""
    if os_key == 'lin':
        # Firefox's SpeechDispatcherService.cpp builds:
        #   "urn:moz-tts:speechd:" + NS_EscapeURL(name, OnlyNonASCII|Spaces) + "?" + lang
        # i.e. spaces -> %20 and non-ASCII bytes -> %XX, ASCII punctuation intact.
        escaped = []
        for ch in name:
            if ch == ' ':
                escaped.append('%20')
            elif ord(ch) <= 0x7F:
                escaped.append(ch)
            else:
                escaped.append(''.join(f'%{b:02X}' for b in ch.encode('utf-8')))
        return f"{_VOICE_URI_PREFIX['lin']}{''.join(escaped)}?{lang}"
    if os_key == 'win':
        # SapiService.cpp: "urn:moz-tts:sapi:" + name + "?" + lang, verbatim
        # (measured 2026-09-14 on a stock Windows 11: spaces and parentheses
        # unescaped, e.g. "...sapi:Microsoft David - English (United States)?en-US").
        return f"{_VOICE_URI_PREFIX['win']}{name}?{lang}"
    if os_key == 'mac':
        # OSXSpeechSynthesizerService: "urn:moz-tts:osx:" + AVSpeechSynthesisVoice
        # identifier. Catalogue captured from a stock macOS (voice-uris.json);
        # voices outside it follow Apple's identifier families.
        uri = _load_voice_uris().get('mac', {}).get(f'{name}|{lang}')
        if uri:
            return uri
        ascii_name = re.sub(r'[^A-Za-z0-9]', '', unicodedata.normalize('NFKD', name))
        if name in _MAC_NOVELTY_VOICES:
            # e.g. com.apple.speech.synthesis.voice.Albert / .Fred / .Victoria
            # (capitalised as the voice name; multi-word names are joined)
            return f"{_VOICE_URI_PREFIX['mac']}com.apple.speech.synthesis.voice.{ascii_name}"
        if name in _MAC_ELOQUENCE_VOICES:
            return f"{_VOICE_URI_PREFIX['mac']}com.apple.eloquence.{lang}.{ascii_name}"
        return f"{_VOICE_URI_PREFIX['mac']}com.apple.voice.compact.{lang}.{ascii_name}"
    return f"{_VOICE_URI_PREFIX.get(os_key, '')}{_voice_uri_slug(name)}"


# MacinTalk voices (the novelty voices, and Alex, which is not one but shares
# their identifier family), and the Eloquence voices.
_MAC_NOVELTY_VOICES = frozenset(LAUNCHER_CONSTANTS['macNoveltyVoices'])
_MAC_ELOQUENCE_VOICES = frozenset(LAUNCHER_CONSTANTS['macEloquenceVoices'])
_VOICE_URIS_CACHE: Optional[Dict[str, Dict[str, str]]] = None


def _load_voice_uris() -> Dict[str, Dict[str, str]]:
    """Real voiceURI per "Name|lang" as a stock browser reports it (voice-uris.json)."""
    global _VOICE_URIS_CACHE
    if _VOICE_URIS_CACHE is None:
        path = os.path.join(os.path.dirname(__file__), 'voice-uris.json')
        try:
            with open(path, 'rb') as f:
                _VOICE_URIS_CACHE = json.loads(f.read())
        except OSError:
            _VOICE_URIS_CACHE = {}
    return _VOICE_URIS_CACHE


def _load_voice_manifests() -> Dict[str, Any]:
    """The per-OS installed-voice model (voice-manifests.json): a base the OS
    always ships, Windows language packs keyed by display locale, and additions
    drawn as atomic bundles / a-la-carte voices / whole language packs."""
    global _VOICE_MANIFESTS_CACHE
    if _VOICE_MANIFESTS_CACHE is None:
        path = os.path.join(os.path.dirname(__file__), 'voice-manifests.json')
        with open(path, 'rb') as f:
            _VOICE_MANIFESTS_CACHE = json.loads(f.read())
    return _VOICE_MANIFESTS_CACHE


_VOICE_MANIFESTS_CACHE: Optional[Dict[str, Any]] = None


def _split_voice_entry(entry: str) -> Tuple[str, str, str]:
    name, lang, vtype = entry.rsplit(':', 2)
    return name, lang, vtype


def _weighted_pick(rng: Random, items: List[Dict[str, Any]], wkey: str = 'w') -> Dict[str, Any]:
    total = sum(float(i.get(wkey, 0)) for i in items)
    r = rng.random() * total
    for i in items:
        r -= float(i.get(wkey, 0))
        if r <= 0:
            return i
    return items[-1]


def _weighted_sample(rng: Random, items: List[Any], k: int, weight) -> List[Any]:
    pool = list(items)
    out: List[Any] = []
    while pool and len(out) < k:
        total = sum(weight(x) for x in pool)
        r = rng.random() * total
        for x in pool:
            r -= weight(x)
            if r <= 0:
                out.append(x)
                pool.remove(x)
                break
        else:
            out.append(pool.pop())
    return out


def _resolve_display_pack(packs: Dict[str, Any], fallback: str, locale: Optional[str]) -> str:
    if locale:
        if locale in packs:
            return locale
        lang = locale.split('-')[0].lower()
        for key in packs:
            if key.split('-')[0].lower() == lang:
                return key
    return fallback if fallback in packs else next(iter(packs))


def _speechd_grid(seed: Optional[int]) -> Dict[str, Any]:
    """The speech-dispatcher voice grid of the Ubuntu release the identity runs
    (voice-manifests.json, measured per release): its espeak-ng languages and
    the variants each comes in."""
    release = _pick_release('lin', _rng(seed))
    releases = _load_voice_manifests()['lin']['releases']
    return releases[release['id']]['speechd'] if release else next(iter(releases.values()))['speechd']


def _speechd_voices(grid: Dict[str, Any]) -> List[Tuple[str, str]]:
    """(name, lang) per voice in speech-dispatcher's order: each language alone,
    then with every variant ("Afrikaans", "Afrikaans+Adam", ...). The browser
    expands `voices:speechd` the same way (MaskConfig::MSpeechdVoices)."""
    return [
        (name if variant is None else f'{name}+{variant}', lang)
        for name, lang in grid['languages']
        for variant in [None, *grid['variants']]
    ]


def draw_voice_config(
    target_os: str, locale: Optional[str] = None, seed: Optional[int] = None) -> Dict[str, Any]:
    """The identity's voices as the config keys the browser reads: `voices`
    on macOS and Windows, `voices:speechd` on Linux, whose ~15000 voices only
    fit in the environment as their language x variant grid."""
    if OS_KEYS.get(target_os) == 'lin':
        return {'voices:speechd': _speechd_grid(seed)}
    return {'voices': _generate_random_voice_subset(target_os, locale, seed)}


def _generate_random_voice_subset(
    target_os: str, locale: Optional[str] = None, seed: Optional[int] = None) -> List[Dict[str, Any]]:
    """Generate the speech voice list for the given OS as MaskConfig objects.

    Returns a list of {lang, name, voiceUri, isDefault, isLocalService} dicts,
    the shape MaskConfig::MVoices() requires (it silently drops any entry
    missing a field, so raw name strings would register nothing).

    Without this override, Firefox registers the HOST machine's
    speech-dispatcher / SAPI / NSSpeech voices, leaking the OS the wrapper
    actually runs on. The list follows a measured model of what a stock
    machine exposes (voice-manifests.json):
      Windows: the display language's OneCore pack (en-US: David/Mark/Zira),
               its legacy "Desktop" tokens, and occasionally extra packs;
      macOS:   the compact + Eloquence base (184 voices) plus rare downloads;
      Linux:   speech-dispatcher's espeak-ng grid for the identity's Ubuntu
               release (13362 or 14805 voices), the same release its fonts
               are drawn for.
    Seeded by the identity so the same identity always reports the same list.
    """
    rng = _rng(seed)
    os_key = OS_KEYS.get(target_os, 'mac')
    if os_key == 'lin':
        return [
            {
                'name': name,
                'lang': lang,
                'voiceUri': _voice_uri('lin', name, lang),
                'isDefault': False,
                # SpeechDispatcherService registers voices as local only when
                # one is named "default"; espeak-ng has none.
                'isLocalService': False,
            }
            for name, lang in _speechd_voices(_speechd_grid(seed))
        ]
    manifest = _load_voice_manifests().get(os_key) or _load_voice_manifests()['mac']

    out: List[str] = []
    seen = set()

    def add(entries):
        for e in entries or []:
            if e not in seen:
                seen.add(e)
                out.append(e)

    legacy: List[str] = []
    packs = manifest.get('langPacks') or {}

    def take_pack(pack):
        add(pack.get('oneCore'))
        if pack.get('desktop') and rng.random() < float(pack.get('desktopProb') or 0):
            for e in pack['desktop']:
                if e not in legacy:
                    legacy.append(e)

    add(manifest.get('base'))
    chosen = set()
    if packs:
        key = _resolve_display_pack(packs, manifest.get('fallbackLocale') or 'en-US', locale)
        chosen.add(key)
        take_pack(packs[key])

    for addition in manifest.get('additions', []):
        if addition.get('deferred'):
            continue
        req = addition.get('requiresLocale')
        if req and not (locale or '').lower().startswith(req.lower()):
            continue
        if rng.random() >= float(addition.get('prob') or 0):
            continue
        kind = addition.get('kind')
        if kind == 'bundle':
            add(addition.get('voices'))
        elif kind == 'alacarte':
            sizes = addition.get('sizes') or [{'n': 1, 'w': 1}]
            k = int(_weighted_pick(rng, sizes)['n'])
            for e in _weighted_sample(rng, addition.get('voices') or [], k, lambda x: 1.0):
                if e not in seen:
                    seen.add(e)
                    # a downloaded voice sits in its alphabetical place
                    idx = next((i for i, v in enumerate(out) if v.lower() > e.lower()), len(out))
                    out.insert(idx, e)
        elif kind == 'groups' and packs:
            eligible = [g for g in addition.get('groups') or [] if g in packs and g not in chosen]
            if not eligible:
                continue
            k = int(_weighted_pick(rng, addition['sizes'])['n']) if addition.get('sizes') else len(eligible)
            for g in _weighted_sample(rng, eligible, k, lambda g: float(packs[g].get('weight') or 0.01)):
                chosen.add(g)
                take_pack(packs[g])

    voices = _voice_objects(os_key, out + legacy)
    # macOS marks its system voice default (Samantha on an English system:
    # stock Firefox 152 on macOS 14, 15, 26 and 27, measured 2026-10-26).
    # Other system languages are unmeasured; they keep Samantha, since Firefox
    # always marks one voice on macOS. Windows (SAPI) and Linux mark none.
    system_voice = (manifest.get('systemVoice') or {}).get('default')
    for voice in voices:
        if voice['name'] == system_voice:
            voice['isDefault'] = True
            break
    return voices


def _voice_objects(os_key: str, entries: List[str]) -> List[Dict[str, Any]]:
    return [
        {
            'name': name,
            'lang': lang,
            'voiceUri': _voice_uri(os_key, name, lang),
            'isDefault': False,
            'isLocalService': vtype == 'local',
        }
        for (name, lang, vtype) in map(_split_voice_entry, entries)
    ]


def voice_pool(os_keys: Iterable[str]) -> Dict[str, Any]:
    """Every voice the manifests record for these OSes, as the config keys the
    browser registers beside the launch's own voices: `voices:pool` for voice
    objects, `voices:pool:speechd` for each Ubuntu release's speech-dispatcher
    grid. A context sees those its list names: the voices its draw took for
    its locale and release, which the launch's draw need not have.
    """
    manifests = _load_voice_manifests()
    objects: List[Dict[str, Any]] = []
    grids: List[Dict[str, Any]] = []
    for os_key in os_keys:
        manifest = manifests[os_key]
        grids += [release['speechd'] for release in (manifest.get('releases') or {}).values()]
        entries = list(manifest.get('base') or [])
        for pack in (manifest.get('langPacks') or {}).values():
            entries += (pack.get('oneCore') or []) + (pack.get('desktop') or [])
        for addition in manifest.get('additions', []):
            entries += addition.get('voices') or []
        objects += _voice_objects(os_key, list(dict.fromkeys(entries)))
    pool: Dict[str, Any] = {}
    if objects:
        pool['voices:pool'] = objects
    if grids:
        pool['voices:pool:speechd'] = grids
    return pool


def _normalize_preset_voices(
    voices: Any, target_os: str
) -> List[Dict[str, Any]]:
    """Coerce a preset's `speechVoices` into MaskConfig voice objects.

    Presets historically store voices as "Name:lang:type" strings, which the
    C++ MaskConfig::MVoices() silently drops (it needs full objects). Convert
    them; pass through entries that are already objects.
    """
    os_key = OS_KEYS.get(target_os, 'mac')
    result: List[Dict[str, Any]] = []
    for entry in voices:
        if isinstance(entry, dict):
            result.append(entry)
            continue
        last = entry.rfind(':')
        if last < 0:
            continue
        vtype = entry[last + 1:]
        before = entry[:last]
        langsep = before.rfind(':')
        if langsep < 0:
            continue
        lang = before[langsep + 1:]
        name = before[:langsep]
        if not name or not lang:
            continue
        result.append(
            {
                'name': name,
                'lang': lang,
                'voiceUri': _voice_uri(os_key, name, lang),
                'isDefault': False,
                'isLocalService': vtype == 'local',
            }
        )
    if result and not any(v['isDefault'] for v in result):
        result[0]['isDefault'] = True
    return result


def host_cpu_count() -> Optional[int]:
    """Logical CPUs this process may actually run on (cgroup/affinity aware)."""
    try:
        return len(os.sched_getaffinity(0)) or None  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return os.cpu_count()


# Core counts real desktop machines ship with, from the recorded presets. 2 is
# excluded although the scraped corpus has it: no Apple Silicon part has fewer
# than 8 cores, so 2 beside the common "Apple M1" renderer is a machine that
# does not exist. A host outside the table is snapped into it.
PLAUSIBLE_CORE_COUNTS = tuple(LAUNCHER_CONSTANTS['plausibleCoreCounts'])


def fix_hardware_concurrency(
    config: Dict[str, Any], can_pin: Optional[bool] = None, target_os: Optional[str] = None
) -> None:
    """navigator.hardwareConcurrency = the host's parallelism, snapped DOWN
    into PLAUSIBLE_CORE_COUNTS.

    A drawn value that differs from the machine the browser runs on is
    measurable from a page: timing N parallel workers reveals how many cores
    are really usable, and both "more usable than reported" and "fewer usable
    than reported" are flagged by WebCPU-style checks (sundial "CPU: reported
    vs measured cores"; daijro/camoufox#442 for the drift across launches).
    So the drawn value is discarded, not clamped: min(drawn, host) still lets
    a draw of 2 be measured as 16.

    Stock Firefox 152 reports the true count in a normal window (capped by
    dom.maxHardwareConcurrency = 128; measured 2026-09-14: 16-thread Linux and
    Windows hosts -> 16, a 10-core Mac mini -> 10). Its 8/4 tiering
    (RFPTarget NavigatorHWConcurrencyTiered: >= 8 -> 8, else 4) applies only
    with fingerprinting protection on, i.e. private windows and ETP strict,
    and resistFingerprinting hardcodes 4 (8 on macOS) -- neither is a normal
    window's behaviour, so nothing is rounded here beyond the table snap.
    The two tails (host > 20 or < 4) are the residual where reported and
    measurable can disagree; closing them needs CPU affinity pinning, not a
    launcher value. A caller that sets navigator.hardwareConcurrency
    themselves is left alone (see the _user_set_navigator guard).
    """
    # On an Intel Mac the count yields to the GPU: the GPU is read before this
    # runs, and a count no Mac with it reports would drop it (#1090). Apple
    # Silicon is snapped to its GPU by the apple-silicon-cores repair.
    machine_cores = intel_mac_cores(config.get('webGl:renderer')) if target_os == 'mac' else None

    def table(cap: int) -> List[int]:
        # Never empty: 4 is the plausible floor and every Intel Mac table has it.
        plausible = [c for c in PLAUSIBLE_CORE_COUNTS if c <= cap] or [PLAUSIBLE_CORE_COUNTS[0]]
        return [c for c in plausible if machine_cores is None or c in machine_cores]

    n = host_cpu_count()
    if not n:
        return
    # The fingerprint's own value survives when the browser can be pinned to
    # that many cores (cpu_affinity: Linux, Windows): reported and measurable
    # then agree by construction, and the identity keeps its diversity. A draw
    # the host cannot honour (more cores than it has), a host that cannot pin
    # (macOS), or pin_cpu_cores left off -- the default since 2026-09-17 --
    # falls back to the snapped host count, which is equally coherent.
    from .cpu_affinity import supported as _can_pin

    # can_pin=False: the caller launches the browser itself and nothing will
    # pin it (launch_server, launch_options used directly), so a kept draw
    # would be measured as the host count. None: whatever the host supports.
    pinnable = _can_pin() and can_pin is not False

    cap = int(n)
    host_value = table(cap)[-1]

    drawn = config.get('navigator.hardwareConcurrency')
    if pinnable and isinstance(drawn, int) and drawn >= 1:
        # The draw is kept for diversity, snapped down into the table and capped
        # by the host so pinning can honour it.
        allowed = table(min(drawn, cap))
        # The floor is the table's even on a 1-3 core host: reporting the host's
        # own 1, 2 or 3 would contradict the drawn GPU (see the table above).
        config['navigator.hardwareConcurrency'] = allowed[-1]
        return
    config['navigator.hardwareConcurrency'] = host_value


def fix_navigator_arch(config: Dict[str, Any], target_os: str) -> None:
    """Force navigator.platform AND navigator.oscpu to match the UA's arch.

    A generated Linux fingerprint can report another arch (or OS) in
    platform/oscpu than its UA does, which CreepJS cross-checks.
    """
    if target_os != 'lin':
        return
    ua = config.get('navigator.userAgent')
    if not ua:
        return
    target = ''
    if 'Linux x86_64' in ua:
        target = 'Linux x86_64'
    elif 'Linux i686' in ua:
        target = 'Linux i686'
    if not target:
        return
    if config.get('navigator.platform') != target:
        config['navigator.platform'] = target
    if config.get('navigator.oscpu') != target:
        config['navigator.oscpu'] = target


# Web-visible defaults where Firefox for Android differs from desktop Firefox;
# docs/android-persona-fields.md gives each one's source.
MOBILE_FIREFOX_PREFS: Dict[str, Any] = LAUNCHER_CONSTANTS['mobilePrefs']
# Firefox for Android's own font prefs (modules/libpref/init/all.js, its
# `#if defined(ANDROID)` blocks): sans-serif is the default font and resolves
# to Roboto, serif to Noto Serif, emoji to Noto Color Emoji. A desktop build
# defaults to serif, so unstyled text measured desktop-wide without them.
# Families the bundle lacks (Google Sans, Droid Sans, Charis SIL Compact) are
# skipped by the browser, as on a phone that does not ship them. Droid Sans
# Mono is followed by DejaVu Sans Mono in each monospace list: when every
# family in a list is missing, Gecko falls back to the proportional default
# font, not to fontconfig's monospace.
MOBILE_FONT_PREFS: Dict[str, Any] = LAUNCHER_CONSTANTS['mobileFontPrefs']
# The families of a stock Android install that the Linux bundle can render:
# Roboto, the Noto script and CJK families, Noto Color Emoji and Droid Sans
# Fallback. A phone has one fixed set, so it is not drawn. DejaVu Sans Mono is
# the one family Android lacks: it backs `monospace` in place of Droid Sans
# Mono (same 0.6em advance), which the bundle does not have.
ANDROID_FONTS: List[str] = LAUNCHER_CONSTANTS['androidFonts']


def android_fonts() -> List[str]:
    """The font list a Firefox for Android identity reports."""
    return list(ANDROID_FONTS)


def apply_mobile_mode(
    config: Dict[str, Any],
    firefox_user_prefs: Dict[str, Any],
    device_pixel_ratio: Optional[float] = None,
    keep_touch_points: bool = False,
) -> bool:
    """Make a config that claims Firefox for Android behave like it, and
    return whether it is mobile.

    The user agent alone only changes what the server sends; the page then
    asks the browser, which answers like a desktop. `mobile` is the switch the
    browser reads for the pointer, touch events, the meta viewport and
    screen.orientation; the rest are MOBILE_FIREFOX_PREFS and the device pixel
    ratio. Caller values stay, except a maxTouchPoints below 2: next to touch
    events and a coarse pointer it is a contradiction, so it becomes a phone's
    5 unless `keep_touch_points` says the caller chose it.
    """
    if not is_mobile_config(config):
        return False
    config.setdefault('mobile', True)
    if not keep_touch_points and (config.get('navigator.maxTouchPoints') or 0) < 2:
        config['navigator.maxTouchPoints'] = BASELINE_MULTI_TOUCH_POINTS
    for prefs in (MOBILE_FIREFOX_PREFS, MOBILE_FONT_PREFS):
        for pref, value in prefs.items():
            firefox_user_prefs.setdefault(pref, value)
    if device_pixel_ratio:
        # A real device pixel ratio, so `(resolution)` media queries, srcset
        # and canvas backing stores agree with window.devicePixelRatio.
        firefox_user_prefs.setdefault('layout.css.devPixelsPerPx', str(device_pixel_ratio))
    return True


def firefox_accepts_is_mobile() -> bool:
    """Whether the installed Playwright lets a Firefox context set isMobile.

    Before 1.61 Playwright's Firefox driver threw "options.isMobile is not
    supported in Firefox". Without it an Android context still gets touch and
    the coarse pointer from has_touch; only the meta viewport is lost. An
    unreadable version is assumed current.
    """
    from .pkgman import _resolved_playwright_version

    installed = _resolved_playwright_version()
    return installed is None or tuple(installed[:2]) >= (1, 61)


# Intel's share of the x86 desktop CPUs running Firefox: the Firefox Public Data
# Report's CPU vendor dataset for the week of 2026-11-02 counts Intel 76.86%,
# AMD 17.61%, Apple 5.04% (data.firefox.com/dashboard/hardware), so Intel is
# 76.86 / (76.86 + 17.61) of the x86 machines. The dataset has no per-OS split.
X86_INTEL_SHARE: float = LAUNCHER_CONSTANTS['x86IntelShare']


def set_cpu_default(config: Dict[str, Any], target_os: str, salt: int = 0) -> None:
    """Fill in the identity's CPU (cpu:arch, cpu:manufacturer).

    The CPU shows in values a page computes, not in anything Firefox reports:
    canvas pixels, Web Audio samples, encoded Opus, relaxed-SIMD wasm and NaN
    signs differ between x86-64 and ARM64, and canvas and Opus between Intel's
    and AMD's RCPPS/RSQRTPS (coherence.py). The GPU decides what it can (an
    Apple GPU is an Apple ARM CPU, an Intel iGPU or Intel Mac an Intel one, a
    Radeon iGPU an AMD one), then a core count only Intel ships; any other x86
    identity's vendor is drawn at Firefox's own x86 split, seeded by the
    identity. An ARM identity whose GPU names no single SoC maker keeps its
    manufacturer unset: every ARM64 CPU computes alike. Run after the GPU and
    navigator.hardwareConcurrency are final. Keys the caller set are kept.
    """
    arch, maker = hardware_cpu(config, target_os)
    arch = config.get('cpu:arch') or arch or 'x86'
    config.setdefault('cpu:arch', arch)
    if 'cpu:manufacturer' in config or arch != config['cpu:arch']:
        return
    if not maker and arch == 'x86':
        draw = Random(identity_seed(config, salt) ^ 0xC9D0).random()
        maker = 'intel' if draw < X86_INTEL_SHARE else 'amd'
    if maker:
        config['cpu:manufacturer'] = maker


# What Firefox's baseline fingerprinting protection, on by default, reports in
# place of the device's values (RFPTargetsDefaultBaseline.inc), and the browser
# applies it to the spoofed ones for the claimed OS: the available screen is
# the whole screen less a fixed taskbar (nsRFPService::GetSpoofedScreenAvailSize),
# and more than one touch point reads as 5 (CollapseMaxTouchPoints).
BASELINE_TASKBAR_HEIGHT: Dict[str, int] = LAUNCHER_CONSTANTS['baselineTaskbarHeight']
BASELINE_MULTI_TOUCH_POINTS: int = LAUNCHER_CONSTANTS['baselineMultiTouchPoints']


def follow_baseline_protection(config: Dict[str, Any], target_os: str) -> None:
    """Claim the available screen and touch points the browser will report.
    clamp_window_dimensions then fits the window inside that screen."""
    width, height = config.get('screen.width'), config.get('screen.height')
    if width and height:
        config['screen.availWidth'] = width
        config['screen.availHeight'] = height - BASELINE_TASKBAR_HEIGHT[target_os]
    if (config.get('navigator.maxTouchPoints') or 0) > 1:
        config['navigator.maxTouchPoints'] = BASELINE_MULTI_TOUCH_POINTS


# The widest frame a desktop Firefox window draws beside its content area
# (Windows 10/11: 8px a side), and the tallest toolbar strip above it with the
# bookmarks toolbar shown (86 + 32, rounded up for a title bar).
MAX_WINDOW_FRAME_WIDTH = 16
MAX_BROWSER_CHROME_HEIGHT = 130
WINDOW_SIZE_KEYS = ('window.innerWidth', 'window.innerHeight', 'window.outerWidth', 'window.outerHeight')


def fit_window_to_caller(config: Dict[str, Any], caller_keys: Iterable[str],
                         drawn: Dict[str, Any]) -> None:
    """Keep the drawn window's chrome around the size the caller set.

    A caller that sets only window.innerWidth (or only outerWidth) gets the
    other from the drawn identity, whose window was drawn for another screen:
    an inner 1200 beside a drawn outer 3086 claimed 1886px of chrome, and
    clamp_window_dimensions, which keeps that gap, shrank the caller's viewport
    to 34px. The drawn window's chrome (outer - inner), within what a Firefox
    window draws, is kept and the other side follows the caller's.
    """
    caller = set(caller_keys)
    # The window this binary draws: the content area is sized to the inner
    # size and the page reads the real outer size, so a drawn gap no Firefox
    # toolbar strip makes (a recorded session's docked sidebar or devtools,
    # 736px wide) cannot be reproduced and only squeezes the caller's viewport.
    bounds = {'Width': (0, MAX_WINDOW_FRAME_WIDTH),
              'Height': (BROWSER_CHROME_HEIGHT, MAX_BROWSER_CHROME_HEIGHT)}
    for axis in ('Width', 'Height'):
        inner_key, outer_key = f'window.inner{axis}', f'window.outer{axis}'
        if (inner_key in caller) == (outer_key in caller):
            continue
        # Only a drawn value is corrected; one the draw left out (from_fpgen
        # gives no inner size) stays out, so the browser keeps sizing by the
        # side the caller set.
        if (outer_key if inner_key in caller else inner_key) not in config:
            continue
        drawn_inner, drawn_outer = drawn.get(inner_key), drawn.get(outer_key)
        low, high = bounds[axis]
        if isinstance(drawn_inner, (int, float)) and isinstance(drawn_outer, (int, float)):
            chrome = min(max(int(drawn_outer) - int(drawn_inner), low), high)
        else:
            # Only one side drawn: the least chrome a window has.
            chrome = low
        if inner_key in caller and isinstance(config.get(inner_key), (int, float)):
            config[outer_key] = int(config[inner_key]) + chrome
        elif outer_key in caller and isinstance(config.get(outer_key), (int, float)):
            config[inner_key] = max(1, int(config[outer_key]) - chrome)


def screen_for_caller_window(config: Dict[str, Any], bound: Optional[Screen]) -> Optional[Screen]:
    """The screen bound with room for the window the caller set.

    A drawn screen smaller than that window (1280x720 beside an outerHeight
    of 800) made clamp_window_dimensions shrink the caller's window to the
    drawn screen. A caller who set the screen too keeps it; a real display
    smaller than the window still bounds it (its max wins).
    """
    if any(k.startswith('screen.') for k in config):
        return bound
    def size(key: str) -> int:
        value = config.get(key)
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
    need_w = max(size('window.outerWidth'), size('window.innerWidth'))
    need_h = max(size('window.outerHeight'), size('window.innerHeight') + BROWSER_CHROME_HEIGHT
                 if size('window.innerHeight') else 0)
    if need_h:
        need_h += max(BASELINE_TASKBAR_HEIGHT.values())
    if not (need_w or need_h):
        return bound
    bound = bound or Screen()
    def floor(want: int, current: Optional[int], cap: Optional[int]) -> Optional[int]:
        if not want or (cap is not None and want > cap):
            return current
        return max(want, current or 0)
    return Screen(min_width=floor(need_w, bound.min_width, bound.max_width), max_width=bound.max_width,
                  min_height=floor(need_h, bound.min_height, bound.max_height), max_height=bound.max_height)


def drawn_window_size(fingerprint: Any) -> Dict[str, Any]:
    """An fpgen fingerprint's window size as config keys. from_fpgen leaves
    the inner size out (the browser reports its real one), but the chrome
    around it is part of the drawn window."""
    window = (fingerprint.get('window') if isinstance(fingerprint, dict) else None) or {}
    return {f'window.{k}': window[k] for k in ('innerWidth', 'innerHeight', 'outerWidth', 'outerHeight')
            if k in window}


def clamp_window_dimensions(config: Dict[str, Any]) -> None:
    """Enforce inner <= outer <= avail <= screen on BOTH axes.

    The browser faithfully reports whatever we inject, so a generated
    fingerprint that ships e.g. outerWidth > screen.width or innerWidth >
    outerWidth leaks as an impossible geometry. Shrink each level down to its
    container, preserving the chrome delta between outer and inner where
    possible.
    """
    for axis in ('Width', 'Height'):
        screen = config.get(f'screen.{axis.lower()}')
        avail = config.get(f'screen.avail{axis}')
        outer = config.get(f'window.outer{axis}')
        inner = config.get(f'window.inner{axis}')

        # avail must not exceed screen
        if screen and avail and avail > screen:
            config[f'screen.avail{axis}'] = screen
        avail_clamped = config.get(f'screen.avail{axis}', screen)

        # outer must not exceed avail (or screen if avail is unknown)
        outer_cap = avail_clamped if avail_clamped is not None else screen
        if outer and outer_cap and outer > outer_cap:
            chrome = max(0, outer - inner) if inner else 0
            config[f'window.outer{axis}'] = outer_cap
            if inner:
                config[f'window.inner{axis}'] = max(1, outer_cap - chrome)

        # inner must not exceed outer
        outer_clamped = config.get(f'window.outer{axis}', outer)
        inner_now = config.get(f'window.inner{axis}')
        if inner_now and outer_clamped and inner_now > outer_clamped:
            config[f'window.inner{axis}'] = outer_clamped


def clamp_screen_to_display(
    config: Dict[str, Any],
    max_width: Optional[int],
    max_height: Optional[int],
) -> None:
    """Shrink screen.width/height down to the bounds of the real display.

    The Screen bound passed to generate_fingerprint() is dropped when the model
    has nothing that fits it, and a preset or a caller's fingerprint is not
    bounded at all. CamoufoxWindow.sys.mjs resizes the real chrome window to window.outerWidth/outerHeight, so an unbounded value
    renders past the edge of the monitor (daijro/camoufox#499).

    Keeps the taskbar delta (screen - avail) intact. Callers must run
    clamp_window_dimensions afterwards to cascade the new bounds down to
    avail/outer/inner.
    """
    for axis, cap in (('width', max_width), ('height', max_height)):
        screen = config.get(f'screen.{axis}')
        if not (screen and cap) or screen <= cap:
            continue
        avail_key = 'screen.availWidth' if axis == 'width' else 'screen.availHeight'
        avail = config.get(avail_key)
        config[f'screen.{axis}'] = cap
        if avail:
            config[avail_key] = max(1, cap - max(0, screen - avail))


def clamp_window_position(config: Dict[str, Any]) -> None:
    """Keep the window box inside the screen: 0 <= screenX/Y <= screen - outer.

    A generated screenX/screenY is consistent with the screen it was generated
    against, so clamp_screen_to_display invalidates it. A window
    positioned partly off its own reported screen is an impossible geometry.
    """
    for axis, pos_key in (('Width', 'window.screenX'), ('Height', 'window.screenY')):
        screen = config.get(f'screen.{axis.lower()}')
        outer = config.get(f'window.outer{axis}')
        pos = config.get(pos_key)
        if pos is None or not (screen and outer):
            continue
        config[pos_key] = max(0, min(pos, screen - outer))


def set_media_devices_defaults(config: Dict[str, Any], salt: int = 0) -> None:
    """Give the identity a plausible set of media devices.

    The patched media backend (media-device-spoofing.patch) enumerates and
    captures exactly the devices described by mediaDevices:{enabled, micros,
    webcams, speakers} and the aligned mediaDevices:{microphone,webcam,
    speaker}{Labels,Groups} lists, and Firefox's own pre-/post-grant exposure
    rules apply to them. Nothing is drawn when the caller already set any
    mediaDevices: key.
    """
    if any(k.startswith('mediaDevices:') for k in config):
        return
    if is_mobile_config(config):
        config.update(android_media_devices())
        return
    # Before any getUserMedia grant Firefox exposes at most ONE device per
    # input kind and no audiooutput; after a grant it lists every device with
    # the OS's own labels ("Microphone Array (Realtek(R) Audio)", "MacBook Pro
    # Microphone", "Built-in Audio Analog Stereo"...). Draw a whole machine's
    # worth from the common desktop population for the claimed OS
    # (media-devices.json), seeded by the identity so the same identity
    # always reports the same devices. The browser applies the stock
    # pre-/post-grant exposure rules to this list.
    plat = str(config.get('navigator.platform', ''))
    if plat.startswith('Win'):
        os_key = 'win'
    elif plat.startswith('Mac'):
        os_key = 'mac'
    else:
        os_key = 'lin'
    config.update(draw_media_devices(os_key, identity_seed(config, salt)))


_MEDIA_DEVICES_CACHE: Optional[Dict[str, Any]] = None


def _load_media_devices() -> Dict[str, Any]:
    """Per-OS catalogue of common sound cards / headsets / display audio /
    cameras with their post-grant labels (media-devices.json)."""
    global _MEDIA_DEVICES_CACHE
    if _MEDIA_DEVICES_CACHE is None:
        path = os.path.join(os.path.dirname(__file__), 'media-devices.json')
        with open(path, 'rb') as f:
            _MEDIA_DEVICES_CACHE = json.loads(f.read())
    return _MEDIA_DEVICES_CACHE


def android_media_devices() -> Dict[str, Any]:
    """Firefox for Android's media devices (media-devices.json `android`): the
    phone's default microphone and speaker, which share a group, and its
    cameras, one group each."""
    phone = _load_media_devices()['android']
    cams = phone['cams']
    return {
        'mediaDevices:enabled': True,
        'mediaDevices:micros': len(phone['mics']),
        'mediaDevices:webcams': len(cams),
        'mediaDevices:speakers': len(phone['outs']),
        'mediaDevices:microphoneLabels': list(phone['mics']),
        'mediaDevices:microphoneGroups': ['hw-1'] * len(phone['mics']),
        'mediaDevices:webcamLabels': list(cams),
        'mediaDevices:webcamGroups': [f'hw-{i + 2}' for i in range(len(cams))],
        'mediaDevices:speakerLabels': list(phone['outs']),
        'mediaDevices:speakerGroups': ['hw-1'] * len(phone['outs']),
    }


def _weighted_choice(rng: Random, items: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = float(sum(item.get('w', 1) for item in items))
    r = rng.random() * total
    for item in items:
        r -= item.get('w', 1)
        if r < 0:
            return item
    return items[-1]


# Share of machines with no microphone at all (a desktop tower with only a
# line-out) and with a built-in camera, per OS. macOS is modelled by the
# machine line itself (Mac mini / Mac Studio have neither).
_MEDIA_P_NO_MIC = {'win': 0.08, 'mac': 0.0, 'lin': 0.20}
_MEDIA_P_BUILTIN_CAM = {'win': 0.78, 'mac': 0.0, 'lin': 0.45}


def draw_media_devices(os_key: str, seed: Optional[int]) -> Dict[str, Any]:
    """Draw one machine's media devices for `os_key` ('win'|'mac'|'lin').

    Returns the mediaDevices:* config keys: counts plus aligned label and
    group lists. Devices of one piece of hardware (a sound card's microphone
    and speakers, a webcam and its microphone) share a group, as their
    groupId does on a real machine; Linux additionally lists the PulseAudio
    "Monitor of ..." source of every output as a microphone, as Firefox does.
    """
    rng = _rng(seed)
    cat = _load_media_devices().get(os_key) or _load_media_devices()['win']
    mics: List[Tuple[str, str]] = []
    outs: List[Tuple[str, str]] = []
    cams: List[Tuple[str, str]] = []
    counter = [0]

    def group() -> str:
        counter[0] += 1
        return f'hw-{counter[0]}'

    def add(item: Dict[str, Any], grp: str) -> None:
        for m in item.get('mics', []):
            mics.append((m, grp))
        for o in item.get('outs', []):
            outs.append((o, grp))
        if item.get('cam'):
            cams.append((item['cam'], group()))

    # 1. the machine's own sound card (+ built-in camera on macOS models)
    card = _weighted_choice(rng, cat['cards'])
    no_mic = rng.random() < _MEDIA_P_NO_MIC.get(os_key, 0.0)
    card_grp = group()
    if no_mic:
        add({**card, 'mics': []}, card_grp)
    else:
        add(card, card_grp)
    # 2. a built-in laptop camera (Windows/Linux); rare on a mic-less tower
    p_cam = _MEDIA_P_BUILTIN_CAM.get(os_key, 0.0)
    if rng.random() < (p_cam * 0.3 if no_mic else p_cam):
        builtin = [c for c in cat['cameras'] if not c.get('mic')]
        if builtin:
            cams.append((_weighted_choice(rng, builtin)['cam'], group()))
    # 3. a headset / USB microphone
    if rng.random() < cat.get('p_headset', 0.0):
        add(_weighted_choice(rng, cat['headsets']), group())
    # 4. display audio (HDMI/DP) -- occasionally a display with mic + camera
    if rng.random() < cat.get('p_display', 0.0):
        add(_weighted_choice(rng, cat['displays']), group())
    # 5. an external webcam, usually with its own microphone
    if rng.random() < cat.get('p_extra_camera', 0.0):
        external = [c for c in cat['cameras'] if c.get('mic')] or cat['cameras']
        cam = _weighted_choice(rng, external)
        grp = group()
        cams.append((cam['cam'], grp))
        if cam.get('mic'):
            mics.append((cam['mic'], grp))
    # 6. PulseAudio exposes a monitor source per output as a capture device
    if cat.get('monitor_sources'):
        for label, grp in list(outs):
            mics.append((f'Monitor of {label}', grp))

    return {
        'mediaDevices:enabled': True,
        'mediaDevices:micros': len(mics),
        'mediaDevices:webcams': len(cams),
        'mediaDevices:speakers': len(outs),
        'mediaDevices:microphoneLabels': [m for m, _ in mics],
        'mediaDevices:microphoneGroups': [g for _, g in mics],
        'mediaDevices:webcamLabels': [c for c, _ in cams],
        'mediaDevices:webcamGroups': [g for _, g in cams],
        'mediaDevices:speakerLabels': [o for o, _ in outs],
        'mediaDevices:speakerGroups': [g for _, g in outs],
    }


# -- WebGL <-> screen coherence (#729) ---------------------------------------
#
# The GPU is drawn apart from the screen, so a discrete GPU can land behind a
# netbook panel. Firefox reports only a sanitized device bucket
# (dom/canvas/SanitizeRenderer.cpp), not the model, so the rule below holds only
# what is true of every part behind a bucket.

# Software rasterizers. A VM or headless host reports whatever resolution the
# window manager hands it, so no screen constrains them -- and the sampler
# must never come to *prefer* them, because a software renderer is a far
# stronger "this is a bot" signal than any GPU/screen mismatch.
_SOFTWARE_RENDERERS: Tuple[str, ...] = (
    'llvmpipe',
    'Microsoft Basic Render Driver',
    'SwiftShader',
    'Generic Renderer',
)

# Discrete NVIDIA, plus the AMD R5/R7/R9/RX/Vega bucket. Every other GPU
# Firefox reports reaches down into netbook territory and gets no floor at all:
# the "Intel(R) HD Graphics" bucket swallows the GMA 3150 netbook chipset,
# "Radeon HD 3200 Graphics" is Gecko's catch-all for a bare "AMD"/"Radeon"
# (the C-50/E-350 netbook APUs included), and Apple silicon drives arbitrary
# external monitors from a Mac mini or Mac Studio.
_DISCRETE_GPU_BUCKETS: FrozenSet[str] = frozenset(
    {
        'GeForce 8800 GTX',
        'GeForce GTX 480',
        'GeForce GTX 980',
        'Radeon R9 200 Series',
    }
)

# Discrete GPUs did not ship in netbooks, and netbook panels topped out at
# 1024x600. That is the whole of the claim.
#
# It is an area rather than a width x height pair because real panels do not
# dominate one another: 1280x800 and 1366x768 are both ordinary laptop
# screens, and a per-axis floor taken from either one rejects the other. A
# 1366x768 laptop with a discrete GPU is common hardware, not a tell.
_NETBOOK_MAX_PIXELS = 1024 * 600

# The three shapes SanitizeRenderer wraps a device bucket in.
_ANGLE_D3D_RE = re.compile(r'^ANGLE \([^,]*, (.*?) Direct3D.*\)$')
_ANGLE_VULKAN_RE = re.compile(r'^ANGLE \((.*)\) on Vulkan$')
_PCIE_SSE2_RE = re.compile(r'^(.*)/PCIe?/SSE2$')


def _renderer_bucket(renderer: str) -> str:
    """Reduce a reported renderer to Gecko's sanitized device bucket.

    "ANGLE (NVIDIA, NVIDIA GeForce GTX 980 Direct3D11 vs_5_0 ps_5_0), or
    similar" (Windows), "NVIDIA GeForce GTX 980/PCIe/SSE2" (Linux proprietary
    driver) and "GeForce GTX 980, or similar" (nouveau, which loses the vendor
    prefix) are one GPU class in three spellings. Without this they land on
    three different rules, or none.
    """
    core = renderer.removesuffix(', or similar')
    match = _ANGLE_D3D_RE.match(core) or _ANGLE_VULKAN_RE.match(core)
    if match:
        core = match.group(1)
    match = _PCIE_SSE2_RE.match(core)
    if match:
        core = match.group(1)
    # SanitizeRenderer re-adds the "NVIDIA " prefix only when the raw string
    # carried it, so one bucket arrives both with and without it.
    return core.removeprefix('NVIDIA ')


# The smallest screen mainstream hardware still ships. Netbook-era geometry is a
# tell on its own, whatever GPU sits behind it.
MODERN_SCREEN_FLOOR: Tuple[int, int] = (1366, 768)


def raise_screen_to_modern_floor(config: Dict[str, Any]) -> None:
    """Lift netbook-era screen geometry to something current hardware reports.

    Panels like 1024x600 left production a decade and a half ago, so the
    screen is what has to move: no GPU choice makes that profile look current.

    Keeps the screen-to-avail gap intact; the window box is reconciled by
    clamp_window_dimensions and clamp_window_position, which run after this.
    Call BEFORE clamp_screen_to_display so a genuinely small real monitor
    still wins. Phone screens are small by design and are left alone.
    """
    if is_mobile_config(config):
        return
    min_w, min_h = MODERN_SCREEN_FLOOR
    sw = config.get('screen.width')
    sh = config.get('screen.height')
    if not (sw and sh) or (sw >= min_w and sh >= min_h):
        return

    # Measure the gaps before mutating, or they get folded into themselves.
    aw = config.get('screen.availWidth')
    ah = config.get('screen.availHeight')
    gap_w = sw - aw if aw else None
    gap_h = sh - ah if ah else None

    new_w, new_h = max(sw, min_w), max(sh, min_h)
    config['screen.width'] = new_w
    config['screen.height'] = new_h
    if gap_w is not None:
        config['screen.availWidth'] = max(1, new_w - max(0, gap_w))
    if gap_h is not None:
        config['screen.availHeight'] = max(1, new_h - max(0, gap_h))


def is_software_renderer(renderer: Optional[str]) -> bool:
    """Whether `renderer` is a software rasterizer rather than real hardware."""
    return bool(renderer) and any(name in renderer for name in _SOFTWARE_RENDERERS)


def gpu_screen_is_plausible(
    renderer: Optional[str], width: Optional[int], height: Optional[int]
) -> bool:
    """Whether `renderer` is a GPU that plausibly drives a `width` x `height` screen.

    Unconstrained buckets and software rasterizers pass. The set only names
    buckets whose floor holds for every part behind them, so anything absent
    from it is genuinely unconstrained rather than merely unrecognised.
    """
    if not renderer or not width or not height:
        return True
    if is_software_renderer(renderer):
        return True
    if _renderer_bucket(renderer) not in _DISCRETE_GPU_BUCKETS:
        return True
    return width * height > _NETBOOK_MAX_PIXELS


def _select_presets_file(ff_version: Optional[Any] = None) -> Path:
    """Pick the bundled-presets file appropriate for a given Firefox version.

    For Firefox >= PRESETS_V150_MIN_FF, prefer the v150 bundle (real
    fingerprints scraped from contemporary browsers); otherwise fall back to
    the original bundle.
    """
    try:
        major = int(str(ff_version).split('.', 1)[0]) if ff_version else 0
    except (ValueError, TypeError):
        major = 0
    if major >= PRESETS_V150_MIN_FF and PRESETS_V150_FILE.exists():
        return PRESETS_V150_FILE
    return PRESETS_FILE


def load_presets(ff_version: Optional[Any] = None) -> Optional[Dict]:
    """Load bundled fingerprint presets from JSON file."""
    path = _select_presets_file(ff_version)
    if path in _PRESETS_CACHE:
        return _PRESETS_CACHE[path]
    if not path.exists():
        return None
    with open(path) as f:
        _PRESETS_CACHE[path] = json.load(f)
    return _PRESETS_CACHE[path]


def get_random_preset(
    os: Optional[str] = None,
    ff_version: Optional[Any] = None,
) -> Optional[Dict]:
    """
    Get a random preset for the given OS.
    Returns None if no presets are available.
    """
    presets = load_presets(ff_version)
    if not presets:
        return None

    all_os_keys = ['macos', 'windows', 'linux']

    if os:
        # Presets are keyed by Camoufox OS name
        if isinstance(os, (list, tuple)):
            os_keys = [OS_NAMES.get(o, o) for o in os]
        else:
            os_keys = [OS_NAMES.get(os, os)]
    else:
        os_keys = all_os_keys

    # Collect all matching presets
    candidates: List[Dict] = []
    for key in os_keys:
        candidates.extend(presets.get('presets', {}).get(key, []))

    if not candidates:
        return None

    return choice(candidates)  # nosec


# Tokens that name the machine rather than the platform: Firefox leaves every one
# of them out of appVersion.
_APP_VERSION_DROPPED = ('Win64', 'x64', 'Mobile', 'Tablet')


def _app_version_from_user_agent(user_agent: str) -> Optional[str]:
    """The appVersion Firefox reports for a browser sending this user agent.

    "5.0 (<OS tokens>)": the parenthesised part of the UA without the
    architecture, the Gecko revision, or the Windows build number.
    """
    block = re.match(r'Mozilla/5\.0 \(([^)]*)\)', user_agent or '')
    if not block:
        return None
    kept = []
    for token in (part.strip() for part in block.group(1).split(';')):
        if (
            token.startswith('rv:')
            or token in _APP_VERSION_DROPPED
            or token.startswith('Linux ')
            or token.startswith('Intel Mac OS X')
        ):
            continue
        kept.append('Windows' if token.startswith('Windows') else token)
    return f"5.0 ({'; '.join(kept)})" if kept else None


def _set_app_version(config: Dict[str, Any]) -> None:
    """Set navigator.appVersion the way Firefox computes it: from the userAgent.

    Left unset, appVersion falls through to the *host's* value and contradicts
    the userAgent and platform: a Linux preset on a macOS host reported
    "5.0 (Macintosh)" beside platform "Linux x86_64". Taken from fpgen, it is a
    draw of its own, and fpgen's data pairs some Linux user agents with
    "5.0 (Windows)", which only an extension rewriting one of the two produces.
    Deriving from the UA rather than the platform keeps the distro token that 20
    of the bundled Linux presets carry ("X11; Ubuntu").
    """
    derived = _app_version_from_user_agent(config.get('navigator.userAgent', ''))
    if derived:
        config['navigator.appVersion'] = derived


def from_preset(preset: Dict, ff_version: Optional[str] = None, salt: Optional[int] = None) -> Dict[str, Any]:
    """
    Convert a real fingerprint preset to CAMOU_CONFIG format.

    `salt` (identity_salt) keys the font/voice draws; None draws a fresh one, so
    two users of the same recorded device do not also share its font list.
    """
    if salt is None:
        salt = identity_salt()
    config: Dict[str, Any] = {}

    nav = preset.get('navigator', {})
    if nav.get('userAgent'):
        ua = nav['userAgent']
        # Replace Firefox version in UA if ff_version is provided
        if ff_version:
            ua = re.sub(r'Firefox/\d+\.0', f'Firefox/{ff_version}.0', ua)
            ua = re.sub(r'rv:\d+\.0', f'rv:{ff_version}.0', ua)
        config['navigator.userAgent'] = ua
    if nav.get('platform'):
        config['navigator.platform'] = nav['platform']
    if nav.get('hardwareConcurrency'):
        config['navigator.hardwareConcurrency'] = nav['hardwareConcurrency']
    oscpu = nav.get('oscpu') or (oscpu_for_platform(nav['platform']) if nav.get('platform') else None)
    if oscpu:
        config['navigator.oscpu'] = oscpu
    _set_app_version(config)
    if 'maxTouchPoints' in nav:
        config['navigator.maxTouchPoints'] = nav['maxTouchPoints']

    screen = preset.get('screen', {})
    if screen.get('width'):
        config['screen.width'] = screen['width']
    if screen.get('height'):
        config['screen.height'] = screen['height']
    if screen.get('colorDepth'):
        config['screen.colorDepth'] = screen['colorDepth']
        config['screen.pixelDepth'] = screen['colorDepth']
    if screen.get('availWidth'):
        config['screen.availWidth'] = screen['availWidth']
    if screen.get('availHeight'):
        config['screen.availHeight'] = screen['availHeight']
    # A preset records no window position. Pin one so the page does not read
    # wherever the host placed the window, which differs between a throwaway
    # and a persistent profile.
    handle_screenXY(config, preset)

    webgl = preset.get('webgl', {})
    if webgl.get('unmaskedVendor'):
        config['webGl:vendor'] = webgl['unmaskedVendor']
    if webgl.get('unmaskedRenderer'):
        config['webGl:renderer'] = webgl['unmaskedRenderer']

    if preset.get('timezone'):
        config['timezone'] = preset['timezone']

    target_os = platform_to_os(nav.get('platform', ''))
    preset_key = f"{config.get('navigator.userAgent')} / {config.get('webGl:renderer')}"
    fonts = _draw_fonts(
        target_os, identity_seed(config, salt),
        "the preset's recorded fonts" if preset.get('fonts') else "the browser's own fonts", preset_key,
    )
    if fonts is not None:
        config['fonts'] = fonts
    elif preset.get('fonts'):
        fonts = list(preset['fonts'])
        _ensure_marker_fonts(fonts, {
            'macos': _MACOS_MARKER_FONTS,
            'windows': _WINDOWS_MARKER_FONTS,
            'linux': _LINUX_MARKER_FONTS,
        }[target_os])
        config['fonts'] = fonts
    voices = _draw_voices(
        target_os, identity_seed(config, salt),
        "the preset's recorded voices" if preset.get('speechVoices') else "the browser's own voices", preset_key,
    )
    if voices is not None:
        config.update(voices)
    elif preset.get('speechVoices'):
        config['voices'] = _normalize_preset_voices(preset['speechVoices'], target_os)

    return config


def _draw_fonts(target_os: str, seed: int, instead: str, identity: Optional[str]) -> Optional[List[str]]:
    """The identity's font draw, or None after a FallbackWarning naming `instead`."""
    try:
        return _generate_random_font_subset(target_os, seed=seed)
    except (OSError, ValueError) as e:
        FallbackWarning.warn('Drawing the font list', instead, e, identity)
        return None


def _draw_voices(target_os: str, seed: int, instead: str, identity: Optional[str],
                 locale: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The identity's voice config (draw_voice_config), or None after a
    FallbackWarning naming `instead`."""
    try:
        return draw_voice_config(target_os, locale, seed=seed)
    except (OSError, ValueError, KeyError) as e:
        FallbackWarning.warn('Drawing the speech voices', instead, e, identity)
        return None


def _build_init_script(values: Dict[str, Any]) -> str:
    """
    Builds the JavaScript init script that calls per-context window.setXxx() functions.
    These functions self-destruct after first call, so they must run via addInitScript.
    """
    import json as _json

    lines = ['(function(v) {', '  var w = window;']

    setters = [
        ('navigatorPlatform', 'setNavigatorPlatform', '{val}'),
        ('navigatorOscpu', 'setNavigatorOscpu', '{val}'),
        ('navigatorUserAgent', 'setNavigatorUserAgent', '{val}'),
        ('navigatorAppVersion', 'setNavigatorAppVersion', '{val}'),
        ('hardwareConcurrency', 'setNavigatorHardwareConcurrency', '{val}'),
        ('webglVendor', 'setWebGLVendor', '{val}'),
        ('webglRenderer', 'setWebGLRenderer', '{val}'),
    ]

    for key, fn_name, _template in setters:
        val = values.get(key)
        if val is not None:
            js_val = _json.dumps(val)
            lines.append(
                f'  if (typeof w.{fn_name} === "function") w.{fn_name}({js_val});'
            )

    # The GPU's parameters, extensions and shader precisions, as one JSON
    # string. Empty for a GPU without recorded ones (a phone's), which then
    # reports the host's, as at launch, not the launch identity's.
    webgl_config = values.get('webglConfig')
    if webgl_config is not None:
        lines.append(
            f'  if (typeof w.setWebGLConfig === "function") w.setWebGLConfig({_json.dumps(orjson.dumps(webgl_config, option=orjson.OPT_SORT_KEYS).decode())});'
        )

    # Screen dimensions (requires width + height together)
    sw = values.get('screenWidth')
    sh = values.get('screenHeight')
    if sw and sh:
        lines.append(
            f'  if (typeof w.setScreenDimensions === "function") w.setScreenDimensions({sw}, {sh});'
        )
        scd = values.get('screenColorDepth')
        if scd:
            lines.append(
                f'  if (typeof w.setScreenColorDepth === "function") w.setScreenColorDepth({scd});'
            )

    # Window position (x + y together; a maximized Windows window sits at -8)
    wx = values.get('windowX')
    wy = values.get('windowY')
    if wx is not None and wy is not None:
        lines.append(
            f'  if (typeof w.setWindowPosition === "function") w.setWindowPosition({wx}, {wy});'
        )

    # Timezone — only call setTimezone() when we have an explicit value.
    # Without this, the C++ MaskConfig fallback (from CAMOU_CONFIG set by geoip
    # in launch_options) handles timezone for both main thread and workers via
    # SetNewDocument() and TimezoneManager::GetTimezone().
    # The old fallback read system TZ and poisoned RoverfoxStorageManager,
    # preventing MaskConfig from ever being consulted.
    tz = values.get('timezone')
    if tz:
        lines.append(
            f'  if (typeof w.setTimezone === "function") w.setTimezone({_json.dumps(tz)});'
        )

    # WebRTC IP
    ips = values.get('webrtcIP')
    if isinstance(ips, str):
        ips = [ips] if ips else []
    for ip in ips or ():
        validate_ip(ip)
        fn_name = 'setWebRTCIPv4' if valid_ipv4(ip) else 'setWebRTCIPv6'
        lines.append(
            f'  if (typeof w.{fn_name} === "function") w.{fn_name}({_json.dumps(ip)});'
        )
    if not ips:
        lines.append(
            '  if (typeof w.setWebRTCIPv4 === "function") w.setWebRTCIPv4("");'
        )

    # Font list (comma-separated)
    font_list = values.get('fontList')
    if font_list and len(font_list) > 0:
        joined = ','.join(font_list)
        lines.append(
            f'  if (typeof w.setFontList === "function") w.setFontList({_json.dumps(joined)});'
        )

    # Speech voices: one name per line, as names hold commas, or a Linux
    # identity's speech-dispatcher grid as JSON. config['voices'] holds
    # MaskConfig voice objects; extract the display name from each (tolerating
    # a legacy list of plain name strings).
    voices = values.get('speechVoices')
    if isinstance(voices, dict):
        lines.append(
            f'  if (typeof w.setSpeechVoices === "function") w.setSpeechVoices({_json.dumps(_json.dumps(voices, separators=(",", ":")))});'
        )
    elif voices and len(voices) > 0:
        names = [v['name'] if isinstance(v, dict) else v for v in voices]
        joined = '\n'.join(names)
        lines.append(
            f'  if (typeof w.setSpeechVoices === "function") w.setSpeechVoices({_json.dumps(joined)});'
        )

    lines.append('})();')
    return '\n'.join(lines)


# A context identity is these values, applied per context by the setters and
# Playwright's context options (docs/per-context-patches.md). The rest of a
# config describes the browser, which every context shares.
CONTEXT_IDENTITY_KEYS: FrozenSet[str] = frozenset({
    'navigator.userAgent', 'navigator.appVersion', 'navigator.platform', 'navigator.oscpu',
    'navigator.hardwareConcurrency',
    'screen.width', 'screen.height', 'screen.colorDepth',
    'window.outerWidth', 'window.outerHeight', 'window.screenX', 'window.screenY',
    'timezone', 'geolocation:latitude', 'geolocation:longitude', 'geolocation:accuracy',
    'webrtc:ipv4', 'webrtc:ipv6', 'fonts', 'voices', 'window.devicePixelRatio',
})
CONTEXT_IDENTITY_PREFIXES: Tuple[str, ...] = ('webGl:', 'webGl2:')

# What the machine-dependent draws are seeded from (identity_seed): an override
# of one of them describes another machine, whose fonts, voices and GPU are
# drawn again.
_MACHINE_KEYS = ('navigator.userAgent', 'navigator.platform', 'screen.width', 'screen.height')


def is_context_identity_key(key: str) -> bool:
    return key in CONTEXT_IDENTITY_KEYS or key.startswith(CONTEXT_IDENTITY_PREFIXES)


def _check_overrides(overrides: Dict[str, Any], hardware_concurrency: Optional[int]) -> None:
    """Refuse an override no context can carry, rather than drop it silently."""
    browser_wide = sorted(k for k in overrides if not is_context_identity_key(k))
    if browser_wide:
        raise ValueError(
            f'{", ".join(browser_wide)} cannot differ between contexts of one browser: '
            'pass them to the launch instead. A context carries '
            f'{", ".join(sorted(CONTEXT_IDENTITY_KEYS))} and the {", ".join(CONTEXT_IDENTITY_PREFIXES)} keys; '
            'its locale is the `locale` option.'
        )
    cores = overrides.get('navigator.hardwareConcurrency')
    if hardware_concurrency and cores is not None and cores != hardware_concurrency:
        raise ValueError(
            f'navigator.hardwareConcurrency {cores}: this browser runs on {hardware_concurrency} cores, '
            'which a page can measure whatever a context claims. Launch another browser for another count.'
        )
    for key in ('webrtc:ipv4', 'webrtc:ipv6'):
        if key in overrides:
            validate_ip(overrides[key])
    fonts = overrides.get('fonts')
    if fonts is not None and not (isinstance(fonts, list) and all(isinstance(f, str) for f in fonts)):
        raise ValueError(f'fonts: {fonts!r} is not a list of font family names')
    if 'voices' in overrides:
        from .utils import validate_voices

        validate_voices(overrides['voices'])


def _json_kind(value: Any) -> str:
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, (int, float)):
        return 'number'
    return type(value).__name__


def _check_override_types(config: Dict[str, Any], overrides: Dict[str, Any]) -> None:
    """An override replaces a value of its own type: a list of fonts with a
    list, a count with a whole number."""
    for key, value in overrides.items():
        if key not in config:
            continue
        old = config[key]
        if _json_kind(value) != _json_kind(old) or (isinstance(old, int) and isinstance(value, float)
                                                    and not isinstance(old, bool)):
            raise ValueError(f'{key}: {value!r} is not a {type(old).__name__} like {old!r}')


def _check_os_agrees(config: Dict[str, Any]) -> None:
    """A user agent and a platform of two OSes are no device: refuse them rather
    than redraw one to match the other, which would override the caller."""
    from .utils import determine_ua_os

    ua_os = OS_NAMES[determine_ua_os(config['navigator.userAgent'])]
    platform_os = platform_to_os(config['navigator.platform'])
    if ua_os != platform_os:
        raise ValueError(
            f'navigator.userAgent describes {ua_os} but navigator.platform '
            f'{config["navigator.platform"]!r} describes {platform_os}: override both.'
        )


def _forget_derived(config: Dict[str, Any], before: Dict[str, Any], keep: Iterable[str],
                    locale_changed: bool) -> None:
    """Drop what was drawn from values that changed, so it is drawn again."""
    keep = set(keep)

    def drop(*keys: str, prefixes: Tuple[str, ...] = ()) -> None:
        for key in list(config):
            if (key in keys or key.startswith(prefixes)) and key not in keep:
                del config[key]

    if any(config.get(k) != before.get(k) for k in _MACHINE_KEYS):
        drop('fonts', 'voices', prefixes=('webGl:', 'webGl2:'))
        if config.get('navigator.userAgent') != before.get('navigator.userAgent'):
            drop('navigator.appVersion')
        if config.get('navigator.platform') != before.get('navigator.platform'):
            drop('navigator.oscpu')
    elif any(config.get(k) != before.get(k) for k in ('webGl:vendor', 'webGl:renderer')):
        # Another GPU reports its own limits, extensions and precisions.
        keep |= {'webGl:vendor', 'webGl:renderer'}
        drop(prefixes=('webGl:', 'webGl2:'))
    if locale_changed:
        drop('voices')


def _set_context_locale(config: Dict[str, Any], locale: str) -> None:
    """Playwright's form: a tag, or a language list whose first entry is the
    locale (per-context-consistency.patch)."""
    from .locales import Locale, normalize_locale, verify_locale

    primary = locale.split(',')[0].strip()
    if '-' in primary:
        parsed = normalize_locale(primary)
    else:
        verify_locale(primary)
        parsed = Locale(language=primary)
    for key in ('locale:language', 'locale:region', 'locale:script', 'locale:all'):
        config.pop(key, None)
    config['locale:language'] = parsed.language
    if parsed.region:
        config['locale:region'] = parsed.region
    if parsed.script:
        config['locale:script'] = parsed.script
    config['navigator.language'] = parsed.as_string
    if ',' in locale:
        config['locale:all'] = locale


def _context_locale(config: Dict[str, Any]) -> Optional[str]:
    """The locale a context is opened with: the list as given, else the tag."""
    return config.get('locale:all') or config.get('navigator.language')


def draw_context_identity(
    identity: Optional[Dict[str, Any]] = None,
    *,
    preset: Optional[Dict] = None,
    os: Optional[str] = None,
    ff_version: Optional[str] = None,
    locale: Optional[str] = None,
    timezone: Optional[str] = None,
    webrtc_ip: Optional[str] = None,
    geolocation: Optional[Dict[str, float]] = None,
    overrides: Optional[Dict[str, Any]] = None,
    webgl_config: Optional[Tuple[str, str]] = None,
    device_pixel_ratio: Optional[float] = None,
    hardware_concurrency: Optional[int] = None,
    i_know_what_im_doing: bool = False,
    phone_launch: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    A context's identity: `{"salt": str, "config": {...}}`, plain JSON a caller
    can store and pass back to replay the same identity. The salt is a decimal
    string, so it survives JSON in any language (it is 64 bits).

    Without `identity`, a new one is drawn as a launch draws one: fpgen's
    navigator, screen and window (or the preset's), then the fonts, voices, GPU
    and its WebGL tables, seeded by the identity's salt, then the launch's
    whole-identity repairs. With `identity`, its values are kept and nothing
    is drawn, except what depends on a value this call changes: another user
    agent, platform or screen is another machine, whose fonts, voices and GPU
    are drawn again from the same salt; another GPU brings its own WebGL
    tables; another locale draws the voices again.

    `overrides` sets context identity keys (CONTEXT_IDENTITY_KEYS, and the
    webGl: and webGl2: keys) before the dependent draws, so the
    rest of the identity is drawn to agree with them. A key every context of
    the browser shares raises ValueError.

    Parameters:
        locale: BCP-47 tag or a language list (Playwright's `locale`).
        timezone: IANA zone.
        webrtc_ip: The IPv4 or IPv6 address WebRTC reports.
        geolocation: {"latitude", "longitude"[, "accuracy"]}.
        webgl_config: The (vendor, renderer) a drawn identity claims.
        device_pixel_ratio: The pixel ratio the browser renders at, which an
            Android identity's device must have (a phone launch's), and a
            drawn desktop identity takes.
        hardware_concurrency: The cores the browser reports, which a page can
            measure whatever the context claims (fix_hardware_concurrency).
        i_know_what_im_doing: Silences the warning that a phone takes its
            voices and GPU from the Linux pools, and the warning for overrides.
        phone_launch: False when `device_pixel_ratio` is a desktop launch's
            display scale (launch_machine). A phone context then renders at
            its own device's ratio (Playwright's deviceScaleFactor), as on a
            launch at the host's scale: no phone has a desktop's 1.25 or 1.5.
    """
    # The ratio a phone identity must have: a phone launch's.
    phone_ratio = None if phone_launch is False else device_pixel_ratio
    overrides = dict(overrides or {})
    drop_audio_seed(overrides)
    _check_overrides(overrides, hardware_concurrency)
    if overrides:
        LeakWarning.warn('context_overrides', i_know_what_im_doing)

    if identity is not None:
        salt = int(identity['salt'])
        before = dict(identity['config'])
        config = dict(before)
        # The device it was drawn as, which this browser must be able to be.
        _check_overrides({k: before[k] for k in ('navigator.hardwareConcurrency',)
                          if k in before and k not in overrides}, hardware_concurrency)
    else:
        before = None
        if preset is not None:
            # As a launch from a preset dict: the same preset is the same identity.
            salt = identity_salt(preset)
            config = from_preset(preset, ff_version, salt=salt)
            # A recorded device renders at its own ratio (Playwright's deviceScaleFactor).
            if preset.get('screen', {}).get('devicePixelRatio'):
                config['window.devicePixelRatio'] = preset['screen']['devicePixelRatio']
        else:
            salt = identity_salt()
            # On a phone launch, a phone renders at the launch's pixel ratio
            # whatever the context claims (layout.css.devPixelsPerPx is the
            # whole browser's).
            fp = (_generate_android_fingerprint(phone_ratio)
                  if os == 'android' and phone_ratio else generate_fingerprint(os=os))
            config = from_fpgen(fp, ff_version)
            # fpgen's Linux pool now and then pairs the Linux UA with a Windows
            # platform and oscpu, which launch_options() corrects too.
            if 'Linux' in str(config.get('navigator.userAgent', '')):
                fix_navigator_arch(config, 'lin')
            if is_mobile_config(config):
                config['window.devicePixelRatio'] = fp['window'].get('devicePixelRatio')
            elif device_pixel_ratio:
                # The page renders at the launch's layout.css.devPixelsPerPx, so
                # the ratio moves to it, as a launch's does to a caller's scale.
                config['window.devicePixelRatio'] = fp['window'].get('devicePixelRatio') or device_pixel_ratio
                coherence.repair_device_pixel_ratio(
                    config, OS_KEYS[platform_to_os(config.get('navigator.platform', ''))], device_pixel_ratio)
            # This path has no real display to reconcile against.
            raise_screen_to_modern_floor(config)

    old_locale = _context_locale(config)
    if locale:
        _set_context_locale(config, locale)
    if timezone:
        config['timezone'] = timezone
    if webrtc_ip:
        validate_ip(webrtc_ip)
        config.pop('webrtc:ipv4', None)
        config.pop('webrtc:ipv6', None)
        config['webrtc:ipv4' if valid_ipv4(webrtc_ip) else 'webrtc:ipv6'] = webrtc_ip
    if geolocation:
        for key in ('latitude', 'longitude', 'accuracy'):
            config.pop(f'geolocation:{key}', None)
            if key in geolocation:
                config[f'geolocation:{key}'] = geolocation[key]
    _check_override_types(config, overrides)
    drawn_window = {k: config.get(k) for k in WINDOW_SIZE_KEYS}
    config.update(overrides)
    fit_window_to_caller(config, overrides, drawn_window)
    ratio = config.get('window.devicePixelRatio')
    if phone_ratio and is_mobile_config(config) and ratio is not None and ratio != phone_ratio:
        raise ValueError(
            f'window.devicePixelRatio {ratio}: this phone launch renders at {phone_ratio} '
            '(layout.css.devPixelsPerPx is the whole browser\'s). Launch another browser for another ratio.'
        )
    if before is not None:
        _forget_derived(config, before, overrides, _context_locale(config) != old_locale)
    if {'navigator.userAgent', 'navigator.platform'} & overrides.keys():
        _check_os_agrees(config)
    if hardware_concurrency:
        config['navigator.hardwareConcurrency'] = hardware_concurrency

    _complete_context_identity(config, salt, os, webgl_config, set(overrides), hardware_concurrency,
                               device_pixel_ratio)
    return {'salt': str(salt), 'config': config}


def _complete_context_identity(
    config: Dict[str, Any],
    salt: int,
    os: Optional[str],
    webgl_config: Optional[Tuple[str, str]],
    overridden: Set[str],
    hardware_concurrency: Optional[int],
    device_pixel_ratio: Optional[float],
) -> None:
    """Draw what the identity lacks, from its salt, and repair it as a launch does."""
    from .webgl import sample_webgl_for_screen, webgl_for_gpu

    if 'navigator.appVersion' not in config:
        _set_app_version(config)
    if 'navigator.oscpu' not in config:
        oscpu = oscpu_for_platform(config.get('navigator.platform', ''))
        if oscpu:
            config['navigator.oscpu'] = oscpu

    os_name = platform_to_os(config.get('navigator.platform', ''))
    target_os = POOL_KEYS.get(os or '') or OS_KEYS[os_name]
    mobile = is_mobile_config(config)
    key = config.get('navigator.userAgent')
    seed = identity_seed(config, salt)

    if 'fonts' not in config:
        fonts = android_fonts() if mobile else _draw_fonts(os_name, seed, "the browser's launch-time fonts", key)
        if fonts is not None:
            config['fonts'] = fonts
    if 'voices' not in config and 'voices:speechd' not in config:
        voices = _draw_voices(os_name, seed, "the browser's launch-time voices", key,
                              config.get('navigator.language'))
        if voices is not None:
            config.update(voices)

    if not (config.get('webGl:vendor') and config.get('webGl:renderer')):
        if webgl_config:
            config.update(webgl_for_gpu(target_os, *webgl_config, seed=seed))
        elif mobile:
            config['webGl:vendor'], config['webGl:renderer'] = android_gpu(seed)
        else:
            # The GPU agrees with the screen and cores, as at launch (#729).
            config.update(sample_webgl_for_screen(
                target_os, config.get('screen.width'), config.get('screen.height'),
                seed=seed, cores=config.get('navigator.hardwareConcurrency'),
            ))
    elif not mobile and not any(k.startswith(('webGl:parameters', 'webGl:supportedExtensions')) for k in config):
        # A named GPU reports that GPU's limits, not the launch's.
        config.update(webgl_for_gpu(target_os, config['webGl:vendor'], config['webGl:renderer'], seed=seed))
    config.pop('webGl2Enabled', None)

    # The whole-identity repairs launch_options() applies, so the context
    # reports what a relaunch with its identity does. What the caller set wins.
    pinned = {k: config[k] for k in overridden if k in config}
    ratio = config.get('window.devicePixelRatio')
    if ratio and (mobile or ratio == device_pixel_ratio):
        # A phone's ratio is its device's, and either is the one the launch
        # renders at; the desktop display modes coherence knows do not apply.
        pinned['window.devicePixelRatio'] = ratio
    coherence.apply(config, target_os)
    config.update(pinned)
    # The browser's own cores win: a page measures them whatever the context claims.
    if hardware_concurrency:
        config['navigator.hardwareConcurrency'] = hardware_concurrency

    # The window the identity claims, fitted to the screen the browser reports
    # for it as launch_options() fits the launch's.
    follow_baseline_protection(config, OS_KEYS[os_name])
    clamp_window_dimensions(config)
    clamp_window_position(config)
    # Unset, a launch reports where its window is: 0, 0 for an unplaced one.
    for k in ('window.screenX', 'window.screenY'):
        config[k] = config.get(k) or 0


def render_context_identity(
    identity: Dict[str, Any],
    ff_version: Optional[str] = None,
    i_know_what_im_doing: bool = False,
) -> Dict[str, Any]:
    """The init script and Playwright context options that put `identity` on a
    context. Draws nothing: the same identity always renders the same."""
    config = dict(identity['config'])
    if ff_version and config.get('navigator.userAgent'):
        # A stored identity opened on a newer browser claims that browser.
        ua = re.sub(r'Firefox/\d+\.0', f'Firefox/{ff_version}.0', config['navigator.userAgent'])
        config['navigator.userAgent'] = re.sub(r'rv:\d+\.0', f'rv:{ff_version}.0', ua)
    mobile = is_mobile_config(config)

    init_script = _build_init_script({
        'navigatorPlatform': config.get('navigator.platform'),
        'navigatorOscpu': config.get('navigator.oscpu'),
        'navigatorUserAgent': config.get('navigator.userAgent'),
        'navigatorAppVersion': config.get('navigator.appVersion'),
        'hardwareConcurrency': config.get('navigator.hardwareConcurrency'),
        'webglVendor': config.get('webGl:vendor'),
        'webglRenderer': config.get('webGl:renderer'),
        'screenWidth': config.get('screen.width'),
        'screenHeight': config.get('screen.height'),
        'screenColorDepth': config.get('screen.colorDepth'),
        'windowX': config.get('window.screenX', 0),
        'windowY': config.get('window.screenY', 0),
        'timezone': config.get('timezone'),
        'fontList': config.get('fonts'),
        'speechVoices': (
            {'speechd': config['voices:speechd']} if 'voices:speechd' in config else config.get('voices')
        ),
        'webrtcIP': [config[k] for k in ('webrtc:ipv4', 'webrtc:ipv6') if config.get(k)],
        'webglConfig': {
            k: v for k, v in config.items()
            if k.startswith(('webGl:', 'webGl2:')) and k not in ('webGl:vendor', 'webGl:renderer')
        },
    })

    # Playwright context options that must be set at context creation
    context_options: Dict[str, Any] = {}
    if config.get('navigator.userAgent'):
        context_options['user_agent'] = config['navigator.userAgent']
    sw, sh = config.get('screen.width'), config.get('screen.height')
    if mobile:
        # The launch-wide `mobile` switch cannot differ per context, but
        # Playwright's own options reach the same places through Juggler:
        # hasTouch gives the touch-only pointer and touch events, isMobile the
        # meta viewport (Responsive Design Mode, for an Android UA only).
        context_options['has_touch'] = True
        if firefox_accepts_is_mobile():
            context_options['is_mobile'] = True
        LeakWarning.warn('mobile_resources', i_know_what_im_doing)
        if sw and sh:
            # Juggler reads the screen size to report screen.orientation.
            context_options['screen'] = {'width': sw, 'height': sh}
    if config.get('window.devicePixelRatio'):
        context_options['device_scale_factor'] = config['window.devicePixelRatio']
    if sw and sh:
        # Juggler sizes the real window to this viewport plus the browser's
        # chrome, and outerWidth/outerHeight report that window. The config
        # claims the same inner size, so a relaunch with it reports this page.
        viewport = {
            'width': config.get('window.outerWidth') or sw,
            'height': (config.get('window.outerHeight') or sh) - BROWSER_CHROME_HEIGHT,
        }
        context_options['viewport'] = viewport
        if not mobile:
            config['window.innerWidth'] = viewport['width']
            config['window.innerHeight'] = viewport['height']
    if config.get('timezone'):
        context_options['timezone_id'] = config['timezone']
    if _context_locale(config):
        context_options['locale'] = _context_locale(config)
    if 'geolocation:latitude' in config and 'geolocation:longitude' in config:
        context_options['geolocation'] = {
            'latitude': config['geolocation:latitude'],
            'longitude': config['geolocation:longitude'],
            **({'accuracy': config['geolocation:accuracy']} if 'geolocation:accuracy' in config else {}),
        }
        context_options['permissions'] = ['geolocation']

    return {'init_script': init_script, 'context_options': context_options, 'config': config}


def generate_context_fingerprint(
    preset: Optional[Dict] = None,
    os: Optional[str] = None,
    ff_version: Optional[str] = None,
    webrtc_ip: Optional[str] = None,
    timezone: Optional[str] = None,
    locale: Optional[str] = None,
    config_overrides: Optional[Dict[str, Any]] = None,
    webgl_config: Optional[Tuple[str, str]] = None,
    device_pixel_ratio: Optional[float] = None,
    hardware_concurrency: Optional[int] = None,
    i_know_what_im_doing: bool = False,
    identity: Optional[Dict[str, Any]] = None,
    geolocation: Optional[Dict[str, float]] = None,
    phone_launch: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Draw (or replay) a context identity and render it: a dict with
    `init_script`, `context_options` (Playwright options), `config` and
    `identity` (draw_context_identity's result, to store and replay).
    A launch's machine (launch_machine) passes as keyword arguments.
    """
    drawn = draw_context_identity(
        identity, preset=preset, os=os, ff_version=ff_version, locale=locale, timezone=timezone,
        webrtc_ip=webrtc_ip, geolocation=geolocation, overrides=config_overrides,
        webgl_config=webgl_config, device_pixel_ratio=device_pixel_ratio,
        hardware_concurrency=hardware_concurrency, i_know_what_im_doing=i_know_what_im_doing,
        phone_launch=phone_launch,
    )
    return {**render_context_identity(drawn, ff_version, i_know_what_im_doing), 'identity': drawn}


def _cast_to_properties(
    camoufox_data: Dict[str, Any],
    cast_enum: Dict[str, Any],
    bf_dict: Dict[str, Any],
    ff_version: Optional[str] = None,
) -> None:
    """
    Casts a generated fingerprint to Camoufox config properties.
    """
    for key, data in bf_dict.items():
        # Ignore non-truthy values
        if not data:
            continue
        # Get the associated Camoufox property
        type_key = cast_enum.get(key)
        if not type_key:
            continue
        # If the value is a dictionary, recursively recall
        if isinstance(data, dict):
            _cast_to_properties(camoufox_data, type_key, data, ff_version)
            continue
        # fpgen carries header values as a list of the values seen for that
        # header; a single one is the header itself, and the config wants the
        # string. More than one is ambiguous, so take none of them.
        if isinstance(data, list):
            if len(data) == 1 and isinstance(data[0], str):
                data = data[0]
            else:
                continue
        # Fix values that are out of bounds
        if type_key.startswith("screen.") and isinstance(data, int) and data < 0:
            data = 0
        # Replace the Firefox versions with ff_version
        if ff_version and isinstance(data, str):
            data = re.sub(r'(?<!\d)(1[0-9]{2})(\.0)(?!\d)', rf'{ff_version}\2', data)
        camoufox_data[type_key] = data


def handle_screenXY(camoufox_data: Dict[str, Any], fingerprint: Dict[str, Any]) -> None:
    """
    Helper method to set window.screenY based on the generated screenX value.
    """
    # Skip if manually provided
    if 'window.screenY' in camoufox_data:
        return
    screen = fingerprint.get('screen') or {}
    window = fingerprint.get('window') or {}
    # Default screenX to 0 if not provided
    screenX = window.get('screenX')
    if not screenX:
        camoufox_data['window.screenX'] = 0
        camoufox_data['window.screenY'] = 0
        return

    # If screenX is within [-50, 50], use the same value for screenY
    if screenX in range(-50, 51):
        camoufox_data['window.screenY'] = screenX
        return

    # The generator thinks the browser is windowed. Randomly generate a screenY.
    screenY = (screen.get('availHeight') or 0) - (window.get('outerHeight') or 0)
    if screenY == 0:
        camoufox_data['window.screenY'] = 0
    elif screenY > 0:
        camoufox_data['window.screenY'] = randrange(0, screenY)  # nosec
    else:
        camoufox_data['window.screenY'] = randrange(screenY, 0)  # nosec


def from_fpgen(fingerprint: Dict[str, Any], ff_version: Optional[str] = None) -> Dict[str, Any]:
    """
    Converts an fpgen fingerprint to a Camoufox config.
    """
    camoufox_data: Dict[str, Any] = {}
    _cast_to_properties(
        camoufox_data,
        cast_enum=FPGEN_DATA,
        bf_dict=fingerprint,
        ff_version=ff_version,
    )
    handle_screenXY(camoufox_data, fingerprint)
    _set_app_version(camoufox_data)

    return camoufox_data


def handle_window_size(fp: Dict[str, Any], outer_width: int, outer_height: int) -> None:
    """
    Helper method to set a custom outer window size, and center it in the screen
    """
    screen = fp.setdefault('screen', {})
    window = fp.setdefault('window', {})

    # Center the window on the screen
    window['screenX'] = (window.get('screenX') or 0) + (
        (screen.get('width') or outer_width) - outer_width
    ) // 2
    window['screenY'] = ((screen.get('height') or outer_height) - outer_height) // 2

    # Update inner dimensions if set
    if window.get('innerWidth'):
        window['innerWidth'] = max(
            outer_width - (window.get('outerWidth') or 0) + window['innerWidth'], 0
        )
    if window.get('innerHeight'):
        window['innerHeight'] = max(
            outer_height - (window.get('outerHeight') or 0) + window['innerHeight'], 0
        )

    # Set outer dimensions
    window['outerWidth'] = outer_width
    window['outerHeight'] = outer_height


_ANDROID_DEVICES: Optional[Dict[str, Any]] = None


def _android_devices() -> Dict[str, Any]:
    global _ANDROID_DEVICES
    if _ANDROID_DEVICES is None:
        with open(Path(__file__).parent / 'android-devices.json', 'rb') as f:
            _ANDROID_DEVICES = json.load(f)
    return _ANDROID_DEVICES


def android_gpu(seed: Optional[int] = None) -> Tuple[str, str]:
    """A recorded Firefox for Android GPU (android-devices.json `gpus`), drawn
    by its weight. fpgen records no phone GPUs, so only the two strings are a
    phone's: every other WebGL parameter is the host's."""
    gpus = _android_devices()['gpus']
    gpu = Random(seed).choices(gpus, weights=[g['weight'] for g in gpus])[0]
    return gpu['vendor'], gpu['renderer']


def android_gpus() -> FrozenSet[Tuple[str, str]]:
    return frozenset((g['vendor'], g['renderer']) for g in _android_devices()['gpus'])


def _generate_android_fingerprint(device_pixel_ratio: Optional[float] = None) -> Dict[str, Any]:
    """A Firefox for Android phone, in fpgen's fingerprint shape.

    The screen and window are one recorded device's, drawn by its weight. The
    whole screen is available, as Firefox for Android reports it. With
    `device_pixel_ratio`, only a device that renders at it.
    """
    android = _android_devices()
    devices = [
        d for d in android['devices']
        if device_pixel_ratio is None or math.isclose(d['window']['devicePixelRatio'], device_pixel_ratio)
    ]
    if not devices:
        raise ValueError(f'No recorded phone has a device pixel ratio of {device_pixel_ratio}')
    device = choices(devices, weights=[d['weight'] for d in devices])[0]  # nosec
    screen = device['screen']
    return {
        'navigator': dict(android['navigator']),
        'screen': {
            **screen,
            'pixelDepth': screen['colorDepth'],
            'availWidth': screen['width'],
            'availHeight': screen['height'],
            'availLeft': 0,
            'availTop': 0,
        },
        'window': {**device['window'], 'screenX': 0, 'screenY': 0},
    }


def generate_fingerprint(
    window: Optional[Tuple[int, int]] = None,
    screen: Optional[Screen] = None,
    os: Optional[Any] = None,
    **conditions: Any,
) -> Dict[str, Any]:
    """
    Generates a Firefox fingerprint with fpgen.

    `screen` bounds the generated screen; `window` overrides the outer window
    size afterwards. `os` is Camoufox's name for the platform ('linux', 'macos',
    'windows', 'android', or several); anything else is passed to fpgen as a
    condition. fpgen has no Firefox for Android, so 'android' draws a phone from
    android-devices.json, and a list naming it picks one OS uniformly first.
    """
    names = ([os] if isinstance(os, str) else list(os)) if os else []
    if 'android' in names:
        names = [choice(names)]  # nosec
    if names == ['android']:
        fingerprint = _generate_android_fingerprint()
    else:
        if names:
            try:
                resolved = [_FPGEN_OS[str(n).lower()] for n in names]
            except KeyError as exc:
                raise ValueError(f'Unknown OS for fingerprint generation: {exc.args[0]!r}') from None
            # fpgen takes one value or a predicate, not a list of alternatives.
            conditions['os'] = resolved[0] if len(resolved) == 1 else (lambda v: v in set(resolved))
        screen_conditions = screen.as_conditions() if screen is not None else {}
        try:
            fingerprint = _generator().generate(browser='Firefox', **conditions, **screen_conditions)
        except Exception as exc:  # fpgen.exceptions.InvalidConstraints
            if not screen_conditions or type(exc).__name__ != 'InvalidConstraints':
                raise
            # The screen bound is best-effort: a display the model has nothing to
            # fit (a 1x1 Xvfb, a small panel) must not stop generation, and
            # clamp_screen_to_display() still bounds the result afterwards.
            fingerprint = _generator().generate(browser='Firefox', **conditions)

    if window:  # User-specified outer window size
        handle_window_size(fingerprint, *window)
    return fingerprint


if __name__ == "__main__":
    from pprint import pprint

    fp = generate_fingerprint()
    pprint(from_fpgen(fp))
