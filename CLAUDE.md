@AGENTS.md

# This fork (introvert/camoufox)

AGENTS.md is upstream's (daijro/camoufox) and applies here too. What differs in
this fork:

## Syncing with upstream

Upstream is `https://github.com/daijro/camoufox`, merged in with a merge commit,
never rebased. The fork's own work lives in:

- patches upstream does not have: `mobile-meta-viewport`, `navigator-config-keys`,
  `pdf-viewer-spoofing`, `per-context-consistency`, `privacy-signals-spoofing`,
  `proxy-auth-isolation`, `webgl-headless-egl`, `webrequest-blocking-timeout`,
  `window-orientation`, `window-position-wm-placement` (daijro/camoufox#822), and
  the `mobile` additions to `force-default-pointer` and
  `touchscreen-fingerprint-spoofing`, and the Linux and Android answer in
  `pointer-lock-unadjusted`
- Juggler: mobile mode, orientation, visual-viewport input mapping, proxy auth
  isolation, the robust Promise-evaluate attach, HTTP credential arrays. Pages
  never enter Responsive Design Mode, as upstream wants, except an `isMobile`
  context with an Android user agent (`PageTarget._usesRDM`)
- `browser/settings/properties.json`: the keys those patches read stay live,
  including several upstream marked removed
- the Python launcher's Android persona (`os="android"`) and the guards in
  `browser/tests/playwright/patches/` for all of the above

After a merge, replay the stack on clean Firefox sources before anything else:
`make -C browser verify-patches` (needs the source tarball or a prepared source
dir). MaskConfig's API is upstream's: `GetBool()` is false for an unset key,
`GetOptionalBool()` tells unset from false.

## Faster iteration

```bash
CAMOUFOX_DEV_BUILD=1 make -C browser dir   # local patch work: no --enable-release (never for a shipped build)
make -C browser sync build-js              # Juggler / settings / other additions/: ./mach build faster, seconds
make -C browser build-cpp                  # C++/Rust only: ./mach build binaries
make -C browser verify-patches             # replay the stack on clean upstream files, no make dir
make -C browser verify-patches compare=true  # ...and fail if the source dir holds edits no patch records
python3 browser/scripts/patchstack.py regen browser/patches/<name>.patch  # rewrite one patch from the tree
```

- The build uses sccache when present (`mach bootstrap` installs it; it caches
  Rust too), else ccache. `CCACHE_MAXSIZE` / `SCCACHE_CACHE_SIZE` default to 20G.
  Docker keeps both caches in the `/root/.mozbuild` volume.
- `make dir` does not clobber the object directory: re-patching recompiles only
  what the patches touch. `CAMOUFOX_CLOBBER=1` restores the from-scratch reset.
- `make set-target` only rewrites the mozconfig, and the default target is the
  host.

## Releasing

Every release follows `docs/RELEASING.md`. Two rules agents must not skip:

- **Document what was fixed.** Each release gets a `CHANGELOG.md` entry, written
  before the build: one bullet per fix saying what was wrong, what is true now and
  how it was verified. Skipped upstream PRs are listed with the reason. The GitHub
  release body is that entry.
- **Prove nothing broke since the previous release.** Run the full guard suite on
  the previous release and on the candidate, on the same idle host, then run
  `python3 -m ci.compare_guard_runs prev/ new/`. A guard that passed before and
  fails now blocks the release until it is fixed, or until reruns on its own show
  it is the host's and it is waived with that reason. The result goes in the
  changelog entry.

Upstream's `release.yml` publishes the `camoufox` packages to PyPI and npm, so it
only runs by hand here. Browser releases come from `build.yml`: pushing a tag
drafts a release of linux and macos on x86_64 and arm64. The tag run first looks
for a successful pull request run of `build.yml` whose head holds the tag's
tree. A merge commit has a different sha than the branch tip it merged, but the
same tree when the branch was up to date with `main`, so tag the merge of an
up-to-date pull request and the release takes that run's zips in a few minutes
instead of building again for about two hours per architecture. The log says
which run it reused, or that none matched and it is building.

When the trees differ in a way that does not matter, copy a run's zips onto the
release by hand instead (cancel the tag's build first):

```bash
gh workflow run copy-prebuilt-release.yml -f run_id=<pr build run> -f tag=<tag>
```

The release number in `browser/upstream.sh` continues the fork's own sequence,
not upstream's.
