# Changelog

## [0.9.1] — 2026-12-13 — door-kit shim no longer loops on itself

### Fixed
- **`bin/door-kit` can no longer exec itself.** The shim ended in a bare `exec door-kit "$@"`. When it, or another plugin's identical shim, came first on PATH, it re-exec'd itself forever, and a ship's `door-kit check` gate hung with no output (2026-12-13: 17 min). It is now a verbatim copy of run-to-completion's `install/door-kit-shim.sh` (1.16.1). That shim skips its own directory and every shim on PATH, execs the real tool, and exits 127 with one line when only shims are found.

## [0.9.0] — 2026-12-11 — dependency floor: door kit vendored, hooks routed through it, floors declared (python 3.9 / shell 3.2)

### Added — dependency floor (floor-rollout plan, Task 7 instance for check-code)

- **Door kit vendored** (`lib/door/` via `door-kit vendor`; drift-gated by `bin/door-kit check`,
  which rtc-ship now runs as a ship gate for any repo with `lib/door/door-kit.json`): POSIX sh
  door helpers (`door_need_python`, `door_need_uv`, `door_once`, `door_exec`) plus the pinned
  private uv 0.13.9 with dual-verified checksums. On an untouched Mac — no Command Line Tools,
  so `/usr/bin/python3` is only Apple's installer shim — a door prints ONE reason naming the
  root-free route instead of crashing or opening an install dialog.
- **All hooks route through `bin/cc-door --hook`**; the CLI door is `bin/check-code` (sh
  wrapper → `cc-door` → `bin/check-code.py`). Hook mode prints the reason once per session on
  stdout and exits 0, so the session never breaks; interactive mode offers the private
  uv-fetched Python once per session on a TTY only. A non-interactive door never downloads.
- **Floors declared** in `rtc-ship.json`: `python_floor` 3.9, `shell_floor` 3.2, with
  `tests/test_doors.sh` (floor-sandbox probes asserting every door WORKS/REASON at the base
  floor) as the floor test command. Gate receipt: `rtc-ship.sh --test-only` EXIT:0 — suite
  322 passed, door-kit check pass, python floor (3.9) pass, shell floor (bash 3.2) pass.
- **Portable carries the kit**: `scripts/cc-door`, `scripts/check-code` and `lib/door/*` ship
  in `portable/`; hook/skill references are rewritten `bin/` → `scripts/` by the pinned
  transforms (lookahead-guarded so the bare wrapper name never eats the `.py` path).
- Tests: `tests/test_doors.sh` RED first (all three doors CRASH 127 at the base floor before
  the wrapper existed), hook-command pins updated to the door-routed form, plus a spawn-seam
  test running the exact SessionStart command under `PATH=/usr/bin:/bin
  DEVELOPER_DIR=/nonexistent` — the old `python3 …` command fails there (xcrun error), the
  door-routed one exits 0 with one reason. Suite 322/322; portable tests 10/10 including the
  extended host→portable file-set pin.
- README gains "Requirements and floor"; README and SKILL.md commands now use the
  `bin/check-code` wrapper.

## [0.8.0] — 2026-12-10 — obs 0225: SKILL-BUDGET re-fires when the word count grows past the last reported count

### Fixed — the once-per-session SKILL-BUDGET flag could not see growth

- obs 0225: the dedupe key now carries the word count (`skillbudget:<path>:<words>`), so an edit that grows a SKILL.md body past the last reported count warns again; an unchanged count stays once-per-session. Before, 1512 → 1677 words shipped with no second signal.
- `tests/test_check_code.py::test_skill_budget_refires_when_word_count_grows` pins all three states (fires, re-fires on growth, silent on unchanged count). Mutation-checked: reverting the key to path-only turns it RED on the assertion.
- Suite: `pytest -n auto` 320/320 (baseline 319 + 1 new); `portable/` regenerated with `scripts/build-portable.py`.

## [0.7.1] — 2026-12-09

### Fixed — the known floor-rule misses (final review of 0.7.0, #12)
- `BASH4-ONLY` now reads EVERY flag group of a declaration (`declare -r -A m` was missed),
  flags `declare -l` / `declare -u` (bash 4.0), and flags case changes on array elements
  (`${arr[0],,}`). The last is the worst kind: bash 3.2 does not reject it, it returns the
  element UNCHANGED with exit 0 — a silent wrong answer, measured and pinned by a test.
- Quotes are read left to right: apostrophes inside double quotes (`"can't" … "won't"`) no
  longer pair up into a fake single-quoted span that hid the code between them.
- `SILENT-STDERR` treats `|| :` inside the substitution like `|| true` (cannot fail).

### Added — door-first header and root-free install routes (dependency floor)
- An internal file reached only through a door may declare `# requires: bash>=4 (door: <path>)`
  (or `python>=3.N`) in its first 5 lines: `BASH4-ONLY` is exempt up to the version named,
  and `python>=3.N` raises the `GATED-IMPORT` floor. New file-level finding
  `REQUIRES-NO-DOOR` when the named door (repo-root relative) does not exist or the header
  does not parse — the exemption is then void, so it cannot outlive its door.
- Install routes beyond brew: ruff and shellcheck gain `uv tool install` (shellcheck via
  `shellcheck-py`) and `pixi global install`; biome, actionlint, gopls and rust-analyzer gain
  `pixi global install`; pyright gains `uv tool install`. brew (pipx for ruff) stays the
  first route wherever it is present, so existing installs behave as before; without it,
  setup and sync take the first root-free route here. With no manager at all, the
  setup/doctor/sync lines name every route. `~/.pixi/bin` joins the extra PATH so a pixi
  install verifies by outcome. rubocop, swiftlint, swiftformat, typescript-lsp and jdtls
  have no root-free route in a registry and stay brew-only.

## [0.7.0] — 2026-12-08

### Added — three built-in floor checks: GATED-IMPORT, SILENT-STDERR, BASH4-ONLY
- `GATED-IMPORT` (python): a module-top import of a stdlib module newer than the repo's
  Python floor (`CHECK_CODE_PYTHON_FLOOR`, else the nearest `pyproject.toml`
  `requires-python`, else 3.9). A module-top import fails the WHOLE module on an older
  interpreter, so import it lazily inside the feature, with a fallback chain (stdlib →
  vendored pinned copy → feature off with a visible reason). Imports inside `try`/`if`
  or functions, and repos whose declared floor already meets the module, stay quiet.
- `SILENT-STDERR` (shell, advisory): `NAME=$(… 2>/dev/null …) || NAME=` throws away the
  command's own failure reason AND falls back to empty, so a failure leaves blank output
  with no reason anywhere. Keep stderr (`2>"$err"`) and show it when the fallback is
  taken. Non-empty fallbacks, `|| true` inside the substitution, and redirects to a file
  stay quiet.
- `BASH4-ONLY` (bash-shebang scripts): a bash-4.x-only construct (`declare -A`,
  `mapfile`, `${x,,}`/`${x^^}`, `|&`, `&>>`, `coproc`, `declare -n`, `${x@Q}`,
  `shopt -s globstar`). `/bin/bash` on macOS is 3.2, so the script breaks for anyone not
  running brew's bash; write a 3.2 form or a zsh/Python script. Each table row is proven
  against the real 3.2 by `test_bash4_real_bash32_agrees`.
- All three are touched-lines-only, never blocking, one message constant per rule, and
  3.9-clean (regex for `requires-python`, never `tomllib`). Full suite 292 passed (with the QC
  and final-review tests); the test file also passes under a real Python 3.9.25 (259 passed).

### Fixed — M3 QC (2026-12-08)
- An invalid `CHECK_CODE_PYTHON_FLOOR` was reported on line 1 under a range-filtered code, so an
  Edit far from line 1 never showed it (and the once-per-session notice was already spent). It is
  now the file-level `GATED-IMPORT-ENV`, shown once per session on the first Python edit
  (every time when the hook gets no session id).
- `check-code.py doctor` names all three floor checks (it listed only GATED-IMPORT).
- Tests: the cost-tracker regression asserts the exact GATED-IMPORT lines (`["9"]`) — the old
  `"L9" in out` was satisfied by ruff's `L9 F401`, and the 10-finding output cap hid a widened
  match; a planted stdlib negative (`json`, `os`, `pathlib`). Mutation `GATED_MODULES += json`
  turns both RED.

### Fixed — final review (2026-12-08)
- README: the SILENT-STDERR and BASH4-ONLY table rows broke on GitHub (GFM splits cells on `|`
  even inside backticks) — the pipes are escaped.
- BASH4-ONLY no longer fires on a trailing comment (`… # bash 3.2: no mapfile`), on `mapfile` as
  a plain word (`"$mapfile"`, `mapfile.json`), or on the safe query `shopt -q globstar`; it still
  fires on `declare -A m  # map` and keeps `${#x}` / `$#`.
- GATED-IMPORT: the highest-version module on a line wins (`import tomllib, annotationlib` at
  floor 3.11 → 3.14); the whole `compression` package is 3.14; `requires-python` is read from
  line start only (a commented-out one no longer sets the floor) and understands `~=3.N` and `>3.N`.
- The invalid-floor notice is shown every time when the hook gets no session id (the shared
  "nosession" once-flag hid it from every id-less session); same for the SKILL-BUDGET env notice.
- The plugin description counts eight built-in checks. Positive tests assert the exact reporting
  lines (a bare "L1" was met by ruff's / shellcheck's own findings) — a line-shift mutation now
  turns them RED.

## [0.6.3] — 2026-12-01

### Internal — test bootstrap is pyright-clean (waypoint `check-code-pyright-advisories`)
- `tests/test_check_code.py`: the `importlib` bootstrap now asserts `spec`/`spec.loader`
  non-None, and the two `Path(cc.__file__)` re-derivations use the existing `SCRIPT`
  constant — Pyright drops from 8 errors to 1 (the remaining one is the unresolved
  `pytest` import, an editor-venv artifact: pytest lives in the pipx venv, and no
  repo-committed config should hardcode a personal path). The unused-parameter hints on
  destructuring lambdas are intentional and stay. No behavior change; 243 tests pass.

## [0.6.2] — 2026-12-01

### Fixed — sync stops re-verifying a functional typescript-lsp at every session start
- A linter with multi-step install steps (`brew` + `npm` extra, i.e. typescript-lsp) whose
  repair steps were never recorded as applied was re-verified at EVERY session start, even
  when the worker's cached probe verdict was fresh and PASSING. On machines where the
  linter was made functional by any route other than sync's own two-step run, the probe
  passes, the worker takes the skip path, `extra_ok` is never written, and SessionStart
  printed "verifying typescript-lsp in the background" on every launch forever (user,
  2026-11-30). The due-now rule now keys on the cached probe verdict: a FAILED probe still
  re-verifies immediately (Review Focus 3 unchanged, test kept); a PASSING probe is
  re-verified only after PROBE_INTERVAL like every other linter.

## [0.6.1] — 2026-11-30

### Added — the hook names the linter that ran, once per session per linter
- The first edit of a session covered by an installed linter now prints one line naming
  `id version (resolved path)` — e.g. `check-code: shellcheck 0.11.0
  (/opt/homebrew/bin/shellcheck) — installed and linting the lines you edit …` — alone on a
  clean edit, appended after the findings when there are any. Nobody has to go looking for
  an installed linter anymore (user, 2026-11-29). The version probe (`<binary> --version`)
  is cached per process and fails soft: a broken probe still shows the path. Still silent:
  file types no linter covers, tier `none`, and every later covered edit of the same session.

### Fixed — the once-per-session state fails quiet and stays session-scoped
- `_note_once` now writes the state file atomically (mkstemp + `os.replace`, so a concurrent
  hook process never reads a torn file) and returns `False` when the write fails: a read-only
  or full tmpdir no longer makes a notice refire on every edit. The linter notice is also
  skipped when the payload carries no session id — the shared `nosession.json` could
  otherwise suppress it across sessions (waypoint `check-code-note-once-once`). Still open
  there, deliberately: the check-then-write race between two concurrent hook processes (worst
  case: one duplicate notice line) and the 2-day `STATE_TTL` purge.

## [0.6.0] — 2026-11-30

### Added — `sync` installs the binaries behind enabled LSP plugins (waypoint `lsp-tooling-auto-install`)

- New `LSP_BINARIES` catalog (jdtls, gopls, rust-analyzer, pyright — brew formulas verified present 2026-11-30). At each session start, `sync` reads the ENABLED plugins' `lspServers` (`~/.claude/plugins/installed_plugins.json` → each plugin manifest, falling back to the marketplace source when the cache copy ships no manifest; plugins disabled in `~/.claude.json` are skipped) and adds every catalog server whose binary is missing from PATH to the single background worker. Probe = binary on PATH (no functional probe — starting a server at session start would be too slow). Results record installed/failed in `sync-state.json` exactly like linters; fail-open; `setup --tier none` still opts out of everything (LSP entries are tier "basic", so basic and polyglot cover them).
- A declared server with NO catalog recipe gets one notice line per state ("no auto-install recipe for LSP server 'X' — install it yourself"), never a guess. clangd is deliberately uncovered: brew's llvm is keg-only, so no recipe can put clangd on PATH.
- `CHECK_CODE_CLAUDE_DIR` env override (documented in `--help`) so tests and the dogfood never read the real `~/.claude`.
- 9 new tests: planted positive (binary absent → worker installs → records `installed`; present → nothing recorded), spawn announcement names the server, disabled plugin triggers nothing, unknown server gets exactly one notice line, tier `none` unchanged, registry discovery (disabled skipped, argv-form command, marketplace fallback), fail-open. Mutation (LSP entries never join the PATH-probe/missing list) turns the spawn test red (live spawn 1, mutant 0).
## [0.5.3] — 2026-11-25

### Fixed — typescript-lsp present-but-broken under TypeScript 7 (fixed for every user)
- TypeScript 7 is native and ships no `lib/tsserver.js`, so a brew/global TS 7 install left
  `typescript-language-server` present-but-broken (every tsserverRequest answered
  `noServer`). The `typescript-lsp` install now runs a second step, `npm install --prefix
  $CHECK_CODE_HOME/tsserver typescript@6`, and `scripts/tslsp-lint.py` prefers that private
  lib (after the `CHECK_CODE_TSSERVER_LIB` env override) and skips TS7-layout dirs. The
  global `typescript` is never touched. With no complete lib the runner exits 2 naming the
  fix, and a failing probe detail now carries the driver's last stderr line.

### Added — `swiftformat` joins the default `polyglot` tier (no Xcode needed)
- New catalog entry: `swiftformat --lint --reporter json --disable trailingCommas`.
  `trailingCommas` is disabled because swiftlint's default `trailing_comma` rule FORBIDS
  trailing commas while swiftformat's default ADDS them (opposite verdicts measured on a
  real file) — swiftlint's rule wins.

### Changed — `swiftlint` installs by default only when the full Xcode app is present
- brew's swiftlint requires `xcode >= 8.0` (the full Xcode.app, not the Command Line
  Tools). Catalog entries may now declare `requires`; an unmet gate means `skipped` in
  `setup` (never installed), a one-time notice per linter at session start (never retried
  daily), and no worker work for it. The notice flag clears automatically once Xcode
  appears. `--help` and `setup --help` name the gate. Xcode users see no change.

## [0.5.2] — 2026-11-25

### Fixed — SessionStart "Hook output looks like a JSON object but is not valid JSON"
- `sync` could print up to THREE `{"systemMessage": …}` lines in one run (a pending
  install report, the no-package-manager notice, and the background-install announcement).
  Each line was valid JSON, but Claude Code parses a hook's whole stdout as ONE document, so
  any two together failed with `JSONDecodeError: Extra data`. Fresh installs hit it on the
  first session (brew present, npm absent), and every user hit it on the session after a
  failed install. The run now collects messages and `_sync_main` prints a single
  `systemMessage`, joined with ` · `, from a `finally`, so early returns still flush.
- Tests: three new cases assert `sync` stdout parses as exactly one JSON document for each
  pair of messages and for all three together. They were red before the fix with `Extra data:
  line 2`.

## [0.5.1] — 2026-11-19

### Fixed — deferred minors from the 0.5.0 pre-ship review
- `scripts/tslsp-lint.py`: `file://` URIs are percent-encoded (`_file_uri`), so a path with a
  space no longer produces a broken URI; the server's Popen streams are bound to non-Optional
  locals so the framing closures type-check (clears the pyright Optional advisories).
- `doctor` reports the truth for probe-carrying linters: a present-but-broken binary shows
  `present but NOT functional (probe failed) — run: <cmd>` and counts as missing, instead of a
  bare path. Tier exclusion still only affects the MISSING branch — an installed out-of-tier
  linter still runs.
- Declined with reasons (ledger in the handoff): the worker's double probe per installed
  linter (cost only on broken linters, 24 h-gated, detached) and the `probe_runner` seam
  (the whole `ready` callable is the worker's injection point).

## [0.5.0] — 2026-11-19

### Added — auto-install: missing tier linters install themselves at session start
- New `sync` subcommand, wired as a `SessionStart` hook (timeout 5 s, fail-open, returns in
  < 1 s): it never installs anything itself. It reports a previous background worker's results
  ONCE (`installed: …` / `could not install <id>: <reason> — run: <cmd>`), then — a fast
  binary check only — spawns ONE detached `sync --worker` when linters of the recorded tier
  (else the `polyglot` default) are missing.
- The worker re-checks the whole tier with readiness (binary AND functional probe), installs
  what is missing through the catalog's package manager, records `installed`/`failed` per id
  into `$CHECK_CODE_HOME/sync-state.json` (a failed install is retried at most once per 24 h),
  and releases the `sync.lock` (O_EXCL, stale after 30 min) so two sessions starting at once
  still produce exactly one installer. No package manager: one line naming the command to run
  yourself, once. Logs: `$CHECK_CODE_HOME/sync.log`.
- Opt out with `setup --tier none` (nothing is ever installed) or `basic`; `setup` remains the
  way to choose a tier up front. The coverage notices (C3/C4) now say installs happen
  automatically at the next session start.
- This closes the 0.4.6 flaw: that update added `typescript-lsp` to the catalog but no update
  path installed it — a user had to proactively know to run `setup` again.

### Fixed — typescript-lsp driver reported JSX as comparison-operator errors; tsconfig invisible
- `languageId` was hardcoded `typescript`, so `.tsx` JSX was parsed as casts (`2365`/`2304` on
  every JSX file, measured 244 false findings). Now derived from the extension
  (`typescriptreact`/`javascriptreact`/…).
- `rootUri` was the file's directory, so tsserver missed the project's tsconfig (`jsx`,
  `jsxFactory`). Now the nearest `tsconfig.json`/`jsconfig.json`/`package.json` ancestor, else
  the git top level. `scripts/probe/bad.ts` fixture: exactly the planted `2322` remains.
- brew's typescript lib (`opt/…/libexec/lib/node_modules/typescript/lib`) added to the
  `_tsserver_lib` candidates.

### Changed — "installed" now means working, and the help text cannot drift from the catalog
- Catalog entries may carry a `probe`: typescript-lsp probes by running the driver on
  `scripts/probe/bad.ts` and requiring the planted `2322` in the output. `linter_ready()` =
  binary resolves AND probe passes; `setup_plan` and the post-install verify use it, so a
  present-but-broken linter (stub typescript lib → `noServer`) is planned as an install, and
  the typescript-lsp install command now pulls `typescript` as well as
  `typescript-language-server`.
- `--help`, `setup --help` and the setup menu are generated from `BUILTIN` (they had drifted:
  typescript-lsp was in none of them). Tier lines use `tier_covers`, so the polyglot line
  lists the basic linters too, as `setup` installs them.

## [0.4.7] — 2026-11-19

### Fixed — LSP linters get their own per-run timeout (LSP_TIMEOUT=60s); typescript-lsp no longer crashes check on a one-line file (TimeoutExpired after 10s, measured). 3 tests pin the split.

## [0.4.6] — 2026-11-19

### Added — `typescript-lsp` built-in linter (polyglot tier)
- New catalog entry driving `typescript-language-server` over stdio via `scripts/tslsp-lint.py`: one `publishDiagnostics` JSON per file, parsed by `_tslsp_parse` (0-based LSP lines → 1-based, ts code as rule name). Covers ts/tsx/js/jsx/mts/cts/mjs/cjs; install hint `brew install typescript-language-server`.
- Measured gotcha baked in: the brew typescript-language-server package ships only `cli.mjs`; its `typescript` dependency can be a stub (lib/ without `typescript.js`), which makes tsserver never start and every `tsserverRequest` answer `{"type":"noServer"}`. The runner therefore (a) locates a COMPLETE typescript lib (env `CHECK_CODE_TSSERVER_LIB`, then intelephense's bundled copy, then global) and sets `tsserver.path`, and (b) uses `semanticDiagnosticsSync` via `workspace/executeCommand` as the reliable path (publishDiagnostics stayed silent in probes). Verified live: a real type error is reported end-to-end (rc 0, code 2322).
- Tests: parser fixture, catalog dispatch (ts/tsx/js/jsx now also match typescript-lsp), tier/install data, end-to-end runner test (skipped when the server is absent). Suite: 137 passed.

## [0.4.5] — 2026-11-14

### Added — Phase 2: committed portable package (COORDINATION C1/C2)

- New `scripts/build-portable.py` generates the committed `portable/` package: same-name
  manifest, the skill, the hook, and the CLI moved `bin/check-code.py` ->
  `scripts/check-code.py` (top-level `bin/` blocks Chat/Cowork installs) with every
  `${CLAUDE_PLUGIN_ROOT}/bin/check-code.py` reference in hooks.json and SKILL.md rewritten
  to `scripts/`. Emits `portable/PORTABLE-BUILD.json` (haiggoh-portable-build/1) and
  `dist/check-code-portable.zip` with the manifest at the zip root.
- `tests/test_portable.py` pins freshness, same-name manifest, no `bin/`, no stale
  references, closure completeness, the C2 schema, and a deterministic side-effect-free zip.
- The strict-YAML glob covers `portable/skills/*/SKILL.md` too.

## [0.4.4] — 2026-11-14

### Fixed (desktop-migration FLEET Phase 1 P0: setup/check argv and result consistency)

- **`check` on a path that does not exist fails cleanly.** It used to die with a raw
  `FileNotFoundError` traceback whose unhandled-exception exit code (1) is indistinguishable
  from "findings found" — a script could not tell a typo from a lint failure. Now: one stderr
  line naming the resolved path, exit 2 (the usage-error code). The hook path was already
  safe by design (`check_edit`'s `is_file()` guard, fail-open); the CLI's explicit ask now
  says so loudly instead of crashing.
- **`check` output is ONE line-sorted report.** Builtin-check findings printed in discovery
  order while linter findings were sorted — and even sorted, the two halves printed in two
  separate loops that never interleaved (a builtin on line 9 always preceded a linter finding
  on line 3). Findings are now collected from builtins and all installed linters into one
  list and printed sorted together; a test drives a builtin at line 9 against a linter
  finding at line 3 and demands 3 first.
- **Error paths name what you typed.** A missing file: `no such file: <path>`, exit 2. An
  existing directory: `not a regular file` (it is not missing). A dangling symlink: the
  error names the symlink as given — the path is validated before `resolve()`, which used
  to map the error to a target the user never typed (review round, Gemini 3.8 Flash:
  blocker = the interleaving claim above was false and the first test mocked the linters
  away, proving only half the contract; minors = the directory/symlink messages and a test
  pinning the hook's silent fail-open on a missing file).
- `check --help` states the CLI side of the hook/CLI split ("a missing file: exit 2, unlike
  the hook"); a new test pins the hook's silent fail-open so the two contracts cannot be
  silently unified.
- Probed and left as designed: the non-TTY `setup` gate (RC 2 + the `--yes is required`
  stderr line — an earlier probe hidden by a pipe had suggested otherwise), and the
  hook/CLI split on missing files (silent for the hook, loud for the explicit CLI ask).

## [0.4.3] — 2026-11-03

### Added — 🩻🔬 branded setup menu (menu-restyle batch, user spec 2026-11-03)

- The interactive setup menu opens with a csl-style header — 🩻🔬 Check Code /
  subtitle / `=` rule — before its caption, matching the csl picker and get-haiggoh-menu.
  Pinned by `tests/test_check_code.py` (exact block + ordering), mutation-checked,
  live-fired through `setup` under a pty.

## [0.4.2] — 2026-11-03

### Fixed — HARDCODED-PATH no longer fires on plan/doc prose

- The portability rule is scoped to code: `.md`/`.txt`/`.rst` files outside `skills/` are
  exempt (plan/docs prose legitimately names this machine's local state — measured
  2026-11-03, the hook flagged a `~/.claude/plans/*.md` line; waypoint
  check-code-hardcoded-path). `skills/*.md` stays checked — it is published content.
  New `_portability_checked()` gate; changelog/fixture exemptions unchanged.
- Tests: plan/doc `.md` in a git repo exempt (non-vacuous: the fixture line carries no
  fixture marker), `skills/*/SKILL.md` still flagged, git-repo scope test moved to a `.py`
  file. Mutation-checked (exemption disabled -> the new test red). Suite: 118 passed.

## [0.4.1] — 2026-10-31

### Changed
- The plugin description (plugin.json, and the marketplace listing it feeds) is rewritten to describe
  the plugin's full current capabilities.

## [0.4.0] - 2026-10-31

- **A setup route, preferred to on-demand nagging**: `check-code.py setup` (the menu on a TTY;
  `--tier basic|polyglot|none [--yes] [--dry-run]` for scripts) installs a coverage tier up front
  and records it in `$CHECK_CODE_HOME/config.json`. **polyglot is the default, opt-out** (owner
  decision 2026-10-29): the menu's Enter and a bare `setup --yes` both choose it, and `basic` /
  `none` are opt-ins for users who know they will not touch those languages — the installs are
  small, and being prepared beats discovering a missing linter mid-edit. The plan is always shown
  before acting — per linter `already installed` / `will install` (the exact command) /
  `cannot install here` (why, plus the command to run yourself) — installs run through the package
  manager the catalog names (`brew`, `pipx`) and never `sudo`, and each install is verified **by
  outcome** (the binary is re-resolved: `installed` / `FAILED`), not by exit code. `--dry-run`
  parses arguments before any side effect and changes nothing; a missing package manager prints
  the command and continues.
- **Four new catalog linters**, each verified against the real tool before entering (real outputs
  committed as fixtures; `docs/plans/2026-10-28-setup-tiers-and-coverage-notice.md` holds the
  verification record): biome (TS/JS, `biome lint --reporter=checkstyle`), swiftlint (Swift,
  default rules), rubocop (Ruby, `--lint`: the Lint department, the pinned conservative set),
  actionlint (`.github/workflows/*.ya?ml`, matched by **path** — extension matching would lint any
  YAML as a broken workflow — with a `-format` template, because the default output interleaves
  code-snippet lines a gcc-style parser would misread). Rust is deliberately absent: clippy lints
  a crate, not a file. Tiers: `basic` = ruff + shellcheck, `polyglot` = basic + these four.
- **The quiet coverage notice** replaces the per-linter "not installed (install cmd)" line.
  Rules, first match wins: uncovered file types and languages outside the recorded tier are always
  silent; with no setup ever recorded, ONE line per session **in total** points at `setup` (or
  `--tier none` to silence); a linter the tier includes that went missing gets one line per session
  per linter, pointing at `setup` and never at a per-tool install command. A clean, covered edit
  prints nothing; tier `none` stops external linters running at all (built-in checks stay on).
- **doctor** shows the recorded tier (or "setup never run") and marks a missing out-of-tier linter
  `not in your tier` instead of `MISSING` — a basic-tier user no longer reads four false problems.
- `check-code.py --help` lists the catalog with install commands and the `setup` route; `setup
  --help` documents tiers, flags and `CHECK_CODE_HOME`.

## [0.3.3] - 2026-10-30

- NO-HELP no longer fires on files nobody runs by hand: pytest-collected tests (a `test_*.py` /
  `*_test.py` name, or any file under a `tests/` directory) and sourced libraries (a header in the
  first 15 lines saying "sourced by" / "not executable on its own"). The sourced-library claim is
  read from the header only, so a runnable script that mentions it deep in the body is still flagged.

## [0.3.2] - 2026-10-29 — 🩻 review follow-up: exact pin + scoped skill line

- Tightened from the independent final review (DeepSeek V4.1 Flash dispatch): the findings
  header now has an exact-string pin on the formatter seam — mutation-checked, the reworded
  body fails it while the earlier prefix assertion let a rewording through — and the SKILL.md
  branding line is scoped to turns where the findings report actually fired, not every reply
  under the skill (no mark on an all-clear turn).

## [0.3.1] - 2026-10-28

- Branding: the findings report now leads with the 🩻 check-code identity mark — its credit
  moment, the instant it just caught something for you. Static surfaces carry the About-section
  pair 🩻🔬 (plugin.json description, README, skill attribution); the marketplace catalog sync
  rides the get-haiggoh batch ship (plan Task 22). Emit format otherwise unchanged; the
  missing-linter notice and clean-edit silence stay unbranded, per the credit-moments rule.

## [0.3.0] - 2026-10-26

- Three new built-in checks (touched lines only, never blocking, no linter needed):
  - `HARDCODED-PATH`: a touched line in a file inside a git repo carrying a literal
    `/Users/<name>/` home path, a `ClaudeWorkspace/<name>` checkout path, or a pinned
    plugin-cache VERSION path (`plugins/cache/<owner>/<name>/1.2.3`) — the machine-specific
    shapes the portable-repos rule bans from committed content. `/Users/Shared/` is fine;
    `$TMP`/`tmp_path`-built test-fixture lines and CHANGELOG files are exempt.
  - `SKILL-BUDGET`: a Write/Edit of a `SKILL.md` whose body after frontmatter exceeds 1500
    words (`CHECK_CODE_SKILL_BUDGET_WORDS` overrides; an override that is set but invalid is
    reported, never silently ignored). Fires once per file per session, and file-level: the
    touched-lines filter does not silence it.
  - `MENU-NAV`: a touched menu row that gives NAVIGATION a number (`echo "5) Exit"`) — house
    menu grammar is numbers = actions, letters = navigation (`q` Quit, `b` Back).
- Scope decided by replay over 217 real Edit/Write events (4,270 added lines) from the ten
  most recent transcripts: hits on /tmp scripts and ~/.claude notes (no repo, no reader to
  be wrong for) motivated the git-repo guard; hits in the check's own test fixtures are
  intentional literals; the remaining catches included real expanded-home and
  checkout-coupled paths in committed docs from concurrent sessions.

## 0.2.0 — 2026-10-25

- Two built-in checks that need no external linter, following the same touched-lines and
  never-blocks contracts:
- `STDERR-PIPE` flags a Python `Popen`/`call`/`check_call` on a touched line with
  `stderr=PIPE` that nothing in the file drains — an unread pipe deadlocks the child once
  ~64KB of output fills the OS buffer, and pacing/retry do not help (`subprocess.run` and
  `check_output` drain internally and are never flagged).
- `NO-HELP` flags a `Write` of a new script file with no visible argument parsing; its
  message says to verify by RUNNING `<script> --help`, because a source grep is wrong in
  both directions: argparse supplies `-h/--help` with the string nowhere in the source,
  while a script that ignores `--help` runs its real work on the probe. Fires once per
  file per session; a plain `.py` module (no shebang, no `__main__`) is not a script and
  stays quiet.
- Built-ins also run when no external linter matches the file, so a new zsh script gets the
  `NO-HELP` check even though shellcheck does not support zsh. `doctor` lists the built-ins.

## 0.1.2 — 2026-10-16

- Skill: a "During a bulk fix-sweep" section. Keep check-code on for the whole sweep, and read a
  new file's findings before moving on: the error class being removed is the one most likely to
  be written again (observed: a sweep fixing a too-shallow import wrote the same path into a new
  file; check-code caught it the same turn).

## 0.1.1 — 2026-10-14

- Findings are labeled "as of THIS edit — a sibling edit in the same batch may already fix
  them": per-edit findings on multi-edit batches stop reading as settled defects (observed:
  F821 "undefined name" bursts fired while the import Edit was a later call in the same batch).

## 0.1.0 — 2026-09-26

- First release. A PostToolUse hook on Edit/Write/MultiEdit lints the edited file and reports
  findings on the touched lines only (the whole file for Write), capped at 10.
- Built-in linters: ruff (Python) and shellcheck (sh/bash/ksh, found by extension or shebang).
  The repo's config wins. Without one, a pinned conservative rule set applies.
- Missing-linter notice once per session; fails open; `CHECK_CODE_OFF` switch.
- User linters via `~/.claude/check-code/linters.local.json` (gcc-style output).
- CLI: `hook`, `check FILE`, `doctor`, with `--help`.
