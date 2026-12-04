/**
 * The identity layer: fpgen fingerprints and real presets turned into a
 * Camoufox config, the per-identity draws (fonts, voices, media devices, GPU)
 * and the geometry / arch corrections applied on top of both.
 *
 * TypeScript twin of python/src/camoufox/fingerprints.py. Every seeded draw is
 * bit-for-bit the Python one -- `random.Random(seed)` is the python-random package, and
 * identitySalt() hashes the same orjson bytes -- so one config and salt
 * present one identity whichever launcher built it. Unseeded Python draws
 * (`random.randint`, `random.choice`) go through python-random's
 * module-level functions, the twin of Python's module-level generator.
 */
import { createHash, randomBytes } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { generate, InvalidConstraints } from "fpgen-js";
import * as random from "python-random";
import * as coherence from "./coherence.js";
import {
	BROWSER_CHROME_HEIGHT,
	hardwareCpu,
	intelMacCores,
	isMobileConfig,
} from "./coherence.js";
import {
	supported as cpuAffinitySupported,
	hostCoreCount,
} from "./cpu_affinity.js";
import { validateIP, validIPv4 } from "./ip.js";
import { Locale, normalizeLocale, verifyLocale } from "./locales.js";
import { LAUNCHER_CONSTANTS, LOCAL_DATA, loadDataFile } from "./paths.js";
import { pkgmanDeps } from "./pkgman.js";
import {
	comparePyStr,
	crc32,
	isPlainObject,
	isPyError,
	KeyError,
	num,
	orjsonDumps,
	pyRepr,
	pyStr,
	pySum,
	pySumFloats,
	pyTruthy,
	ValueError,
} from "./pycompat.js";
import { determineUaOs, OS_NAMES, validateVoices } from "./utils.js";
import {
	FallbackWarning,
	LeakWarning,
	loadWarnings,
	warn,
} from "./warnings.js";
import { sampleWebglForScreen, type TargetOS, webglForGpu } from "./webgl.js";

export type { TargetOS } from "./webgl.js";

type Config = Record<string, any>;

export const SUPPORTED_OS = ["linux", "macos", "windows"] as const;
export type SupportedOS = (typeof SUPPORTED_OS)[number];

/**
 * The pools each OS draws its voices and GPU from. Firefox for Android takes
 * the Linux ones: fpgen records no phone voices or GPUs. Its fonts are the
 * fixed Android set (ANDROID_FONTS), rendered from the Linux bundle.
 */
export const POOL_KEYS: Readonly<Record<string, TargetOS>> = {
	macos: "mac",
	windows: "win",
	linux: "lin",
	android: "lin",
};

/** The fpgen -> Camoufox config mapping. */
export const FPGEN_DATA: Readonly<Record<string, Record<string, string>>> =
	loadDataFile("fpgen.yml");
// fpgen's OS names, from Camoufox's.
export const FPGEN_OS: Readonly<Record<string, string>> = {
	lin: "Linux",
	linux: "Linux",
	mac: "macOS",
	macos: "macOS",
	win: "Windows",
	windows: "Windows",
};

/** Python dict.get(key, default): the default only when the key is absent. */
function get(config: Config, key: string, dflt: any = undefined): any {
	return Object.hasOwn(config, key) ? config[key] : dflt;
}

function isNone(value: unknown): boolean {
	return value === null || value === undefined;
}

// ---------------------------------------------------------------------------
// Screen
// ---------------------------------------------------------------------------

export interface ScreenBounds {
	minWidth?: number | null;
	maxWidth?: number | null;
	minHeight?: number | null;
	maxHeight?: number | null;
}

/**
 * A bound on the screen a generated fingerprint may claim (the twin of the
 * Python dataclass that replaced browserforge's Screen).
 */
export class Screen {
	minWidth: number | null;
	maxWidth: number | null;
	minHeight: number | null;
	maxHeight: number | null;

	constructor({
		minWidth = null,
		maxWidth = null,
		minHeight = null,
		maxHeight = null,
	}: ScreenBounds = {}) {
		this.minWidth = minWidth;
		this.maxWidth = maxWidth;
		this.minHeight = minHeight;
		this.maxHeight = maxHeight;
	}

	/** The bound as fpgen conditions: a predicate per field. */
	asConditions(): Record<string, (value: unknown) => boolean> {
		const conditions: Record<string, (value: unknown) => boolean> = {};
		const {
			minWidth: loW,
			maxWidth: hiW,
			minHeight: loH,
			maxHeight: hiH,
		} = this;
		const within = (v: unknown, lo: number | null, hi: number | null) =>
			typeof v === "number" &&
			Number.isInteger(v) &&
			(lo === null || v >= lo) &&
			(hi === null || v <= hi);
		if (loW !== null || hiW !== null)
			conditions["screen.width"] = (w) => within(w, loW, hiW);
		if (loH !== null || hiH !== null)
			conditions["screen.height"] = (h) => within(h, loH, hiH);
		return conditions;
	}

	/** dataclasses.asdict(), with the Python field names (for identitySalt). */
	toPyDict(): Record<string, number | null> {
		return {
			min_width: this.minWidth,
			max_width: this.maxWidth,
			min_height: this.minHeight,
			max_height: this.maxHeight,
		};
	}
}

// ---------------------------------------------------------------------------
// Presets
// ---------------------------------------------------------------------------

export interface Preset {
	navigator?: Record<string, any>;
	screen?: Record<string, any>;
	webgl?: Record<string, any>;
	timezone?: string;
	fonts?: string[];
	speechVoices?: Array<string | VoiceObject>;
	[key: string]: any;
}

export interface PresetBundle {
	presets?: Partial<Record<SupportedOS, Preset[]>>;
	[key: string]: any;
}

export const PRESETS_FILE = path.join(LOCAL_DATA, "fingerprint-presets.json");
export const PRESETS_V150_FILE = path.join(
	LOCAL_DATA,
	"fingerprint-presets-v150.json",
);
/** Firefox major version at which the v150 preset bundle becomes preferred. */
export const PRESETS_V150_MIN_FF = 149;
const PRESETS_CACHE = new Map<string, PresetBundle>();

// ---------------------------------------------------------------------------
// Fonts
// ---------------------------------------------------------------------------

// CreepJS OS marker fonts used for OS detection (see fingerprints.py).
export const MACOS_MARKER_FONTS: readonly string[] =
	LAUNCHER_CONSTANTS.markerFonts.mac;
export const LINUX_MARKER_FONTS: readonly string[] =
	LAUNCHER_CONSTANTS.markerFonts.lin;
export const WINDOWS_MARKER_FONTS: readonly string[] =
	LAUNCHER_CONSTANTS.markerFonts.win;

/** Add any missing marker fonts to the font list (in place). */
function ensureMarkerFonts(fonts: string[], markers: readonly string[]): void {
	const existing = new Set(fonts);
	for (const m of markers) {
		if (!existing.has(m)) fonts.push(m);
	}
}

let osFontsCache: Record<string, string[]> | null = null;

/** The full OS font lists (fonts.json). */
export function loadOsFonts(): Record<string, string[]> {
	osFontsCache ??= loadDataFile<Record<string, string[]>>("fonts.json");
	return osFontsCache;
}

// The OS BASE font sets that must always be reported: every family a real
// machine of that OS ships by default, intersected with fonts.json (see
// fingerprints.py for the sources). essential-fonts.json is the file
// pythonlib reads, so the two launchers cannot disagree on them.
const ESSENTIAL_FONTS = loadDataFile<Record<"win" | "mac" | "lin", string[]>>(
	"essential-fonts.json",
);
export const ESSENTIAL_FONTS_MACOS: readonly string[] = ESSENTIAL_FONTS.mac;
export const ESSENTIAL_FONTS_WINDOWS: readonly string[] = ESSENTIAL_FONTS.win;
export const ESSENTIAL_FONTS_LINUX: readonly string[] = ESSENTIAL_FONTS.lin;

/**
 * Fonts only a Windows 11 base has: a Windows identity whose font list
 * contains them presents Windows 11, and the rest of the identity must agree.
 */
export const WINDOWS_11_MARKER_FONTS: ReadonlySet<string> = new Set(
	LAUNCHER_CONSTANTS.windows11MarkerFonts,
);

/**
 * The entropy that makes identitySeed() belong to ONE identity.
 *
 * Pass whatever the caller pinned the identity with -- an fpgen fingerprint,
 * a preset, the caller's own config -- for a salt that is stable across
 * launches of that identity; pass nothing for a fresh, random one. The salt
 * is the first 8 bytes (big-endian) of the SHA-256 of the orjson
 * serialization with sorted keys, exactly as Python computes it, so a pinned
 * identity draws the same fonts, voices, GPU and noise seeds in both
 * launchers. (Integral floats and integers above 2**53 only hash like
 * Python's when they arrive as PyFloat / bigint -- see pycompat.parsePyJson.)
 */
export function identitySalt(pinned?: unknown): bigint {
	if (pinned === null || pinned === undefined) {
		return randomBytes(8).readBigUInt64BE(0);
	}
	const blob = Buffer.from(orjsonDumps(pinned), "utf-8");
	return createHash("sha256").update(blob).digest().readBigUInt64BE(0);
}

/** The browser's version in a UA: "rv:158.0" and "Firefox/158.0". */
const UA_VERSION = /(rv:|Firefox\/)[0-9][0-9.]*/g;

/**
 * The UA with the browser's version taken out, for identitySeed(). A saved
 * identity on a newer browser claims the new engine version and nothing else
 * changes, so the seed must not move with it (Python: versionless_ua).
 */
export function versionlessUa(userAgent: string): string {
	return userAgent.replace(UA_VERSION, "$1");
}

/**
 * A seed for the per-identity draws: a pure function of the presented
 * identity (UA without its version, platform, screen, cores) and its salt --
 * zlib.crc32 of the values' Python str() joined by "|".
 */
export function identitySeed(
	config: Config,
	salt: number | bigint = 0,
): number {
	const parts = [
		versionlessUa(pyStr(get(config, "navigator.userAgent", ""))),
		pyStr(get(config, "navigator.platform", "")),
		pyStr(get(config, "screen.width", "")),
		pyStr(get(config, "screen.height", "")),
		pyStr(get(config, "navigator.hardwareConcurrency", "")),
		// not the GPU: it is sampled after the font draw in launchOptions
		pyStr(salt),
	];
	return crc32(parts.join("|"));
}

/**
 * audio:seed is gone: the browser renders audio as stock Firefox does. A
 * caller's seed is dropped with a warning rather than sent to a browser that
 * would noise with it (a released one) or ignore it (this one).
 */
export function dropAudioSeed(config: Record<string, unknown>): void {
	if ("audio:seed" in config) {
		delete config["audio:seed"];
		warn(loadWarnings().audio_seed_removed, "FutureWarning");
	}
}

/** A seeded generator for a draw, or a fresh OS-seeded one when unseeded. */
function rng(seed: number | bigint | null | undefined): random.Random {
	return new random.Random(seed ?? null);
}

interface FontUnit {
	id: string;
	kind: "bundle" | "alacarte" | string;
	prob?: number;
	fonts: string[];
	requiresLocale?: string;
	sizes?: Array<{ n: number; w: number }>;
}

interface FontBase {
	id: string;
	weight?: number;
	fonts: string[];
}

let fontGroupsCache: Record<string, FontUnit[]> | null = null;

/** The addition units per OS (font-groups.json), each with its own probability. */
function loadFontGroups(): Record<string, FontUnit[]> {
	if (!fontGroupsCache) {
		try {
			fontGroupsCache =
				loadDataFile<Record<string, FontUnit[]>>("font-groups.json");
		} catch (e) {
			if (!isPyError(e, "OSError", "ValueError")) throw e;
			FallbackWarning.warn(
				"Reading font-groups.json",
				"an OS-version base with no font additions",
				e,
			);
			fontGroupsCache = {};
		}
	}
	return fontGroupsCache;
}

let fontBasesCache: Record<string, FontBase[]> | null = null;

/** The OS-version bases per OS (font-bases.json), drawn entire by weight. */
function loadFontBases(): Record<string, FontBase[]> {
	if (!fontBasesCache) {
		try {
			fontBasesCache =
				loadDataFile<Record<string, FontBase[]>>("font-bases.json");
		} catch (e) {
			if (!isPyError(e, "OSError", "ValueError")) throw e;
			FallbackWarning.warn(
				"Reading font-bases.json",
				"only the always-present core fonts as its OS base",
				e,
			);
			fontBasesCache = {};
		}
	}
	return fontBasesCache;
}

/**
 * Draw the OS version a machine runs (a font-bases.json entry) by its
 * real-world weight (`_pick_release`). It is the identity's first draw, so the
 * font list and the voice list, drawn from the same seed, land on the same
 * version.
 */
function pickRelease(osKey: string, r: random.Random): any | null {
	const bases = loadFontBases()[osKey] ?? [];
	if (!bases.length) return null;
	const roll = r.random();
	let cumulative = 0.0;
	for (const base of bases) {
		cumulative += base.weight ?? 0.0;
		if (roll < cumulative) return base;
	}
	return bases[bases.length - 1];
}

function localeMatches(
	locale: string | null | undefined,
	required: string,
): boolean {
	return (locale ?? "").toLowerCase().startsWith(required.toLowerCase());
}

/** The additions this machine has, each unit judged on its own probability. */
function drawUnits(
	osKey: string,
	r: random.Random,
	exclude: Set<string>,
	locale?: string | null,
): string[] {
	const out: string[] = [];
	for (const unit of loadFontGroups()[osKey] ?? []) {
		const required = unit.requiresLocale;
		if (required && !localeMatches(locale, required)) continue;
		if (r.random() >= (unit.prob ?? 0.0)) continue;
		let members = unit.fonts.filter((f) => !exclude.has(f));
		if (!members.length) continue;
		if (unit.kind === "alacarte") {
			const sizes = unit.sizes?.length
				? unit.sizes
				: [{ n: members.length, w: 1.0 }];
			const roll = r.random() * pySumFloats(sizes.map((s) => s.w));
			let cumulative = 0.0;
			let count = sizes[sizes.length - 1].n;
			for (const size of sizes) {
				cumulative += size.w;
				if (roll < cumulative) {
					count = size.n;
					break;
				}
			}
			count = Math.max(1, Math.min(count, members.length));
			members = r.sample(members, count);
		}
		out.push(...members);
	}
	return out;
}

/** Whether the host itself ships the OS-version font variant (native identities only). */
function hostHasVariantFonts(targetOs: string): boolean {
	if (targetOs !== "windows") return false;
	const fontsDir = path.join(process.env.WINDIR || "C:\\Windows", "Fonts");
	// SegUIVar.ttf is Segoe UI Variable: on every Windows 11 and on no Windows 10.
	return fs.existsSync(path.join(fontsDir, "SegUIVar.ttf"));
}

const OS_TO_KEY: Readonly<Record<string, TargetOS>> = {
	macos: "mac",
	windows: "win",
	linux: "lin",
};

function osKeyOf(targetOs: string): TargetOS {
	return OS_TO_KEY[targetOs] ?? "mac";
}

/**
 * The font list of one plausible machine of the given OS
 * (`_generate_random_font_subset`): one OS-version base by weight, never
 * subsetted, then each addition unit at its own measured probability, then
 * the marker fonts.
 *
 * @param locale gates the units the manifest marks `requiresLocale`.
 * @param native the identity is the host's own OS (macOS / Windows), where the
 *   real system fonts are used: only the OS base is claimed.
 */
export function generateRandomFontSubset(
	targetOs: string,
	seed?: number | bigint | null,
	native = false,
	locale?: string | null,
): string[] {
	const r = rng(seed);
	const osFontsData = loadOsFonts();
	const osKey = osKeyOf(targetOs);
	const fullList = osFontsData[osKey] ?? osFontsData.mac ?? [];

	let essential: Set<string>;
	let markers: readonly string[];
	if (targetOs === "windows") {
		essential = new Set(ESSENTIAL_FONTS_WINDOWS);
		markers = WINDOWS_MARKER_FONTS;
	} else if (targetOs === "linux") {
		essential = new Set(ESSENTIAL_FONTS_LINUX);
		markers = LINUX_MARKER_FONTS;
	} else {
		essential = new Set(ESSENTIAL_FONTS_MACOS);
		markers = MACOS_MARKER_FONTS;
	}

	if (native) {
		let result = fullList.filter((f) => essential.has(f));
		const full = new Set(fullList);
		result.push(
			...[...essential].filter((f) => !full.has(f)).sort(comparePyStr),
		);
		// A native identity may run on a Windows 10 host, which cannot render
		// the Windows 11 families the base carries.
		if (targetOs === "windows" && !hostHasVariantFonts(targetOs)) {
			result = result.filter((f) => !WINDOWS_11_MARKER_FONTS.has(f));
		}
		return result;
	}

	const release = pickRelease(osKey, r);
	let base: string[] = release ? [...release.fonts] : [];
	if (!base.length) base = fullList.filter((f) => essential.has(f));
	const result = [...base];
	const chosen = new Set(result);

	// The guaranteed floor underneath whichever base was drawn.
	for (const font of fullList) {
		if (essential.has(font) && !chosen.has(font)) {
			result.push(font);
			chosen.add(font);
		}
	}

	// Every addition unit on its own real-world probability, atomically.
	for (const font of drawUnits(osKey, r, chosen, locale)) {
		if (!chosen.has(font)) {
			result.push(font);
			chosen.add(font);
		}
	}

	ensureMarkerFonts(result, markers);
	return result;
}

// ---------------------------------------------------------------------------
// Voices
// ---------------------------------------------------------------------------

export interface VoiceObject {
	name: string;
	lang: string;
	voiceUri: string;
	isDefault: boolean;
	isLocalService: boolean;
}

// Real Firefox speechSynthesis URI prefixes per backend.
const VOICE_URI_PREFIX: Readonly<Record<string, string>> = {
	mac: "urn:moz-tts:osx:",
	win: "urn:moz-tts:sapi:",
	lin: "urn:moz-tts:speechd:",
};

export const MAC_NOVELTY_VOICES: ReadonlySet<string> = new Set(
	LAUNCHER_CONSTANTS.macNoveltyVoices,
);
export const MAC_ELOQUENCE_VOICES: ReadonlySet<string> = new Set(
	LAUNCHER_CONSTANTS.macEloquenceVoices,
);

let voiceUrisCache: Record<string, Record<string, string>> | null = null;

/** Real voiceURI per "Name|lang" as a stock browser reports it (voice-uris.json). */
function loadVoiceUris(): Record<string, Record<string, string>> {
	if (!voiceUrisCache) {
		try {
			voiceUrisCache =
				loadDataFile<Record<string, Record<string, string>>>("voice-uris.json");
		} catch {
			voiceUrisCache = {};
		}
	}
	return voiceUrisCache;
}

let voiceManifestsCache: Record<string, any> | null = null;

/** The per-OS installed-voice model (voice-manifests.json). */
function loadVoiceManifests(): Record<string, any> {
	voiceManifestsCache ??= loadDataFile<Record<string, any>>(
		"voice-manifests.json",
	);
	return voiceManifestsCache;
}

/** Stable dotted slug for mac/win URIs (shape-plausible, not catalog-exact). */
function voiceUriSlug(name: string): string {
	return name
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, ".")
		.replace(/^\.|\.$/g, "");
}

/** A voiceUri matching what real Firefox emits for the OS backend. */
export function voiceUri(osKey: string, name: string, lang: string): string {
	if (osKey === "lin") {
		// SpeechDispatcherService.cpp: NS_EscapeURL(name, OnlyNonASCII|Spaces)
		let escaped = "";
		for (const ch of name) {
			if (ch === " ") escaped += "%20";
			else if ((ch.codePointAt(0) as number) <= 0x7f) escaped += ch;
			else {
				for (const b of Buffer.from(ch, "utf-8")) {
					escaped += `%${b.toString(16).toUpperCase().padStart(2, "0")}`;
				}
			}
		}
		return `${VOICE_URI_PREFIX.lin}${escaped}?${lang}`;
	}
	if (osKey === "win") {
		// SapiService.cpp: the name and lang, verbatim.
		return `${VOICE_URI_PREFIX.win}${name}?${lang}`;
	}
	if (osKey === "mac") {
		const uri = loadVoiceUris().mac?.[`${name}|${lang}`];
		if (uri) return uri;
		const asciiName = name.normalize("NFKD").replace(/[^A-Za-z0-9]/g, "");
		if (MAC_NOVELTY_VOICES.has(name)) {
			return `${VOICE_URI_PREFIX.mac}com.apple.speech.synthesis.voice.${asciiName}`;
		}
		if (MAC_ELOQUENCE_VOICES.has(name)) {
			return `${VOICE_URI_PREFIX.mac}com.apple.eloquence.${lang}.${asciiName}`;
		}
		return `${VOICE_URI_PREFIX.mac}com.apple.voice.compact.${lang}.${asciiName}`;
	}
	return `${VOICE_URI_PREFIX[osKey] ?? ""}${voiceUriSlug(name)}`;
}

/** "Name:lang:type" -> [name, lang, type] (str.rsplit(':', 2)). */
function splitVoiceEntry(entry: string): [string, string, string] {
	const last = entry.lastIndexOf(":");
	const langsep = last < 0 ? -1 : entry.lastIndexOf(":", last - 1);
	if (last < 0 || langsep < 0) {
		throw new ValueError(
			`not enough values to unpack (voice entry ${JSON.stringify(entry)})`,
		);
	}
	return [
		entry.slice(0, langsep),
		entry.slice(langsep + 1, last),
		entry.slice(last + 1),
	];
}

function weightedPick<T extends Record<string, any>>(
	r: random.Random,
	items: T[],
	wkey = "w",
): T {
	const total = pySumFloats(items.map((i) => Number(i[wkey] ?? 0)));
	let x = r.random() * total;
	for (const i of items) {
		x -= Number(i[wkey] ?? 0);
		if (x <= 0) return i;
	}
	return items[items.length - 1];
}

function weightedSample<T>(
	r: random.Random,
	items: T[],
	k: number,
	weight: (x: T) => number,
): T[] {
	const pool = [...items];
	const out: T[] = [];
	while (pool.length && out.length < k) {
		const total = pySumFloats(pool.map(weight));
		let x = r.random() * total;
		let picked = false;
		for (const item of pool) {
			x -= weight(item);
			if (x <= 0) {
				out.push(item);
				pool.splice(pool.indexOf(item), 1);
				picked = true;
				break;
			}
		}
		if (!picked) out.push(pool.pop() as T);
	}
	return out;
}

function resolveDisplayPack(
	packs: Record<string, any>,
	fallback: string,
	locale?: string | null,
): string {
	const keys = Object.keys(packs);
	if (locale) {
		if (Object.hasOwn(packs, locale)) return locale;
		const lang = locale.split("-")[0].toLowerCase();
		for (const key of keys) {
			if (key.split("-")[0].toLowerCase() === lang) return key;
		}
	}
	return Object.hasOwn(packs, fallback) ? fallback : keys[0];
}

function codePointGreater(a: string, b: string): boolean {
	return comparePyStr(a, b) > 0;
}

/** A Linux identity's speech-dispatcher voices (`voices:speechd`). */
export interface SpeechdGrid {
	languages: Array<[string, string]>;
	variants: string[];
}

/**
 * The speech-dispatcher voice grid of the Ubuntu release the identity runs
 * (`_speechd_grid`).
 */
function speechdGrid(seed?: number | bigint | null): SpeechdGrid {
	const release = pickRelease("lin", rng(seed));
	const releases = loadVoiceManifests().lin.releases;
	return release
		? releases[release.id].speechd
		: (Object.values(releases)[0] as any).speechd;
}

/**
 * (name, lang) per voice in speech-dispatcher's order (`_speechd_voices`):
 * each language alone, then with every variant.
 */
export function speechdVoices(grid: SpeechdGrid): Array<[string, string]> {
	return grid.languages.flatMap(([name, lang]) => [
		[name, lang] as [string, string],
		...grid.variants.map((v) => [`${name}+${v}`, lang] as [string, string]),
	]);
}

/**
 * The identity's voices as the config keys the browser reads
 * (`draw_voice_config`): `voices` on macOS and Windows, `voices:speechd` on
 * Linux, whose ~15000 voices only fit in the environment as their grid.
 */
export function drawVoiceConfig(
	targetOs: string,
	locale?: string | null,
	seed?: number | bigint | null,
): Record<string, any> {
	if (osKeyOf(targetOs) === "lin")
		return { "voices:speechd": speechdGrid(seed) };
	return { voices: generateRandomVoiceSubset(targetOs, locale, seed) };
}

/**
 * The speech voice list for the given OS as MaskConfig voice objects
 * (`_generate_random_voice_subset`), following the measured per-OS model in
 * voice-manifests.json. Seeded by the identity so it always reports the same
 * list. macOS marks its system voice default; Windows and Linux mark none.
 */
export function generateRandomVoiceSubset(
	targetOs: string,
	locale?: string | null,
	seed?: number | bigint | null,
): VoiceObject[] {
	const r = rng(seed);
	const osKey = osKeyOf(targetOs);
	if (osKey === "lin") {
		return speechdVoices(speechdGrid(seed)).map(([name, lang]) => ({
			name,
			lang,
			voiceUri: voiceUri("lin", name, lang),
			isDefault: false,
			// SpeechDispatcherService registers voices as local only when one
			// is named "default"; espeak-ng has none.
			isLocalService: false,
		}));
	}
	const manifests = loadVoiceManifests();
	const manifest = pyTruthy(manifests[osKey])
		? manifests[osKey]
		: manifests.mac;
	if (manifest === undefined) throw new KeyError("'mac'");

	const out: string[] = [];
	const seen = new Set<string>();
	const add = (entries: string[] | null | undefined) => {
		for (const e of entries ?? []) {
			if (!seen.has(e)) {
				seen.add(e);
				out.push(e);
			}
		}
	};

	const legacy: string[] = [];
	const packs: Record<string, any> = pyTruthy(manifest.langPacks)
		? manifest.langPacks
		: {};

	const takePack = (pack: Record<string, any>) => {
		add(pack.oneCore);
		if (
			pyTruthy(pack.desktop) &&
			r.random() < Number(pyTruthy(pack.desktopProb) ? pack.desktopProb : 0)
		) {
			for (const e of pack.desktop as string[]) {
				if (!legacy.includes(e)) legacy.push(e);
			}
		}
	};

	add(manifest.base);
	const chosen = new Set<string>();
	if (Object.keys(packs).length) {
		const key = resolveDisplayPack(
			packs,
			pyTruthy(manifest.fallbackLocale) ? manifest.fallbackLocale : "en-US",
			locale,
		);
		chosen.add(key);
		takePack(packs[key]);
	}

	for (const addition of manifest.additions ?? []) {
		if (pyTruthy(addition.deferred)) continue;
		const req = addition.requiresLocale;
		if (pyTruthy(req) && !localeMatches(locale, req)) continue;
		if (r.random() >= Number(pyTruthy(addition.prob) ? addition.prob : 0))
			continue;
		const kind = addition.kind;
		if (kind === "bundle") {
			add(addition.voices);
		} else if (kind === "alacarte") {
			const sizes = pyTruthy(addition.sizes)
				? addition.sizes
				: [{ n: 1, w: 1 }];
			const k = Math.trunc(Number(weightedPick(r, sizes).n));
			for (const e of weightedSample<string>(
				r,
				addition.voices ?? [],
				k,
				() => 1.0,
			)) {
				if (!seen.has(e)) {
					seen.add(e);
					// a downloaded voice sits in its alphabetical place
					const el = e.toLowerCase();
					let idx = out.findIndex((v) => codePointGreater(v.toLowerCase(), el));
					if (idx < 0) idx = out.length;
					out.splice(idx, 0, e);
				}
			}
		} else if (kind === "groups" && Object.keys(packs).length) {
			const eligible = ((addition.groups ?? []) as string[]).filter(
				(g) => Object.hasOwn(packs, g) && !chosen.has(g),
			);
			if (!eligible.length) continue;
			const k = pyTruthy(addition.sizes)
				? Math.trunc(Number(weightedPick(r, addition.sizes).n))
				: eligible.length;
			const weight = (g: string) =>
				Number(pyTruthy(packs[g].weight) ? packs[g].weight : 0.01);
			for (const g of weightedSample(r, eligible, k, weight)) {
				chosen.add(g);
				takePack(packs[g]);
			}
		}
	}

	const voices = voiceObjects(osKey, [...out, ...legacy]);
	const systemVoice = manifest.systemVoice?.default;
	const def = voices.find((v) => v.name === systemVoice);
	if (def) def.isDefault = true;
	return voices;
}

function voiceObjects(osKey: string, entries: string[]): VoiceObject[] {
	return entries.map(splitVoiceEntry).map(([name, lang, vtype]) => ({
		name,
		lang,
		voiceUri: voiceUri(osKey, name, lang),
		isDefault: false,
		isLocalService: vtype === "local",
	}));
}

/**
 * Every voice the manifests record for these OSes, as the config keys the
 * browser registers beside the launch's own voices: `voices:pool` for voice
 * objects, `voices:pool:speechd` for each Ubuntu release's speech-dispatcher
 * grid. A context sees those its list names: the voices its draw took for its
 * locale and release, which the launch's draw need not have.
 */
export function voicePool(osKeys: Iterable<string>): {
	"voices:pool"?: VoiceObject[];
	"voices:pool:speechd"?: Record<string, any>[];
} {
	const manifests = loadVoiceManifests();
	const objects: VoiceObject[] = [];
	const grids: Record<string, any>[] = [];
	for (const osKey of osKeys) {
		const manifest = manifests[osKey];
		for (const release of Object.values(manifest.releases ?? {}) as any[]) {
			grids.push(release.speechd);
		}
		const entries: string[] = [...(manifest.base ?? [])];
		for (const pack of Object.values(manifest.langPacks ?? {}) as any[]) {
			entries.push(...(pack.oneCore ?? []), ...(pack.desktop ?? []));
		}
		for (const addition of manifest.additions ?? []) {
			entries.push(...(addition.voices ?? []));
		}
		objects.push(...voiceObjects(osKey, [...new Set(entries)]));
	}
	return {
		...(objects.length ? { "voices:pool": objects } : {}),
		...(grids.length ? { "voices:pool:speechd": grids } : {}),
	};
}

/**
 * Coerce a preset's `speechVoices` into MaskConfig voice objects: presets
 * store "Name:lang:type" strings, which MaskConfig drops. Objects pass through.
 */
export function normalizePresetVoices(
	voices: Array<string | VoiceObject>,
	targetOs: string,
): VoiceObject[] {
	const osKey = osKeyOf(targetOs);
	const result: VoiceObject[] = [];
	for (const entry of voices) {
		if (entry !== null && typeof entry === "object") {
			result.push(entry);
			continue;
		}
		const last = entry.lastIndexOf(":");
		if (last < 0) continue;
		const vtype = entry.slice(last + 1);
		const before = entry.slice(0, last);
		const langsep = before.lastIndexOf(":");
		if (langsep < 0) continue;
		const lang = before.slice(langsep + 1);
		const name = before.slice(0, langsep);
		if (!name || !lang) continue;
		result.push({
			name,
			lang,
			voiceUri: voiceUri(osKey, name, lang),
			isDefault: false,
			isLocalService: vtype === "local",
		});
	}
	if (result.length && !result.some((v) => v.isDefault))
		result[0].isDefault = true;
	return result;
}

// ---------------------------------------------------------------------------
// Hardware concurrency and navigator arch
// ---------------------------------------------------------------------------

/**
 * Logical CPUs this process may run on (affinity aware), as they were before
 * any launch pinned it: see cpu_affinity.hostCoreCount().
 */
export function hostCpuCount(): number | null {
	return hostCoreCount() || null;
}

/**
 * Core counts real desktop machines ship with, from the recorded fingerprint
 * corpus. 2 is excluded: no Apple Silicon part has 2 cores, and 85% of macOS
 * identities draw an Apple GPU (see fingerprints.py).
 */
export const PLAUSIBLE_CORE_COUNTS: readonly number[] =
	LAUNCHER_CONSTANTS.plausibleCoreCounts;

export interface HostCpu {
	/** Logical CPUs of the host (default: hostCpuCount()). */
	cpuCount?: number | null;
	/** Whether the host can pin processes to cores (default: cpu_affinity.supported()). */
	canPinHost?: boolean;
}

/**
 * navigator.hardwareConcurrency = the host's parallelism, snapped DOWN into
 * PLAUSIBLE_CORE_COUNTS -- or the fingerprint's own value (snapped, capped by
 * the host) when the browser can be pinned to that many cores.
 *
 * On an Intel Mac the count yields to the GPU: the GPU is read before this
 * runs, and a count no Mac with it reports would drop it (#1090). Apple
 * Silicon is snapped to its GPU by the apple-silicon-cores repair.
 *
 * @param canPin false when nothing will pin the browser (launchServer, or
 *   launchOptions used directly); undefined/null: whatever the host supports.
 * @param host overrides for the host probes (tests).
 * @param targetOs the launch's OS key; the GPU bound applies to "mac" only.
 */
export function fixHardwareConcurrency(
	config: Config,
	canPin?: boolean | null,
	host: HostCpu = {},
	targetOs?: string | null,
): void {
	const machineCores =
		targetOs === "mac" ? intelMacCores(config["webGl:renderer"]) : null;
	// Never empty: 4 is the plausible floor and every Intel Mac table has it.
	const table = (cap: number): number[] => {
		const plausible = PLAUSIBLE_CORE_COUNTS.filter((c) => c <= cap);
		if (!plausible.length) plausible.push(PLAUSIBLE_CORE_COUNTS[0]);
		return plausible.filter((c) => !machineCores || machineCores.has(c));
	};

	const n = "cpuCount" in host ? host.cpuCount : hostCpuCount();
	if (!n) return;
	const pinnable =
		(host.canPinHost ?? cpuAffinitySupported()) && canPin !== false;

	const cap = Math.trunc(n);
	const hostAllowed = table(cap);
	const hostValue = hostAllowed[hostAllowed.length - 1];

	let drawn = config["navigator.hardwareConcurrency"];
	if (typeof drawn === "boolean") drawn = Number(drawn); // a Python bool is an int
	if (
		pinnable &&
		typeof drawn === "number" &&
		Number.isInteger(drawn) &&
		drawn >= 1
	) {
		const allowed = table(Math.min(drawn, cap));
		config["navigator.hardwareConcurrency"] = allowed[allowed.length - 1];
		return;
	}
	config["navigator.hardwareConcurrency"] = hostValue;
}

/** Force navigator.platform AND navigator.oscpu to match the UA's arch (Linux). */
export function fixNavigatorArch(config: Config, targetOs: string): void {
	if (targetOs !== "lin") return;
	const ua = config["navigator.userAgent"];
	if (!pyTruthy(ua)) return;
	let target = "";
	if (ua.includes("Linux x86_64")) target = "Linux x86_64";
	else if (ua.includes("Linux i686")) target = "Linux i686";
	if (!target) return;
	if (config["navigator.platform"] !== target)
		config["navigator.platform"] = target;
	if (config["navigator.oscpu"] !== target) config["navigator.oscpu"] = target;
}

/**
 * Web-visible defaults where Firefox for Android differs from desktop Firefox;
 * docs/android-persona-fields.md gives each one's source.
 */
export const MOBILE_FIREFOX_PREFS: Readonly<Record<string, any>> =
	LAUNCHER_CONSTANTS.mobilePrefs;

/**
 * Firefox for Android's own font prefs (modules/libpref/init/all.js, its
 * `#if defined(ANDROID)` blocks): sans-serif is the default font and resolves
 * to Roboto, serif to Noto Serif, emoji to Noto Color Emoji. A desktop build
 * defaults to serif, so unstyled text measured desktop-wide without them.
 * Families the bundle lacks (Google Sans, Droid Sans, Charis SIL Compact) are
 * skipped by the browser, as on a phone that does not ship them. Droid Sans
 * Mono is followed by DejaVu Sans Mono in each monospace list: when every
 * family in a list is missing, Gecko falls back to the proportional default
 * font, not to fontconfig's monospace.
 */
export const MOBILE_FONT_PREFS: Readonly<Record<string, any>> =
	LAUNCHER_CONSTANTS.mobileFontPrefs;

/**
 * The families of a stock Android install that the Linux bundle can render:
 * Roboto, the Noto script and CJK families, Noto Color Emoji and Droid Sans
 * Fallback. A phone has one fixed set, so it is not drawn. DejaVu Sans Mono is
 * the one family Android lacks: it backs `monospace` in place of Droid Sans
 * Mono (same 0.6em advance), which the bundle does not have.
 */
export const ANDROID_FONTS: readonly string[] = LAUNCHER_CONSTANTS.androidFonts;

/** The font list a Firefox for Android identity reports. */
export function androidFonts(): string[] {
	return [...ANDROID_FONTS];
}

/**
 * Make a config that claims Firefox for Android behave like it, and return
 * whether it is mobile.
 *
 * The user agent alone only changes what the server sends; the page then asks
 * the browser, which answers like a desktop. `mobile` is the switch the
 * browser reads for the pointer, touch events, the meta viewport and
 * screen.orientation; the rest are MOBILE_FIREFOX_PREFS and the device pixel
 * ratio. Caller values stay, except a maxTouchPoints below 2: next to touch
 * events and a coarse pointer it is a contradiction, so it becomes a phone's 5
 * unless `keepTouchPoints` says the caller chose it.
 */
export function applyMobileMode(
	config: Config,
	firefoxUserPrefs: Record<string, any>,
	devicePixelRatio?: number | null,
	keepTouchPoints = false,
): boolean {
	if (!isMobileConfig(config)) return false;
	if (!("mobile" in config)) config.mobile = true;
	if (!keepTouchPoints && num(config["navigator.maxTouchPoints"] || 0) < 2)
		config["navigator.maxTouchPoints"] = BASELINE_MULTI_TOUCH_POINTS;
	for (const prefs of [MOBILE_FIREFOX_PREFS, MOBILE_FONT_PREFS]) {
		for (const [pref, value] of Object.entries(prefs)) {
			if (!(pref in firefoxUserPrefs)) firefoxUserPrefs[pref] = value;
		}
	}
	// A real device pixel ratio, so `(resolution)` media queries, srcset and
	// canvas backing stores agree with window.devicePixelRatio.
	if (
		pyTruthy(devicePixelRatio) &&
		!("layout.css.devPixelsPerPx" in firefoxUserPrefs)
	)
		firefoxUserPrefs["layout.css.devPixelsPerPx"] = pyStr(devicePixelRatio);
	return true;
}

/**
 * Whether the installed Playwright lets a Firefox context set isMobile.
 *
 * Before 1.61 Playwright's Firefox driver threw "options.isMobile is not
 * supported in Firefox". Without it an Android context still gets touch and
 * the coarse pointer from hasTouch; only the meta viewport is lost. An
 * unreadable version is assumed current.
 */
export function firefoxAcceptsIsMobile(): boolean {
	const installed = pkgmanDeps.resolvedPlaywrightVersion();
	return (
		installed === null ||
		installed[0] > 1 ||
		(installed[0] === 1 && installed[1] >= 61)
	);
}

// ---------------------------------------------------------------------------
// Screen / window geometry
// ---------------------------------------------------------------------------

// What Firefox's baseline fingerprinting protection, on by default, reports in
// place of the device's values (RFPTargetsDefaultBaseline.inc), and the browser
// applies it to the spoofed ones for the claimed OS: the available screen is
// the whole screen less a fixed taskbar (nsRFPService::GetSpoofedScreenAvailSize),
// and more than one touch point reads as 5 (CollapseMaxTouchPoints).
export const BASELINE_TASKBAR_HEIGHT: Record<string, number> =
	LAUNCHER_CONSTANTS.baselineTaskbarHeight;
export const BASELINE_MULTI_TOUCH_POINTS: number =
	LAUNCHER_CONSTANTS.baselineMultiTouchPoints;

/**
 * Claim the available screen and touch points the browser will report.
 * clampWindowDimensions then fits the window inside that screen.
 */
export function followBaselineProtection(
	config: Config,
	targetOs: string,
): void {
	const width = config["screen.width"];
	const height = config["screen.height"];
	if (pyTruthy(width) && pyTruthy(height)) {
		config["screen.availWidth"] = width;
		config["screen.availHeight"] =
			num(height) - BASELINE_TASKBAR_HEIGHT[targetOs];
	}
	if (num(config["navigator.maxTouchPoints"] ?? 0) > 1) {
		config["navigator.maxTouchPoints"] = BASELINE_MULTI_TOUCH_POINTS;
	}
}

// The widest frame a desktop Firefox window draws beside its content area
// (Windows 10/11: 8px a side), and the tallest toolbar strip above it with the
// bookmarks toolbar shown (86 + 32, rounded up for a title bar).
export const MAX_WINDOW_FRAME_WIDTH = 16;
export const MAX_BROWSER_CHROME_HEIGHT = 130;
export const WINDOW_SIZE_KEYS = [
	"window.innerWidth",
	"window.innerHeight",
	"window.outerWidth",
	"window.outerHeight",
] as const;

const isNumber = (v: unknown): v is number =>
	typeof v === "number" && Number.isFinite(v);

/**
 * Keep the drawn window's chrome around the size the caller set. A caller
 * that sets only window.innerWidth (or only outerWidth) gets the other from
 * the drawn identity, whose window was drawn for another screen: an inner
 * 1200 beside a drawn outer 3086 claimed 1886px of chrome, and
 * clampWindowDimensions, which keeps that gap, shrank the caller's viewport
 * to 34px. The drawn chrome, within what a Firefox window draws, is kept and
 * the other side follows the caller's.
 */
export function fitWindowToCaller(
	config: Config,
	callerKeys: Iterable<string>,
	drawn: Config,
): void {
	const caller = new Set(callerKeys);
	// The content area is sized to the inner size and the page reads the real
	// outer size, so a drawn gap no Firefox toolbar strip makes (a recorded
	// session's docked sidebar or devtools) only squeezes the caller's viewport.
	const bounds: Record<string, [number, number]> = {
		Width: [0, MAX_WINDOW_FRAME_WIDTH],
		Height: [BROWSER_CHROME_HEIGHT, MAX_BROWSER_CHROME_HEIGHT],
	};
	for (const axis of ["Width", "Height"]) {
		const innerKey = `window.inner${axis}`;
		const outerKey = `window.outer${axis}`;
		if (caller.has(innerKey) === caller.has(outerKey)) continue;
		// Only a drawn value is corrected; one the draw left out (fromFpgen gives
		// no inner size) stays out, so the browser keeps sizing by the caller's side.
		if (!((caller.has(innerKey) ? outerKey : innerKey) in config)) continue;
		const [low, high] = bounds[axis];
		const drawnInner = drawn[innerKey];
		const drawnOuter = drawn[outerKey];
		const chrome =
			isNumber(drawnInner) && isNumber(drawnOuter)
				? Math.min(
						Math.max(Math.trunc(drawnOuter) - Math.trunc(drawnInner), low),
						high,
					)
				: low; // Only one side drawn: the least chrome a window has.
		if (caller.has(innerKey) && isNumber(config[innerKey])) {
			config[outerKey] = Math.trunc(config[innerKey]) + chrome;
		} else if (caller.has(outerKey) && isNumber(config[outerKey])) {
			config[innerKey] = Math.max(1, Math.trunc(config[outerKey]) - chrome);
		}
	}
}

/** An fpgen fingerprint's window size as config keys. fromFpgen leaves the
 * inner size out (the browser reports its real one), but the chrome around it
 * is part of the drawn window. */
export function drawnWindowSize(fingerprint: any): Config {
	const window =
		(fingerprint && typeof fingerprint === "object" && fingerprint.window) ||
		{};
	const out: Config = {};
	for (const k of ["innerWidth", "innerHeight", "outerWidth", "outerHeight"]) {
		if (k in window) out[`window.${k}`] = window[k];
	}
	return out;
}

/**
 * The screen bound with room for the window the caller set. A drawn screen
 * smaller than that window (1280x720 beside an outerHeight of 800) made
 * clampWindowDimensions shrink the caller's window to it. A caller who set
 * the screen too keeps it; a real display smaller than the window still
 * bounds it (its max wins).
 */
export function screenForCallerWindow(
	config: Config,
	bound: Screen | null,
): Screen | null {
	if (Object.keys(config).some((k) => k.startsWith("screen."))) return bound;
	const size = (key: string): number =>
		isNumber(config[key]) ? Math.trunc(config[key]) : 0;
	const needW = Math.max(size("window.outerWidth"), size("window.innerWidth"));
	let needH = Math.max(
		size("window.outerHeight"),
		size("window.innerHeight")
			? size("window.innerHeight") + BROWSER_CHROME_HEIGHT
			: 0,
	);
	if (needH) needH += Math.max(...Object.values(BASELINE_TASKBAR_HEIGHT));
	if (!(needW || needH)) return bound;
	const b = bound ?? new Screen();
	const floor = (
		want: number,
		current: number | null,
		cap: number | null,
	): number | null => {
		if (!want || (cap != null && want > cap)) return current;
		return Math.max(want, current ?? 0);
	};
	return new Screen({
		minWidth: floor(needW, b.minWidth, b.maxWidth),
		maxWidth: b.maxWidth,
		minHeight: floor(needH, b.minHeight, b.maxHeight),
		maxHeight: b.maxHeight,
	});
}

/** Enforce inner <= outer <= avail <= screen on both axes. */
export function clampWindowDimensions(config: Config): void {
	for (const axis of ["Width", "Height"]) {
		const screen = config[`screen.${axis.toLowerCase()}`];
		const avail = config[`screen.avail${axis}`];
		const outer = config[`window.outer${axis}`];
		const inner = config[`window.inner${axis}`];

		// avail must not exceed screen
		if (pyTruthy(screen) && pyTruthy(avail) && num(avail) > num(screen)) {
			config[`screen.avail${axis}`] = screen;
		}
		const availClamped = get(config, `screen.avail${axis}`, screen);

		// outer must not exceed avail (or screen if avail is unknown)
		const outerCap = !isNone(availClamped) ? availClamped : screen;
		if (pyTruthy(outer) && pyTruthy(outerCap) && num(outer) > num(outerCap)) {
			const chrome = pyTruthy(inner) ? Math.max(0, num(outer) - num(inner)) : 0;
			config[`window.outer${axis}`] = outerCap;
			if (pyTruthy(inner))
				config[`window.inner${axis}`] = Math.max(1, num(outerCap) - chrome);
		}

		// inner must not exceed outer
		const outerClamped = get(config, `window.outer${axis}`, outer);
		const innerNow = config[`window.inner${axis}`];
		if (
			pyTruthy(innerNow) &&
			pyTruthy(outerClamped) &&
			num(innerNow) > num(outerClamped)
		) {
			config[`window.inner${axis}`] = outerClamped;
		}
	}
}

/**
 * Shrink screen.width/height down to the bounds of the real display, keeping
 * the taskbar delta. Run clampWindowDimensions afterwards.
 */
export function clampScreenToDisplay(
	config: Config,
	maxWidth: number | null | undefined,
	maxHeight: number | null | undefined,
): void {
	for (const [axis, cap] of [
		["width", maxWidth],
		["height", maxHeight],
	] as const) {
		const screen = config[`screen.${axis}`];
		if (!(pyTruthy(screen) && pyTruthy(cap)) || num(screen) <= (cap as number))
			continue;
		const availKey =
			axis === "width" ? "screen.availWidth" : "screen.availHeight";
		const avail = config[availKey];
		config[`screen.${axis}`] = cap;
		if (pyTruthy(avail)) {
			config[availKey] = Math.max(
				1,
				(cap as number) - Math.max(0, num(screen) - num(avail)),
			);
		}
	}
}

/** Keep the window box inside the screen: 0 <= screenX/Y <= screen - outer. */
export function clampWindowPosition(config: Config): void {
	for (const [axis, posKey] of [
		["Width", "window.screenX"],
		["Height", "window.screenY"],
	] as const) {
		const screen = config[`screen.${axis.toLowerCase()}`];
		const outer = config[`window.outer${axis}`];
		const pos = config[posKey];
		if (isNone(pos) || !(pyTruthy(screen) && pyTruthy(outer))) continue;
		config[posKey] = Math.max(0, Math.min(num(pos), num(screen) - num(outer)));
	}
}

/** The smallest screen mainstream hardware still ships. */
export const MODERN_SCREEN_FLOOR: readonly [number, number] = [1366, 768];

/**
 * Lift netbook-era screen geometry to the modern floor, keeping the
 * screen-to-avail gaps. Call BEFORE clampScreenToDisplay. Phone screens are
 * small by design and are left alone.
 */
export function raiseScreenToModernFloor(config: Config): void {
	if (isMobileConfig(config)) return;
	const [minW, minH] = MODERN_SCREEN_FLOOR;
	const sw = config["screen.width"];
	const sh = config["screen.height"];
	if (!(pyTruthy(sw) && pyTruthy(sh)) || (num(sw) >= minW && num(sh) >= minH))
		return;

	const aw = config["screen.availWidth"];
	const ah = config["screen.availHeight"];
	const gapW = pyTruthy(aw) ? num(sw) - num(aw) : null;
	const gapH = pyTruthy(ah) ? num(sh) - num(ah) : null;

	const newW = Math.max(num(sw), minW);
	const newH = Math.max(num(sh), minH);
	config["screen.width"] = newW;
	config["screen.height"] = newH;
	if (gapW !== null)
		config["screen.availWidth"] = Math.max(1, newW - Math.max(0, gapW));
	if (gapH !== null)
		config["screen.availHeight"] = Math.max(1, newH - Math.max(0, gapH));
}

// ---------------------------------------------------------------------------
// Media devices
// ---------------------------------------------------------------------------

let mediaDevicesCache: Record<string, any> | null = null;

/** Per-OS catalogue of common sound cards / headsets / displays / cameras. */
function loadMediaDevices(): Record<string, any> {
	mediaDevicesCache ??= loadDataFile<Record<string, any>>("media-devices.json");
	return mediaDevicesCache;
}

function weightedChoice<T extends Record<string, any>>(
	r: random.Random,
	items: T[],
): T {
	const w = (item: T) => (Object.hasOwn(item, "w") ? item.w : 1);
	const total = Number(pySum(items.map(w)));
	let x = r.random() * total;
	for (const item of items) {
		x -= w(item);
		if (x < 0) return item;
	}
	return items[items.length - 1];
}

// Share of machines with no microphone at all, and with a built-in camera.
const MEDIA_P_NO_MIC: Readonly<Record<string, number>> = {
	win: 0.08,
	mac: 0.0,
	lin: 0.2,
};
const MEDIA_P_BUILTIN_CAM: Readonly<Record<string, number>> = {
	win: 0.78,
	mac: 0.0,
	lin: 0.45,
};

/**
 * Draw one machine's media devices for `osKey` ('win'|'mac'|'lin'): the
 * mediaDevices:* config keys, counts plus aligned label and group lists.
 */
export function drawMediaDevices(
	osKey: string,
	seed: number | bigint | null | undefined,
): Config {
	const r = rng(seed);
	const catalogue = loadMediaDevices();
	const cat = pyTruthy(catalogue[osKey]) ? catalogue[osKey] : catalogue.win;
	const mics: Array<[string, string]> = [];
	const outs: Array<[string, string]> = [];
	const cams: Array<[string, string]> = [];
	let counter = 0;
	const group = () => {
		counter += 1;
		return `hw-${counter}`;
	};
	const add = (item: Record<string, any>, grp: string) => {
		for (const m of item.mics ?? []) mics.push([m, grp]);
		for (const o of item.outs ?? []) outs.push([o, grp]);
		if (pyTruthy(item.cam)) cams.push([item.cam, group()]);
	};

	// 1. the machine's own sound card (+ built-in camera on macOS models)
	const card = weightedChoice(r, cat.cards);
	const noMic = r.random() < (MEDIA_P_NO_MIC[osKey] ?? 0.0);
	const cardGrp = group();
	add(noMic ? { ...card, mics: [] } : card, cardGrp);
	// 2. a built-in laptop camera (Windows/Linux); rare on a mic-less tower
	const pCam = MEDIA_P_BUILTIN_CAM[osKey] ?? 0.0;
	if (r.random() < (noMic ? pCam * 0.3 : pCam)) {
		const builtin = (cat.cameras as any[]).filter((c) => !pyTruthy(c.mic));
		if (builtin.length) cams.push([weightedChoice(r, builtin).cam, group()]);
	}
	// 3. a headset / USB microphone
	if (r.random() < (cat.p_headset ?? 0.0))
		add(weightedChoice(r, cat.headsets), group());
	// 4. display audio (HDMI/DP)
	if (r.random() < (cat.p_display ?? 0.0))
		add(weightedChoice(r, cat.displays), group());
	// 5. an external webcam, usually with its own microphone
	if (r.random() < (cat.p_extra_camera ?? 0.0)) {
		const withMic = (cat.cameras as any[]).filter((c) => pyTruthy(c.mic));
		const external = withMic.length ? withMic : cat.cameras;
		const cam = weightedChoice(r, external);
		const grp = group();
		cams.push([cam.cam, grp]);
		if (pyTruthy(cam.mic)) mics.push([cam.mic, grp]);
	}
	// 6. PulseAudio exposes a monitor source per output as a capture device
	if (pyTruthy(cat.monitor_sources)) {
		for (const [label, grp] of [...outs])
			mics.push([`Monitor of ${label}`, grp]);
	}

	return {
		"mediaDevices:enabled": true,
		"mediaDevices:micros": mics.length,
		"mediaDevices:webcams": cams.length,
		"mediaDevices:speakers": outs.length,
		"mediaDevices:microphoneLabels": mics.map(([m]) => m),
		"mediaDevices:microphoneGroups": mics.map(([, g]) => g),
		"mediaDevices:webcamLabels": cams.map(([c]) => c),
		"mediaDevices:webcamGroups": cams.map(([, g]) => g),
		"mediaDevices:speakerLabels": outs.map(([o]) => o),
		"mediaDevices:speakerGroups": outs.map(([, g]) => g),
	};
}

/**
 * Firefox for Android's media devices (media-devices.json `android`): the
 * phone's default microphone and speaker, which share a group, and its
 * cameras, one group each.
 */
export function androidMediaDevices(): Config {
	const phone = loadMediaDevices().android;
	const cams: string[] = phone.cams;
	return {
		"mediaDevices:enabled": true,
		"mediaDevices:micros": phone.mics.length,
		"mediaDevices:webcams": cams.length,
		"mediaDevices:speakers": phone.outs.length,
		"mediaDevices:microphoneLabels": [...phone.mics],
		"mediaDevices:microphoneGroups": phone.mics.map(() => "hw-1"),
		"mediaDevices:webcamLabels": [...cams],
		"mediaDevices:webcamGroups": cams.map((_, i) => `hw-${i + 2}`),
		"mediaDevices:speakerLabels": [...phone.outs],
		"mediaDevices:speakerGroups": phone.outs.map(() => "hw-1"),
	};
}

/**
 * Give the identity a plausible set of media devices, drawn from the common
 * desktop population for its OS and seeded by the identity; a phone gets
 * Firefox for Android's. Nothing is drawn when the caller already set any
 * mediaDevices: key.
 */
export function setMediaDevicesDefaults(
	config: Config,
	salt: number | bigint = 0,
): void {
	if (Object.keys(config).some((k) => k.startsWith("mediaDevices:"))) return;
	if (isMobileConfig(config)) {
		Object.assign(config, androidMediaDevices());
		return;
	}
	const plat = pyStr(get(config, "navigator.platform", ""));
	const osKey = plat.startsWith("Win")
		? "win"
		: plat.startsWith("Mac")
			? "mac"
			: "lin";
	Object.assign(config, drawMediaDevices(osKey, identitySeed(config, salt)));
}

/**
 * Intel's share of the x86 desktop CPUs running Firefox (Firefox Public Data
 * Report, week of 2026-11-02: Intel 76.86%, AMD 17.61%); fingerprints.py.
 */
export const X86_INTEL_SHARE: number = LAUNCHER_CONSTANTS.x86IntelShare;

/**
 * Fill in the identity's CPU (cpu:arch, cpu:manufacturer), as
 * fingerprints.set_cpu_default does. The GPU decides what it can (an Apple
 * GPU is an Apple ARM CPU, an Intel iGPU or Intel Mac an Intel one, a Radeon
 * iGPU an AMD one), then a core count only Intel ships; any other x86
 * identity's vendor is drawn at Firefox's own x86 split, seeded by the
 * identity. An ARM identity whose GPU names no single SoC maker keeps its
 * manufacturer unset: every ARM64 CPU computes alike. Run after the GPU and
 * navigator.hardwareConcurrency are final. Keys the caller set are kept.
 */
export function setCpuDefault(
	config: Config,
	targetOs: string,
	salt: number | bigint = 0,
): void {
	let [arch, maker]: [string | null, string | null] = hardwareCpu(
		config,
		targetOs,
	);
	arch =
		(pyTruthy(config["cpu:arch"]) ? config["cpu:arch"] : null) || arch || "x86";
	if (!("cpu:arch" in config)) config["cpu:arch"] = arch;
	if ("cpu:manufacturer" in config || arch !== config["cpu:arch"]) return;
	if (!maker && arch === "x86") {
		const draw = rng((identitySeed(config, salt) ^ 0xc9d0) >>> 0).random();
		maker = draw < X86_INTEL_SHARE ? "intel" : "amd";
	}
	if (maker) config["cpu:manufacturer"] = maker;
}

// ---------------------------------------------------------------------------
// WebGL <-> screen coherence (#729)
// ---------------------------------------------------------------------------

/** Software rasterizers: never preferred, never screen-constrained. */
const SOFTWARE_RENDERERS: readonly string[] = [
	"llvmpipe",
	"Microsoft Basic Render Driver",
	"SwiftShader",
	"Generic Renderer",
];

/** Gecko renderer buckets that are discrete GPUs (no netbook shipped one). */
const DISCRETE_GPU_BUCKETS: ReadonlySet<string> = new Set([
	"GeForce 8800 GTX",
	"GeForce GTX 480",
	"GeForce GTX 980",
	"Radeon R9 200 Series",
]);

/** Netbook panels topped out at 1024x600; an area, not a per-axis floor. */
const NETBOOK_MAX_PIXELS = 1024 * 600;

const ANGLE_D3D_RE = /^ANGLE \([^,]*, (.*?) Direct3D.*\)$/s;
const ANGLE_VULKAN_RE = /^ANGLE \((.*)\) on Vulkan$/s;
const PCIE_SSE2_RE = /^(.*)\/PCIe?\/SSE2$/s;

/** Reduce a reported renderer to Gecko's sanitized device bucket. */
export function rendererBucket(renderer: string): string {
	let core = renderer.endsWith(", or similar")
		? renderer.slice(0, -", or similar".length)
		: renderer;
	let match = ANGLE_D3D_RE.exec(core) ?? ANGLE_VULKAN_RE.exec(core);
	if (match) core = match[1];
	match = PCIE_SSE2_RE.exec(core);
	if (match) core = match[1];
	return core.startsWith("NVIDIA ") ? core.slice("NVIDIA ".length) : core;
}

/** Whether `renderer` is a software rasterizer rather than real hardware. */
export function isSoftwareRenderer(
	renderer: string | null | undefined,
): boolean {
	return (
		!!renderer && SOFTWARE_RENDERERS.some((name) => renderer.includes(name))
	);
}

/** Whether `renderer` is a GPU that plausibly drives a `width` x `height` screen. */
export function gpuScreenIsPlausible(
	renderer: string | null | undefined,
	width: number | null | undefined,
	height: number | null | undefined,
): boolean {
	if (!renderer || !width || !height) return true;
	if (isSoftwareRenderer(renderer)) return true;
	if (!DISCRETE_GPU_BUCKETS.has(rendererBucket(renderer))) return true;
	return width * height > NETBOOK_MAX_PIXELS;
}

// ---------------------------------------------------------------------------
// Presets
// ---------------------------------------------------------------------------

/** The bundled-presets file for a Firefox version (v150 bundle from 149 up). */
export function selectPresetsFile(ffVersion?: string | number | null): string {
	let major = 0;
	if (ffVersion) {
		const parsed = Number.parseInt(
			String(ffVersion).split(".", 1)[0].trim(),
			10,
		);
		major = /^\s*[+-]?\d+\s*$/.test(String(ffVersion).split(".", 1)[0])
			? parsed
			: 0;
	}
	if (major >= PRESETS_V150_MIN_FF && fs.existsSync(PRESETS_V150_FILE))
		return PRESETS_V150_FILE;
	return PRESETS_FILE;
}

/** Load the bundled fingerprint presets. */
export function loadPresets(
	ffVersion?: string | number | null,
): PresetBundle | null {
	const file = selectPresetsFile(ffVersion);
	const cached = PRESETS_CACHE.get(file);
	if (cached) return cached;
	if (!fs.existsSync(file)) return null;
	const bundle = JSON.parse(fs.readFileSync(file, "utf-8")) as PresetBundle;
	PRESETS_CACHE.set(file, bundle);
	return bundle;
}

const OS_TO_PRESET_KEY: Readonly<Record<string, string>> = {
	windows: "windows",
	macos: "macos",
	linux: "linux",
	win: "windows",
	mac: "macos",
	lin: "linux",
};

/**
 * A random preset for the given OS (or OSes), or null when none is bundled.
 * Draws from python-random's module-level `choice` (Python's random.choice).
 */
export function getRandomPreset(
	os?: string | readonly string[] | null,
	ffVersion?: string | number | null,
): Preset | null {
	const presets = loadPresets(ffVersion);
	if (!pyTruthy(presets)) return null;
	let osKeys: string[];
	if (os?.length) {
		const names = typeof os === "string" ? [os] : [...os];
		osKeys = names.map((o) => OS_TO_PRESET_KEY[o] ?? o);
	} else {
		osKeys = ["macos", "windows", "linux"];
	}
	const candidates: Preset[] = [];
	for (const key of osKeys) {
		candidates.push(
			...((presets?.presets as Record<string, Preset[]> | undefined)?.[key] ??
				[]),
		);
	}
	if (!candidates.length) return null;
	return random.choice(candidates);
}

// Tokens that name the machine rather than the platform.
const APP_VERSION_DROPPED: ReadonlySet<string> = new Set([
	"Win64",
	"x64",
	"Mobile",
	"Tablet",
]);

/**
 * The appVersion Firefox reports for a browser sending this user agent:
 * "5.0 (<OS tokens>)" without the architecture, the Gecko revision, or the
 * Windows build number.
 */
export function appVersionFromUserAgent(
	userAgent: string | null | undefined,
): string | null {
	const block = /^Mozilla\/5\.0 \(([^)]*)\)/.exec(userAgent ?? "");
	if (!block) return null;
	const kept: string[] = [];
	for (const token of block[1].split(";").map((part) => part.trim())) {
		if (
			token.startsWith("rv:") ||
			APP_VERSION_DROPPED.has(token) ||
			token.startsWith("Linux ") ||
			token.startsWith("Intel Mac OS X")
		) {
			continue;
		}
		kept.push(token.startsWith("Windows") ? "Windows" : token);
	}
	return kept.length ? `5.0 (${kept.join("; ")})` : null;
}

/**
 * Sets navigator.appVersion the way Firefox computes it: from the userAgent.
 * Left unset it falls through to the HOST's value; taken from fpgen it is a
 * draw of its own, and fpgen pairs some Linux user agents with "5.0 (Windows)".
 */
export function setAppVersion(config: Config): void {
	const derived = appVersionFromUserAgent(config["navigator.userAgent"] ?? "");
	if (derived) config["navigator.appVersion"] = derived;
}

function oscpuFromPlatform(plat: string): string | null {
	if (plat === "MacIntel") return "Intel Mac OS X 10.15";
	if (plat === "Win32") return "Windows NT 10.0; Win64; x64";
	if (plat.includes("Linux") || plat.includes("linux")) return "Linux x86_64";
	return null;
}

/**
 * Convert a real fingerprint preset to CAMOU_CONFIG format.
 *
 * `salt` (identitySalt) keys the font/voice draws; undefined draws a fresh
 * one, so two users of the same recorded device do not share its font list.
 */
export function fromPreset(
	preset: Preset,
	ffVersion?: string | number | null,
	salt?: number | bigint | null,
): Config {
	const s = isNone(salt) ? identitySalt() : (salt as number | bigint);
	const config: Config = {};

	const nav: Record<string, any> = preset.navigator ?? {};
	if (pyTruthy(nav.userAgent)) {
		let ua: string = nav.userAgent;
		if (ffVersion) {
			ua = ua.replace(/Firefox\/\d+\.0/g, `Firefox/${ffVersion}.0`);
			ua = ua.replace(/rv:\d+\.0/g, `rv:${ffVersion}.0`);
		}
		config["navigator.userAgent"] = ua;
	}
	if (pyTruthy(nav.platform)) config["navigator.platform"] = nav.platform;
	if (pyTruthy(nav.hardwareConcurrency))
		config["navigator.hardwareConcurrency"] = nav.hardwareConcurrency;
	if (pyTruthy(nav.oscpu)) {
		config["navigator.oscpu"] = nav.oscpu;
	} else if (pyTruthy(nav.platform)) {
		const oscpu = oscpuFromPlatform(nav.platform);
		if (oscpu) config["navigator.oscpu"] = oscpu;
	}
	setAppVersion(config);
	if (Object.hasOwn(nav, "maxTouchPoints"))
		config["navigator.maxTouchPoints"] = nav.maxTouchPoints;

	const screen: Record<string, any> = preset.screen ?? {};
	if (pyTruthy(screen.width)) config["screen.width"] = screen.width;
	if (pyTruthy(screen.height)) config["screen.height"] = screen.height;
	if (pyTruthy(screen.colorDepth)) {
		config["screen.colorDepth"] = screen.colorDepth;
		config["screen.pixelDepth"] = screen.colorDepth;
	}
	if (pyTruthy(screen.availWidth))
		config["screen.availWidth"] = screen.availWidth;
	if (pyTruthy(screen.availHeight))
		config["screen.availHeight"] = screen.availHeight;
	// A preset records no window position. Pin one so the page does not read
	// wherever the host placed the window, which differs between a throwaway
	// and a persistent profile.
	handleScreenXY(config, preset);

	const webgl: Record<string, any> = preset.webgl ?? {};
	if (pyTruthy(webgl.unmaskedVendor))
		config["webGl:vendor"] = webgl.unmaskedVendor;
	if (pyTruthy(webgl.unmaskedRenderer))
		config["webGl:renderer"] = webgl.unmaskedRenderer;

	if (pyTruthy(preset.timezone)) config.timezone = preset.timezone;

	const plat: string = nav.platform ?? "";
	let targetOs: string;
	if (plat === "MacIntel") targetOs = "macos";
	else if (plat === "Win32") targetOs = "windows";
	else if (plat.includes("Linux") || plat.includes("linux")) targetOs = "linux";
	else targetOs = "macos";

	const presetKey = `${pyStr(config["navigator.userAgent"])} / ${pyStr(config["webGl:renderer"])}`;
	try {
		config.fonts = generateRandomFontSubset(targetOs, identitySeed(config, s));
	} catch (e) {
		if (!isPyError(e, "OSError", "ValueError")) throw e;
		FallbackWarning.warn(
			"Drawing the font list",
			pyTruthy(preset.fonts)
				? "the preset's recorded fonts"
				: "the browser's own fonts",
			e,
			presetKey,
		);
		if (pyTruthy(preset.fonts)) {
			const fonts = [...(preset.fonts as string[])];
			ensureMarkerFonts(
				fonts,
				{
					macos: MACOS_MARKER_FONTS,
					windows: WINDOWS_MARKER_FONTS,
					linux: LINUX_MARKER_FONTS,
				}[targetOs] ?? MACOS_MARKER_FONTS,
			);
			config.fonts = fonts;
		}
	}
	try {
		Object.assign(
			config,
			drawVoiceConfig(targetOs, null, identitySeed(config, s)),
		);
	} catch (e) {
		if (!isPyError(e, "OSError", "ValueError", "KeyError")) throw e;
		FallbackWarning.warn(
			"Drawing the speech voices",
			pyTruthy(preset.speechVoices)
				? "the preset's recorded voices"
				: "the browser's own voices",
			e,
			presetKey,
		);
		if (pyTruthy(preset.speechVoices)) {
			config.voices = normalizePresetVoices(
				preset.speechVoices as Array<string | VoiceObject>,
				targetOs,
			);
		}
	}
	return config;
}

// ---------------------------------------------------------------------------
// Per-context fingerprints
// ---------------------------------------------------------------------------

export interface InitValues {
	navigatorPlatform?: string;
	navigatorOscpu?: string;
	navigatorUserAgent?: string;
	navigatorAppVersion?: string;
	hardwareConcurrency?: number;
	webglVendor?: string;
	webglRenderer?: string;
	screenWidth?: number;
	screenHeight?: number;
	screenColorDepth?: number;
	windowX?: number;
	windowY?: number;
	timezone?: string;
	fontList?: string[];
	speechVoices?: Array<string | VoiceObject> | { speechd: SpeechdGrid };
	webrtcIP?: string | string[];
	webglConfig?: Config;
}

/**
 * The JavaScript init script that calls the per-context window.setXxx()
 * functions. Those self-destruct after their first call, so they must run
 * via addInitScript.
 */
export function buildInitScript(values: InitValues): string {
	const lines = ["(function(v) {", "  var w = window;"];

	const setters: Array<[keyof InitValues, string]> = [
		["navigatorPlatform", "setNavigatorPlatform"],
		["navigatorOscpu", "setNavigatorOscpu"],
		["navigatorUserAgent", "setNavigatorUserAgent"],
		["navigatorAppVersion", "setNavigatorAppVersion"],
		["hardwareConcurrency", "setNavigatorHardwareConcurrency"],
		["webglVendor", "setWebGLVendor"],
		["webglRenderer", "setWebGLRenderer"],
	];
	for (const [key, fnName] of setters) {
		const val = values[key];
		if (!isNone(val)) {
			lines.push(
				`  if (typeof w.${fnName} === "function") w.${fnName}(${pyJsonDumps(val)});`,
			);
		}
	}

	// The GPU's parameters, extensions and shader precisions, as one JSON
	// string. Empty for a GPU without recorded ones (a phone's), which then
	// reports the host's, as at launch, not the launch identity's.
	const webglConfig = values.webglConfig;
	if (!isNone(webglConfig)) {
		lines.push(
			`  if (typeof w.setWebGLConfig === "function") w.setWebGLConfig(${pyJsonDumps(orjsonDumps(webglConfig))});`,
		);
	}

	// Screen dimensions (requires width + height together)
	const sw = values.screenWidth;
	const sh = values.screenHeight;
	if (pyTruthy(sw) && pyTruthy(sh)) {
		lines.push(
			`  if (typeof w.setScreenDimensions === "function") w.setScreenDimensions(${sw}, ${sh});`,
		);
		const scd = values.screenColorDepth;
		if (pyTruthy(scd)) {
			lines.push(
				`  if (typeof w.setScreenColorDepth === "function") w.setScreenColorDepth(${scd});`,
			);
		}
	}

	// Window position (x + y together; a maximized Windows window sits at -8)
	const wx = values.windowX;
	const wy = values.windowY;
	if (wx != null && wy != null) {
		lines.push(
			`  if (typeof w.setWindowPosition === "function") w.setWindowPosition(${wx}, ${wy});`,
		);
	}

	// Timezone -- only with an explicit value; MaskConfig handles the rest.
	const tz = values.timezone;
	if (pyTruthy(tz)) {
		lines.push(
			`  if (typeof w.setTimezone === "function") w.setTimezone(${pyJsonDumps(tz)});`,
		);
	}

	// WebRTC IP
	const ips =
		typeof values.webrtcIP === "string"
			? values.webrtcIP
				? [values.webrtcIP]
				: []
			: (values.webrtcIP ?? []);
	for (const ip of ips) {
		validateIP(ip);
		const fnName = validIPv4(ip) ? "setWebRTCIPv4" : "setWebRTCIPv6";
		lines.push(
			`  if (typeof w.${fnName} === "function") w.${fnName}(${pyJsonDumps(ip)});`,
		);
	}
	if (!ips.length) {
		lines.push(
			'  if (typeof w.setWebRTCIPv4 === "function") w.setWebRTCIPv4("");',
		);
	}

	// Font list (comma-separated)
	const fontList = values.fontList;
	if (fontList?.length) {
		lines.push(
			`  if (typeof w.setFontList === "function") w.setFontList(${pyJsonDumps(fontList.join(","))});`,
		);
	}

	// Speech voices: names one per line, as names hold commas, or a Linux
	// identity's speech-dispatcher grid as JSON
	const voices = values.speechVoices;
	if (voices && !Array.isArray(voices)) {
		lines.push(
			`  if (typeof w.setSpeechVoices === "function") w.setSpeechVoices(${pyJsonDumps(asciiJson(voices))});`,
		);
	} else if (voices?.length) {
		const names = voices.map((v) =>
			v !== null && typeof v === "object" ? v.name : v,
		);
		lines.push(
			`  if (typeof w.setSpeechVoices === "function") w.setSpeechVoices(${pyJsonDumps(names.join("\n"))});`,
		);
	}

	lines.push("})();");
	return lines.join("\n");
}

/** Python's json.dumps(value, separators=(",", ":")) for plain JSON data. */
function asciiJson(value: unknown): string {
	return JSON.stringify(value).replace(
		/[\u007f-\uffff]/g,
		(c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
	);
}

/** json.dumps() with its defaults (ASCII-escaped, ", " / ": " separators) for scalars. */
function pyJsonDumps(value: unknown): string {
	if (typeof value === "string") {
		return JSON.stringify(value).replace(
			/[\u007f-\uffff]/g,
			(c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
		);
	}
	if (typeof value === "boolean") return value ? "true" : "false";
	if (isNone(value)) return "null";
	if (typeof value === "number" && !Number.isSafeInteger(value)) {
		if (Number.isNaN(value)) return "NaN";
		if (!Number.isFinite(value)) return value > 0 ? "Infinity" : "-Infinity";
		return pyStr(value);
	}
	return String(value);
}

/** The OS a navigator.platform value presents, as a Camoufox OS name. */
export function targetOsFromPlatform(plat: string): SupportedOS {
	if (plat === "Win32") return "windows";
	if (plat.includes("Linux") || plat.includes("linux")) return "linux";
	return "macos";
}

/** The fpgen pool of the OS a navigator.platform value presents. */
function poolKeyFromPlatform(plat: string): TargetOS {
	return ({ windows: "win", linux: "lin", macos: "mac" } as const)[
		targetOsFromPlatform(plat)
	];
}

/** A context's identity: plain JSON to store and replay. The salt is a
 * decimal string, as 64 bits do not survive a JSON number. */
export interface ContextIdentity {
	salt: string;
	config: Config;
}

export interface ContextFingerprint {
	init_script: string;
	context_options: Record<string, any>;
	config: Config;
	identity: ContextIdentity;
}

/**
 * A context identity is these values, applied per context by the setters and
 * Playwright's context options (docs/per-context-patches.md). The rest of a
 * config describes the browser, which every context shares.
 */
export const CONTEXT_IDENTITY_KEYS: ReadonlySet<string> = new Set([
	"navigator.userAgent",
	"navigator.appVersion",
	"navigator.platform",
	"navigator.oscpu",
	"navigator.hardwareConcurrency",
	"screen.width",
	"screen.height",
	"screen.colorDepth",
	"window.outerWidth",
	"window.outerHeight",
	"window.screenX",
	"window.screenY",
	"timezone",
	"geolocation:latitude",
	"geolocation:longitude",
	"geolocation:accuracy",
	"webrtc:ipv4",
	"webrtc:ipv6",
	"fonts",
	"voices",
	"window.devicePixelRatio",
]);
export const CONTEXT_IDENTITY_PREFIXES: readonly string[] = [
	"webGl:",
	"webGl2:",
];

// What the machine-dependent draws are seeded from (identitySeed): an override
// of one of them describes another machine, whose fonts, voices and GPU are
// drawn again.
const MACHINE_KEYS = [
	"navigator.userAgent",
	"navigator.platform",
	"screen.width",
	"screen.height",
];

export function isContextIdentityKey(key: string): boolean {
	return (
		CONTEXT_IDENTITY_KEYS.has(key) ||
		CONTEXT_IDENTITY_PREFIXES.some((p) => key.startsWith(p))
	);
}

/** Refuse an override no context can carry, rather than drop it silently. */
function checkOverrides(
	overrides: Config,
	hardwareConcurrency: number | null | undefined,
): void {
	const browserWide = Object.keys(overrides)
		.filter((k) => !isContextIdentityKey(k))
		.sort(comparePyStr);
	if (browserWide.length) {
		throw new ValueError(
			`${browserWide.join(", ")} cannot differ between contexts of one browser: ` +
				"pass them to the launch instead. A context carries " +
				`${[...CONTEXT_IDENTITY_KEYS].sort(comparePyStr).join(", ")} and the ${CONTEXT_IDENTITY_PREFIXES.join(", ")} keys; ` +
				"its locale is the `locale` option.",
		);
	}
	const cores = overrides["navigator.hardwareConcurrency"];
	if (hardwareConcurrency && !isNone(cores) && cores !== hardwareConcurrency) {
		throw new ValueError(
			`navigator.hardwareConcurrency ${pyStr(cores)}: this browser runs on ${hardwareConcurrency} cores, ` +
				"which a page can measure whatever a context claims. Launch another browser for another count.",
		);
	}
	for (const key of ["webrtc:ipv4", "webrtc:ipv6"])
		if (key in overrides) validateIP(overrides[key]);
	const fonts = overrides.fonts;
	if (
		fonts !== undefined &&
		!(Array.isArray(fonts) && fonts.every((f) => typeof f === "string"))
	)
		throw new ValueError(
			`fonts: ${pyRepr(fonts)} is not a list of font family names`,
		);
	if ("voices" in overrides) validateVoices(overrides.voices);
}

function jsonKind(value: unknown): string {
	if (typeof value === "boolean") return "bool";
	if (typeof value === "number" || typeof value === "bigint") return "number";
	if (Array.isArray(value)) return "list";
	if (value === null) return "null";
	return typeof value;
}

/** An override replaces a value of its own type: a list of fonts with a list,
 * a count with a whole number. */
function checkOverrideTypes(config: Config, overrides: Config): void {
	for (const [key, value] of Object.entries(overrides)) {
		if (!(key in config)) continue;
		const old = config[key];
		if (
			jsonKind(value) !== jsonKind(old) ||
			(Number.isInteger(old) && !Number.isInteger(value))
		)
			throw new ValueError(
				`${key}: ${pyRepr(value)} is not a ${jsonKind(old)} like ${pyRepr(old)}`,
			);
	}
}

/** A user agent and a platform of two OSes are no device: refuse them rather
 * than redraw one to match the other, which would override the caller. */
function checkOsAgrees(config: Config): void {
	const uaOs = OS_NAMES[determineUaOs(config["navigator.userAgent"])];
	const platformOs = targetOsFromPlatform(config["navigator.platform"]);
	if (uaOs !== platformOs)
		throw new ValueError(
			`navigator.userAgent describes ${uaOs} but navigator.platform ` +
				`${pyRepr(config["navigator.platform"])} describes ${platformOs}: override both.`,
		);
}

/** Drop what was drawn from values that changed, so it is drawn again. */
function forgetDerived(
	config: Config,
	before: Config,
	keepKeys: Iterable<string>,
	localeChanged: boolean,
): void {
	const keep = new Set(keepKeys);
	const drop = (keys: string[], prefixes: string[] = []) => {
		for (const key of Object.keys(config)) {
			if (
				(keys.includes(key) || prefixes.some((p) => key.startsWith(p))) &&
				!keep.has(key)
			)
				delete config[key];
		}
	};
	if (MACHINE_KEYS.some((k) => config[k] !== before[k])) {
		drop(["fonts", "voices"], ["webGl:", "webGl2:"]);
		if (config["navigator.userAgent"] !== before["navigator.userAgent"])
			drop(["navigator.appVersion"]);
		if (config["navigator.platform"] !== before["navigator.platform"])
			drop(["navigator.oscpu"]);
	} else if (
		["webGl:vendor", "webGl:renderer"].some((k) => config[k] !== before[k])
	) {
		// Another GPU reports its own limits, extensions and precisions.
		keep.add("webGl:vendor");
		keep.add("webGl:renderer");
		drop([], ["webGl:", "webGl2:"]);
	}
	if (localeChanged) drop(["voices"]);
}

/** Playwright's form: a tag, or a language list whose first entry is the
 * locale (per-context-consistency.patch). */
function setContextLocale(config: Config, locale: string): void {
	const primary = locale.split(",")[0].trim();
	let parsed: Locale;
	if (primary.includes("-")) {
		parsed = normalizeLocale(primary);
	} else {
		verifyLocale(primary);
		parsed = new Locale(primary);
	}
	for (const key of [
		"locale:language",
		"locale:region",
		"locale:script",
		"locale:all",
	])
		delete config[key];
	config["locale:language"] = parsed.language;
	if (parsed.region) config["locale:region"] = parsed.region;
	if (parsed.script) config["locale:script"] = parsed.script;
	config["navigator.language"] = parsed.asString;
	if (locale.includes(",")) config["locale:all"] = locale;
}

/** The locale a context is opened with: the list as given, else the tag. */
function contextLocale(config: Config): string | undefined {
	return config["locale:all"] || config["navigator.language"] || undefined;
}

function drawFonts(
	osName: string,
	seed: number,
	key: unknown,
): string[] | null {
	try {
		return generateRandomFontSubset(osName, seed);
	} catch (e) {
		if (!isPyError(e, "OSError", "ValueError")) throw e;
		FallbackWarning.warn(
			"Drawing the font list",
			"the browser's launch-time fonts",
			e,
			key as string,
		);
		return null;
	}
}

function drawVoices(
	osName: string,
	seed: number,
	key: unknown,
	locale: string | null,
): Record<string, any> | null {
	try {
		return drawVoiceConfig(osName, locale, seed);
	} catch (e) {
		if (!isPyError(e, "OSError", "ValueError", "KeyError")) throw e;
		FallbackWarning.warn(
			"Drawing the speech voices",
			"the browser's launch-time voices",
			e,
			key as string,
		);
		return null;
	}
}

export interface DrawContextIdentityOptions {
	preset?: Preset | null;
	os?: string | null;
	ff_version?: string | null;
	locale?: string | null;
	timezone?: string | null;
	webrtc_ip?: string | null;
	geolocation?: {
		latitude: number;
		longitude: number;
		accuracy?: number;
	} | null;
	overrides?: Config | null;
	webgl_config?: [string, string] | null;
	device_pixel_ratio?: number | null;
	hardware_concurrency?: number | null;
	i_know_what_im_doing?: boolean;
	/**
	 * false when `device_pixel_ratio` is a desktop launch's display scale
	 * (launchMachine). A phone context then renders at its own device's ratio
	 * (Playwright's deviceScaleFactor): no phone has a desktop's 1.25 or 1.5.
	 */
	phone_launch?: boolean | null;
}

/**
 * A context's identity, `{salt, config}`, plain JSON a caller can store and
 * pass back to replay the same identity (Python: draw_context_identity).
 *
 * Without `identity`, a new one is drawn as a launch draws one. With it, its
 * values are kept and nothing is drawn, except what depends on a value this
 * call changes: another user agent, platform or screen is another machine,
 * whose fonts, voices and GPU are drawn again from the same salt; another GPU
 * brings its own WebGL tables; another locale draws the voices again.
 * `overrides` sets context identity keys before the dependent draws; a key
 * every context of the browser shares throws ValueError.
 */
export function drawContextIdentity(
	identity: ContextIdentity | null | undefined,
	{
		preset,
		os,
		ff_version,
		locale,
		timezone,
		webrtc_ip,
		geolocation,
		overrides,
		webgl_config,
		device_pixel_ratio,
		hardware_concurrency,
		i_know_what_im_doing = false,
		phone_launch,
	}: DrawContextIdentityOptions = {},
): ContextIdentity {
	// The ratio a phone identity must have: a phone launch's.
	const phoneRatio = phone_launch === false ? null : device_pixel_ratio;
	const ov: Config = { ...(overrides ?? {}) };
	dropAudioSeed(ov);
	checkOverrides(ov, hardware_concurrency);
	if (Object.keys(ov).length)
		LeakWarning.warn("context_overrides", i_know_what_im_doing);

	let salt: bigint;
	let config: Config;
	let before: Config | null = null;
	if (identity) {
		salt = BigInt(identity.salt);
		before = { ...identity.config };
		config = { ...before };
		// The device it was drawn as, which this browser must be able to be.
		const stored: Config = {};
		const cores = "navigator.hardwareConcurrency";
		if (cores in before && !(cores in ov)) stored[cores] = before[cores];
		checkOverrides(stored, hardware_concurrency);
	} else if (!isNone(preset)) {
		// As a launch from a preset dict: the same preset is the same identity.
		salt = identitySalt(preset);
		config = fromPreset(preset as Preset, ff_version, salt);
		// A recorded device renders at its own ratio (Playwright's deviceScaleFactor).
		const dpr = (preset as Preset).screen?.devicePixelRatio;
		if (pyTruthy(dpr)) config["window.devicePixelRatio"] = dpr;
	} else {
		salt = identitySalt();
		// On a phone launch, a phone renders at the launch's pixel ratio
		// whatever the context claims (layout.css.devPixelsPerPx is the whole
		// browser's).
		const fp =
			os === "android" && phoneRatio
				? generateAndroidFingerprint(phoneRatio)
				: generateFingerprint({ os: os ?? undefined });
		config = fromFpgen(fp, ff_version);
		// fpgen's Linux pool now and then pairs the Linux UA with a Windows
		// platform and oscpu, which launchOptions() corrects too.
		if (pyStr(get(config, "navigator.userAgent", "")).includes("Linux"))
			fixNavigatorArch(config, "lin");
		if (isMobileConfig(config))
			config["window.devicePixelRatio"] = fp.window?.devicePixelRatio;
		else if (device_pixel_ratio) {
			// The page renders at the launch's layout.css.devPixelsPerPx, so
			// the ratio moves to it, as a launch's does to a caller's scale.
			config["window.devicePixelRatio"] =
				fp.window?.devicePixelRatio || device_pixel_ratio;
			coherence.repairDevicePixelRatio(
				config,
				poolKeyFromPlatform(pyStr(get(config, "navigator.platform", ""))),
				device_pixel_ratio,
			);
		}
		// This path has no real display to reconcile against.
		raiseScreenToModernFloor(config);
	}

	const oldLocale = contextLocale(config);
	if (locale) setContextLocale(config, locale);
	if (timezone) config.timezone = timezone;
	if (webrtc_ip) {
		validateIP(webrtc_ip);
		delete config["webrtc:ipv4"];
		delete config["webrtc:ipv6"];
		config[validIPv4(webrtc_ip) ? "webrtc:ipv4" : "webrtc:ipv6"] = webrtc_ip;
	}
	if (geolocation) {
		for (const key of ["latitude", "longitude", "accuracy"] as const) {
			delete config[`geolocation:${key}`];
			if (key in geolocation) config[`geolocation:${key}`] = geolocation[key];
		}
	}
	checkOverrideTypes(config, ov);
	const drawnWindow: Config = {};
	for (const k of WINDOW_SIZE_KEYS) drawnWindow[k] = config[k];
	Object.assign(config, ov);
	fitWindowToCaller(config, Object.keys(ov), drawnWindow);
	const ratio = config["window.devicePixelRatio"];
	if (
		phoneRatio &&
		isMobileConfig(config) &&
		!isNone(ratio) &&
		ratio !== phoneRatio
	) {
		throw new ValueError(
			`window.devicePixelRatio ${pyStr(ratio)}: this phone launch renders at ${pyStr(phoneRatio)} ` +
				"(layout.css.devPixelsPerPx is the whole browser's). Launch another browser for another ratio.",
		);
	}
	if (before)
		forgetDerived(
			config,
			before,
			Object.keys(ov),
			contextLocale(config) !== oldLocale,
		);
	if ("navigator.userAgent" in ov || "navigator.platform" in ov)
		checkOsAgrees(config);
	if (hardware_concurrency)
		config["navigator.hardwareConcurrency"] = hardware_concurrency;

	completeContextIdentity(
		config,
		salt,
		os,
		webgl_config,
		new Set(Object.keys(ov)),
		hardware_concurrency,
		device_pixel_ratio,
	);
	return { salt: salt.toString(), config: asJson(config) as Config };
}

/**
 * An identity is stored as JSON. fpgen's tables hold a few integers above
 * 2**53 (parsePyJson keeps them as bigint); they were recorded as JSON numbers,
 * so a number holds them with the same digits.
 */
function asJson(value: unknown): unknown {
	if (typeof value === "bigint") {
		const n = Number(value);
		if (String(n) !== value.toString())
			throw new Error(`${value} cannot be stored as a JSON number`);
		return n;
	}
	if (Array.isArray(value)) return value.map(asJson);
	if (value && typeof value === "object")
		return Object.fromEntries(
			Object.entries(value).map(([k, v]) => [k, asJson(v)]),
		);
	return value;
}

/** Draw what the identity lacks, from its salt, and repair it as a launch does. */
function completeContextIdentity(
	config: Config,
	salt: bigint,
	os: string | null | undefined,
	webglConfig: [string, string] | null | undefined,
	overridden: Set<string>,
	hardwareConcurrency: number | null | undefined,
	devicePixelRatio: number | null | undefined,
): void {
	if (!("navigator.appVersion" in config)) setAppVersion(config);
	if (!("navigator.oscpu" in config)) {
		const oscpu = oscpuFromPlatform(
			pyStr(get(config, "navigator.platform", "")),
		);
		if (oscpu) config["navigator.oscpu"] = oscpu;
	}

	const plat = pyStr(get(config, "navigator.platform", ""));
	const osName = targetOsFromPlatform(plat);
	const targetOs: TargetOS = POOL_KEYS[os ?? ""] ?? poolKeyFromPlatform(plat);
	const mobile = isMobileConfig(config);
	const key = config["navigator.userAgent"];
	const seed = identitySeed(config, salt);

	if (!("fonts" in config)) {
		const fonts = mobile ? androidFonts() : drawFonts(osName, seed, key);
		if (fonts !== null) config.fonts = fonts;
	}
	if (!("voices" in config) && !("voices:speechd" in config)) {
		const voices = drawVoices(
			osName,
			seed,
			key,
			config["navigator.language"] ?? null,
		);
		if (voices !== null) Object.assign(config, voices);
	}

	if (
		!pyTruthy(config["webGl:vendor"]) ||
		!pyTruthy(config["webGl:renderer"])
	) {
		if (webglConfig) {
			Object.assign(config, webglForGpu(targetOs, ...webglConfig, seed));
		} else if (mobile) {
			[config["webGl:vendor"], config["webGl:renderer"]] = androidGpu(seed);
		} else {
			// The GPU agrees with the screen and cores, as at launch (#729).
			Object.assign(
				config,
				sampleWebglForScreen(
					targetOs,
					config["screen.width"],
					config["screen.height"],
					seed,
					config["navigator.hardwareConcurrency"],
				),
			);
		}
	} else if (
		!mobile &&
		!Object.keys(config).some(
			(k) =>
				k.startsWith("webGl:parameters") ||
				k.startsWith("webGl:supportedExtensions"),
		)
	) {
		// A named GPU reports that GPU's limits, not the launch's.
		Object.assign(
			config,
			webglForGpu(
				targetOs,
				config["webGl:vendor"],
				config["webGl:renderer"],
				seed,
			),
		);
	}
	delete config.webGl2Enabled;

	// The whole-identity repairs launchOptions() applies, so the context
	// reports what a relaunch with its identity does. What the caller set wins.
	const pinned: Config = {};
	for (const k of overridden) if (k in config) pinned[k] = config[k];
	const ratio = config["window.devicePixelRatio"];
	if (pyTruthy(ratio) && (mobile || ratio === devicePixelRatio)) {
		// A phone's ratio is its device's, and either is the one the launch
		// renders at; the desktop display modes coherence knows do not apply.
		pinned["window.devicePixelRatio"] = ratio;
	}
	coherence.apply(config, targetOs);
	Object.assign(config, pinned);
	// The browser's own cores win: a page measures them whatever the context claims.
	if (hardwareConcurrency)
		config["navigator.hardwareConcurrency"] = hardwareConcurrency;

	// The window the identity claims, fitted to the screen the browser reports
	// for it as launchOptions() fits the launch's.
	followBaselineProtection(config, poolKeyFromPlatform(plat));
	clampWindowDimensions(config);
	clampWindowPosition(config);
	// Unset, a launch reports where its window is: 0, 0 for an unplaced one.
	for (const k of ["window.screenX", "window.screenY"])
		config[k] = config[k] || 0;
}

/**
 * The init script and Playwright context options (camelCase) that put
 * `identity` on a context. Draws nothing: the same identity always renders
 * the same.
 */
export function renderContextIdentity(
	identity: ContextIdentity,
	ffVersion?: string | null,
	iKnowWhatImDoing = false,
): Omit<ContextFingerprint, "identity"> {
	const config: Config = { ...identity.config };
	if (ffVersion && pyTruthy(config["navigator.userAgent"])) {
		// A stored identity opened on a newer browser claims that browser.
		config["navigator.userAgent"] = String(config["navigator.userAgent"])
			.replace(/Firefox\/\d+\.0/, `Firefox/${ffVersion}.0`)
			.replace(/rv:\d+\.0/, `rv:${ffVersion}.0`);
	}
	const mobile = isMobileConfig(config);

	const initScript = buildInitScript({
		navigatorPlatform: config["navigator.platform"],
		navigatorOscpu: config["navigator.oscpu"],
		navigatorUserAgent: config["navigator.userAgent"],
		navigatorAppVersion: config["navigator.appVersion"],
		hardwareConcurrency: config["navigator.hardwareConcurrency"],
		webglVendor: config["webGl:vendor"],
		webglRenderer: config["webGl:renderer"],
		screenWidth: config["screen.width"],
		screenHeight: config["screen.height"],
		screenColorDepth: config["screen.colorDepth"],
		windowX: config["window.screenX"] ?? 0,
		windowY: config["window.screenY"] ?? 0,
		timezone: config.timezone,
		fontList: config.fonts,
		speechVoices:
			"voices:speechd" in config
				? { speechd: config["voices:speechd"] }
				: config.voices,
		webrtcIP: ["webrtc:ipv4", "webrtc:ipv6"]
			.filter((k) => config[k])
			.map((k) => config[k]),
		webglConfig: Object.fromEntries(
			Object.entries(config).filter(
				([k]) =>
					(k.startsWith("webGl:") || k.startsWith("webGl2:")) &&
					k !== "webGl:vendor" &&
					k !== "webGl:renderer",
			),
		),
	});

	const contextOptions: Record<string, any> = {};
	if (pyTruthy(config["navigator.userAgent"]))
		contextOptions.userAgent = config["navigator.userAgent"];
	const sw = config["screen.width"];
	const sh = config["screen.height"];
	if (mobile) {
		// The launch-wide `mobile` switch cannot differ per context, but
		// Playwright's own options reach the same places through Juggler:
		// hasTouch gives the touch-only pointer and touch events, isMobile the
		// meta viewport (Responsive Design Mode, for an Android UA only).
		contextOptions.hasTouch = true;
		if (firefoxAcceptsIsMobile()) contextOptions.isMobile = true;
		LeakWarning.warn("mobile_resources", iKnowWhatImDoing);
		// Juggler reads the screen size to report screen.orientation.
		if (pyTruthy(sw) && pyTruthy(sh))
			contextOptions.screen = { width: sw, height: sh };
	}
	if (pyTruthy(config["window.devicePixelRatio"]))
		contextOptions.deviceScaleFactor = config["window.devicePixelRatio"];
	if (pyTruthy(sw) && pyTruthy(sh)) {
		// Juggler sizes the real window to this viewport plus the browser's
		// chrome, and outerWidth/outerHeight report that window. The config
		// claims the same inner size, so a relaunch with it reports this page.
		const viewport = {
			width: config["window.outerWidth"] || sw,
			height: (config["window.outerHeight"] || sh) - BROWSER_CHROME_HEIGHT,
		};
		contextOptions.viewport = viewport;
		if (!mobile) {
			config["window.innerWidth"] = viewport.width;
			config["window.innerHeight"] = viewport.height;
		}
	}
	if (pyTruthy(config.timezone)) contextOptions.timezoneId = config.timezone;
	const locale = contextLocale(config);
	if (locale) contextOptions.locale = locale;
	if ("geolocation:latitude" in config && "geolocation:longitude" in config) {
		contextOptions.geolocation = {
			latitude: config["geolocation:latitude"],
			longitude: config["geolocation:longitude"],
			...("geolocation:accuracy" in config
				? { accuracy: config["geolocation:accuracy"] }
				: {}),
		};
		contextOptions.permissions = ["geolocation"];
	}

	return { init_script: initScript, context_options: contextOptions, config };
}

/**
 * Draw (or replay) a context identity and render it (Python:
 * generate_context_fingerprint).
 */
export function generateContextFingerprint({
	identity,
	config_overrides,
	...options
}: DrawContextIdentityOptions & {
	identity?: ContextIdentity | null;
	config_overrides?: Config | null;
} = {}): ContextFingerprint {
	const drawn = drawContextIdentity(identity, {
		...options,
		overrides: config_overrides,
	});
	return {
		...renderContextIdentity(
			drawn,
			options.ff_version,
			options.i_know_what_im_doing,
		),
		identity: drawn,
	};
}

// ---------------------------------------------------------------------------
// fpgen fingerprints
// ---------------------------------------------------------------------------

/** Casts an fpgen fingerprint node onto Camoufox config properties. */
function castToProperties(
	camoufoxData: Config,
	castEnum: Record<string, any>,
	fpDict: Record<string, any>,
	ffVersion?: string | number | null,
): void {
	for (const [key, raw] of Object.entries(fpDict)) {
		// Ignore non-truthy values
		if (!pyTruthy(raw)) continue;
		const typeKey = castEnum[key];
		if (!pyTruthy(typeKey)) continue;
		if (isPlainObject(raw)) {
			castToProperties(camoufoxData, typeKey, raw, ffVersion);
			continue;
		}
		let data: any = raw;
		// fpgen carries header values as a list; a single string is the value.
		if (Array.isArray(data)) {
			if (data.length === 1 && typeof data[0] === "string") data = data[0];
			else continue;
		}
		if (
			typeof typeKey === "string" &&
			typeKey.startsWith("screen.") &&
			(typeof data === "boolean" ||
				(typeof data === "number" && Number.isInteger(data))) &&
			Number(data) < 0
		) {
			data = 0;
		}
		if (ffVersion && typeof data === "string") {
			data = data.replace(
				/(?<!\d)(1[0-9]{2})(\.0)(?!\d)/g,
				(_m, _v, dot) => `${ffVersion}${dot}`,
			);
		}
		camoufoxData[typeKey] = data;
	}
}

/** Sets window.screenY from the generated screenX value. */
function handleScreenXY(
	camoufoxData: Config,
	fingerprint: Record<string, any>,
): void {
	if ("window.screenY" in camoufoxData) return;
	const screen = pyTruthy(fingerprint.screen) ? fingerprint.screen : {};
	const window = pyTruthy(fingerprint.window) ? fingerprint.window : {};
	const screenX = window.screenX;
	if (!pyTruthy(screenX)) {
		camoufoxData["window.screenX"] = 0;
		camoufoxData["window.screenY"] = 0;
		return;
	}
	if (Number.isInteger(screenX) && screenX >= -50 && screenX <= 50) {
		camoufoxData["window.screenY"] = screenX;
		return;
	}
	// The generator thinks the browser is windowed. Randomly generate a screenY.
	const screenY = num(screen.availHeight || 0) - num(window.outerHeight || 0);
	if (screenY === 0) camoufoxData["window.screenY"] = 0;
	else if (screenY > 0)
		camoufoxData["window.screenY"] = random.randrange(0, screenY);
	else camoufoxData["window.screenY"] = random.randrange(screenY, 0);
}

/** Converts an fpgen fingerprint to a Camoufox config. */
export function fromFpgen(
	fingerprint: Record<string, any>,
	ffVersion?: string | number | null,
): Config {
	const camoufoxData: Config = {};
	castToProperties(camoufoxData, FPGEN_DATA, fingerprint, ffVersion);
	handleScreenXY(camoufoxData, fingerprint);
	setAppVersion(camoufoxData);
	return camoufoxData;
}

/** Sets a custom outer window size and centers it in the screen (in place). */
export function handleWindowSize(
	fp: Record<string, any>,
	outerWidth: number,
	outerHeight: number,
): void {
	fp.screen ??= {};
	fp.window ??= {};
	const screen = fp.screen;
	const window = fp.window;

	window.screenX =
		(window.screenX || 0) +
		Math.floor(((screen.width || outerWidth) - outerWidth) / 2);
	window.screenY = Math.floor(
		((screen.height || outerHeight) - outerHeight) / 2,
	);

	if (pyTruthy(window.innerWidth)) {
		window.innerWidth = Math.max(
			outerWidth - (window.outerWidth || 0) + window.innerWidth,
			0,
		);
	}
	if (pyTruthy(window.innerHeight)) {
		window.innerHeight = Math.max(
			outerHeight - (window.outerHeight || 0) + window.innerHeight,
			0,
		);
	}
	window.outerWidth = outerWidth;
	window.outerHeight = outerHeight;
}

export interface GenerateFingerprintOptions {
	/** Outer window size [width, height], applied after generation. */
	window?: readonly [number, number] | null;
	/** A bound on the generated screen (best-effort, see below). */
	screen?: Screen | null;
	/** Camoufox OS name(s): 'linux', 'macos', 'windows', 'android' (or lin/mac/win). */
	os?: string | readonly string[] | null;
	/** Any other fpgen conditions. */
	[condition: string]: any;
}

let androidDevices: Record<string, any> | null = null;

function loadAndroidDevices(): Record<string, any> {
	androidDevices ??= loadDataFile<Record<string, any>>("android-devices.json");
	return androidDevices;
}

/**
 * A recorded Firefox for Android GPU (android-devices.json `gpus`), drawn by
 * its weight. fpgen records no phone GPUs, so only the two strings are a
 * phone's: every other WebGL parameter is the host's.
 */
export function androidGpu(seed?: number | bigint | null): [string, string] {
	const gpus: Record<string, any>[] = loadAndroidDevices().gpus;
	const gpu = rng(seed).choices(gpus, {
		weights: gpus.map((g) => g.weight),
	})[0];
	return [gpu.vendor, gpu.renderer];
}

export function androidGpus(): [string, string][] {
	return loadAndroidDevices().gpus.map((g: Record<string, any>) => [
		g.vendor,
		g.renderer,
	]);
}

/**
 * A Firefox for Android phone, in fpgen's fingerprint shape. The screen and
 * window are one recorded device's, drawn by its weight. The whole screen is
 * available, as Firefox for Android reports it. With `devicePixelRatio`, only a
 * device that renders at it.
 */
function generateAndroidFingerprint(
	devicePixelRatio?: number | null,
): Record<string, any> {
	const android = loadAndroidDevices();
	const devices: Record<string, any>[] = android.devices.filter(
		(d: Record<string, any>) =>
			devicePixelRatio == null ||
			Math.abs(d.window.devicePixelRatio - devicePixelRatio) < 1e-9,
	);
	if (!devices.length)
		throw new ValueError(
			`No recorded phone has a device pixel ratio of ${devicePixelRatio}`,
		);
	const device = random.choices(devices, {
		weights: devices.map((d) => d.weight),
	})[0];
	const screen = device.screen;
	return {
		navigator: { ...android.navigator },
		screen: {
			...screen,
			pixelDepth: screen.colorDepth,
			availWidth: screen.width,
			availHeight: screen.height,
			availLeft: 0,
			availTop: 0,
		},
		window: { ...device.window, screenX: 0, screenY: 0 },
	};
}

/**
 * Generates a Firefox fingerprint with fpgen (the model must be installed:
 * `await ensureModel()` from fpgen).
 *
 * `screen` bounds the generated screen; `window` overrides the outer window
 * size afterwards; `os` is Camoufox's name for the platform; anything else is
 * passed to fpgen as a condition. fpgen has no Firefox for Android, so
 * 'android' draws a phone from android-devices.json, and a list naming it
 * picks one OS uniformly first.
 */
export function generateFingerprint({
	window,
	screen,
	os,
	...conditions
}: GenerateFingerprintOptions = {}): Record<string, any> {
	let names = os?.length ? (typeof os === "string" ? [os] : [...os]) : [];
	if (names.includes("android")) names = [random.choice(names)];
	let fingerprint: Record<string, any>;
	if (names.length === 1 && names[0] === "android") {
		fingerprint = generateAndroidFingerprint();
	} else {
		fingerprint = generateFpgenFingerprint(names, screen, conditions);
	}
	if (window) handleWindowSize(fingerprint, window[0], window[1]);
	return fingerprint;
}

function generateFpgenFingerprint(
	names: string[],
	screen: Screen | null | undefined,
	conditions: Record<string, any>,
): Record<string, any> {
	if (names.length) {
		const resolved = names.map((n) => {
			const v = FPGEN_OS[String(n).toLowerCase()];
			if (!v) throw new Error(`Unknown OS for fingerprint generation: '${n}'`);
			return v;
		});
		// fpgen takes one value or a predicate, not a list of alternatives.
		// DIVERGENCE from Python: fpgen hands a predicate the CASEFOLDED value
		// ("linux"), so Python's `lambda v: v in set(resolved)` compares it with
		// "Linux" and never matches -- os=['linux', 'windows'] always raises
		// InvalidConstraints there. The comparison here is casefolded, so a
		// list of OSes works.
		const allowed = new Set(resolved.map((r) => r.toLowerCase()));
		conditions.os =
			resolved.length === 1
				? resolved[0]
				: (v: unknown) => allowed.has(String(v).toLowerCase());
	}
	const screenConditions = screen ? screen.asConditions() : {};
	let fingerprint: Record<string, any>;
	try {
		fingerprint = generate({
			browser: "Firefox",
			...conditions,
			...screenConditions,
		});
	} catch (err) {
		if (
			!Object.keys(screenConditions).length ||
			!(err instanceof InvalidConstraints)
		)
			throw err;
		// The screen bound is best-effort: a display the pool has nothing to fit
		// must not stop a fingerprint being generated. clampScreenToDisplay()
		// still bounds the result afterwards.
		fingerprint = generate({ browser: "Firefox", ...conditions });
	}
	return fingerprint;
}
