# Releasing a browser build (introvert/camoufox)

Every release follows these steps, in order, and nothing ships until the regression
check in step 4 is clean. Agents read this through CLAUDE.md.

## 1. Gather what goes in

- Merge upstream (`git fetch upstream`, merge commit, never rebase). A squashed fork
  commit hides upstream's shas, so check content, not ancestry: for each upstream commit
  since the last merge, check that its files are on `main` (`git cat-file -e main:<path>`)
  or that `git diff <c>^ <c> | git apply --check -R` passes.
- Review the open upstream pull requests. Take a fix only after reading its diff, and
  where it changes behaviour, after reproducing the bug on the previous release. If you
  skip one, say why in the changelog's "Not taken from upstream" section.
- Check for a newer Firefox: `curl -s https://product-details.mozilla.org/1.0/firefox_versions.json`
  (`LATEST_FIREFOX_VERSION`). A new X.0 needs the Remote Settings version-filter check
  (see CHANGELOG 161.0-beta.46).
- Bump `release=` in `browser/upstream.sh`. It continues the fork's own sequence.

## 2. Write the changelog entry first

Add `## <version>-<release> (unreleased)` at the top of `CHANGELOG.md`:

- **Fixed:** one bullet per user-visible fix. Say what was wrong, what is true now,
  the PR or issue, and how it was verified (a repro on the previous release, a guard,
  a unit test).
- **Not taken from upstream:** each skipped upstream PR and why.
- **Checked against <previous>:** filled in at step 4.

A fix that cannot be stated in one bullet is not understood yet.

## 3. Build: this machine's target first

Build Linux x86_64 first, in the build container (`TARGETS=linux:x86_64`, `multibuild.py`),
and run step 4 on it. Build the other targets (`linux:arm64`, `macos:arm64`,
`macos:x86_64`) only after the x86_64 build passes and the maintainer confirms. Only
Linux x86_64 is tested here, and the release notes say so.

Then seed every package's uBlock Origin
(daijro/camoufox#1159; upstream does this in `release.yml`, which this fork cannot
push). The Linux x86_64 build generates the seed, and every zip takes the same one:

```bash
unzip -q dist/camoufox-<v>-lin.x86_64.zip -d /tmp/seed-src
bash browser/scripts/seed-ubo.sh /tmp/seed-src /tmp/seed-out
for z in dist/camoufox-<v>-*.zip; do python3 browser/scripts/fetch-ubo.py inject "$z" /tmp/seed-out/camoufox-seed; done
```

Run the step 4 regression check on the seeded Linux zip, not on the raw build:
`ubo-seeded-start` fails on an unseeded browser. It is skipped only on CI, while
`tests.yml` cannot seed.

## 4. Regression check against the previous release

Run the full guard suite on the previous release and on the candidate, on the same
host, one after the other, with no build loading the CPU. Keep the evidence:

```bash
# once per binary; <dir> is prev/ or new/
xvfb-run -a python3 -m ci.run_patch_guards --group spoofing   --binary <bin> --evidence-dir <dir>
xvfb-run -a python3 -m ci.run_patch_guards --group automation --binary <bin> --evidence-dir <dir>
xvfb-run -a python3 -m ci.run_patch_guards --group parity     --binary <bin> --evidence-dir <dir>

python3 -m ci.compare_guard_runs prev/ new/ --markdown
```

- Get the previous release from its GitHub release and extract it with `unzip`.
  Python's `zipfile` drops file modes; without its exec bit, `gfxtest` fails WebGL with
  "Exhausted GL driver options".
- **Regressed** (passed on the previous release, fails on the candidate) blocks the
  release. Rerun the guard on its own on both binaries
  (`--only <guard name without .py>`, three times). If it still fails only on the
  candidate, fix it. If it passes everywhere when run alone, waive it with the reason:
  `--waive patches/<guard>.py="<reason>"`.
- A **new guard** that fails blocks the release too.
- **Fail on both** is the host or a known gap, not a regression. List it in the
  changelog anyway.
- Run the unit suites as well: `ci/tests`, Python (`python/tests`), TypeScript
  (`pnpm test` with `CAMOUFOX_PYTHON` set) and Juggler (`node --test browser/tests/juggler/*.test.mjs`).
  A test that passed on the previous release's commit and fails now is a regression.

Paste the comparison into the changelog entry's "Checked against" section, with the
pass counts per group.

## 5. Merge and release

- Open a PR with the changelog entry, merge it, and tag the merge
  (`v<version>-<release>`).
- Upload the four zips and `SHA256SUMS.txt`. Releases are pre-releases.
- Replace "(unreleased)" with the date. The GitHub release body is the changelog
  entry.
- Verify the uploaded zip: download it, check `sha256sum -c`, and compare its
  `camoufox-bin` and `omni.ja` with the tested build.

## Host notes (EPYC 7452 build host)

`getter-cost-parity` (idle cores at 1.5 GHz) and `driven-move-coalescing` (driver
pacing) are timing guards. They fail here whenever a build or another test loads the
CPU, and sometimes even when idle; they pass on CI. On the idle host for beta.47 both
passed on both releases (119/119). When one fails on both binaries, the comparison
shows "fail on both", which is the host, not a regression; rerun it alone before
listing it. `main-world-eval-globals` occasionally fails in a full run and passes
when run on its own.
