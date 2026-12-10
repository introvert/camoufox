"""
Under a per-context font mask, measureText and @font-face local() must agree.

Both routes answer "is this family installed", and in a genuine Firefox they
resolve from the same font list, so they cannot disagree. The per-context
list (window.setFontList) filtered measureText through
FindAndAddFamiliesLocked, but the local() route in gfxUserFontSet only
consulted the global CAMOU_CONFIG allowlist, which a per-context launch does
not set: local() loaded the host's real families while measureText hid them
(daijro/camoufox#759).

The launch is raw (no global fonts allowlist), so only the per-context list
filters. Families that are locally loadable are discovered unmasked first;
a context then excludes several of them and keeps the rest, generics
included so the measureText baselines still resolve.

What PASS means: every excluded family is hidden from both routes, and from
local() in a worker of that context (alone, and after a url() source that
fails, which the worker tries on the main thread), and a kept family shows on
all of them. Fewer than five locally loadable candidates, or
fewer than three excluded ones, fails instead of passing: the probe would
prove nothing about the routes.

    python browser/tests/playwright/patches/context-font-local-routes.py
"""

import asyncio
import json
import sys
from importlib.resources import files
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

CAMOUFOX = files("camoufox")

# Families a generic (monospace/serif) can resolve to on a stock host. They
# stay in the context's list so the baselines measure what they measured
# unmasked; they are not chosen as excluded targets or the kept control.
GENERIC_FAMILIES = {
    "DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono",
    "Liberation Sans", "Liberation Serif", "Liberation Mono",
    "Noto Sans", "Noto Serif", "Noto Sans Mono",
}

PROBE = """async (fonts) => {
  const ctx = document.createElement('canvas').getContext('2d');
  const text = 'mmmmmmmmmmlli1WQ@#';
  const width = font => { ctx.font = font; return ctx.measureText(text).width; };
  const bases = ['monospace', 'serif'].map(g => [g, width(`72px ${g}`)]);
  const byWidth = f => bases.some(([g, b]) => width(`72px "${f}", ${g}`) !== b);
  const out = [];
  for (const [i, f] of fonts.entries()) {
    let local = false;
    try {
      const face = new FontFace('probe' + i, 'local("' + f + '")');
      await face.load();
      local = face.status === 'loaded';
    } catch (e) { local = false; }
    out.push({font: f, width: byWidth(f), local});
  }
  return out;
}"""


# Page script, because the page creates the worker: local() for each family
# in a dedicated worker, whose font set has no document.
WORKER_PAGE = """<script>
const worker = new Worker(URL.createObjectURL(new Blob([`
  onmessage = async (e) => {
    const out = {};
    const loads = async (src) => {
      try {
        const face = new FontFace('w', src);
        await face.load();
        return face.status === 'loaded';
      } catch (err) { return false; }
    };
    for (const f of e.data) {
      const local = 'local("' + f + '")';
      out[f] = [await loads(local), await loads('url(http://127.0.0.1:9/missing.woff2), ' + local)];
    }
    postMessage(out);
  };
`])));
const report = (data) => { document.documentElement.dataset.local = JSON.stringify(data); };
worker.onmessage = (e) => report(e.data);
worker.onerror = (e) => report({error: e.message || 'worker failed'});
worker.postMessage(%s);
</script>"""


def candidates() -> list:
    lists = json.loads((CAMOUFOX / "fonts.json").read_text())
    return sorted(set().union(*lists.values()) | GENERIC_FAMILIES)


async def main() -> int:
    from playwright.async_api import async_playwright

    binary = resolve_binary()
    print(f"Binary: {binary}")
    async with async_playwright() as p:
        browser = await p.firefox.launch(executable_path=str(binary), headless=True)
        try:
            page = await browser.new_page()
            await page.goto("about:blank")
            unmasked = await page.evaluate(PROBE, candidates())
            await page.close()

            # The probe is sound only for families both routes can see
            # unmasked, as in the issue's control row.
            loadable = [r["font"] for r in unmasked if r["width"] and r["local"]]
            print(f"  locally loadable families: {len(loadable)}")
            if len(loadable) < 5:
                print("FAIL: fewer than five candidate families load locally; "
                      "the two routes cannot be compared")
                return 1

            targets = [f for f in loadable if f not in GENERIC_FAMILIES][:7]
            if len(targets) < 3:
                targets = loadable[:7]
            if len(targets) >= len(loadable):  # leave at least one kept control
                targets = targets[:len(loadable) - 1]
            kept = [f for f in loadable if f not in targets]
            control = next((f for f in kept if f not in GENERIC_FAMILIES), kept[0])
            allowed = sorted((set(kept) | GENERIC_FAMILIES) - set(targets))
            print(f"  excluded by the context list: {len(targets)}; kept control: {control}")

            context = await browser.new_context()
            await context.add_init_script(
                f"if (typeof setFontList === 'function') "
                f"setFontList({json.dumps(','.join(allowed))});")
            page = await context.new_page()
            await page.goto("about:blank")
            masked = await page.evaluate(PROBE, targets + [control])
            await page.set_content(WORKER_PAGE % json.dumps(targets + [control]))
            handle = await page.wait_for_function("() => document.documentElement.dataset.local")
            in_worker = json.loads(await handle.json_value())
            if "error" in in_worker:
                print(f"FAIL: the worker probe failed: {in_worker['error']}")
                return 1
            await context.close()
        finally:
            await browser.close()

    failures = []
    for row in masked:
        font = row["font"]
        alone, after_url = in_worker.get(font, [None, None])
        shown = (row["width"], row["local"], alone, after_url)
        detail = (f"measureText={row['width']}, local()={row['local']}, "
                  f"worker local()={alone}, worker local() after url()={after_url}")
        if font in targets:
            if shown != (False, False, False, False):
                failures.append(f"{font}: excluded by the context list but {detail}")
        elif shown != (True, True, True, True):
            failures.append(f"{font}: kept by the context list but {detail}")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print(f"PASS: {len(targets)} excluded families are hidden from both routes and in a worker, "
          f"and {control} shows on all three")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
