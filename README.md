# 🩻🔬 check-code

**Lint the lines Claude just edited, and hand the findings straight back.**

Linters catch real bugs, such as unquoted shell variables, swallowed exit codes and mutable default
arguments, but only if something runs them. In an agent loop nothing does: Claude edits, moves
on, and the mistake surfaces later. check-code is a `PostToolUse` hook that lints each edited
file right away and gives the results to Claude while the change is still in view:

```
check-code: 1 issue(s) in the lines you just edited in deploy.sh -- fix them now, or say why a finding is intentional:
  L14 SC2086 Double quote to prevent globbing and word splitting.
```

## Working principles

- **Only the lines you touched.** An edit is judged on what it changed, not on the file's history.
  Old debt elsewhere stays quiet, so the feedback is always actionable. A `Write` (a new or
  replaced file) is judged whole. If the edited text can't be found again, the whole file is judged.
- **The repo's config wins.** If the project has `ruff.toml`, `[tool.ruff]` in `pyproject.toml`, or
  `.shellcheckrc`, those rules apply unchanged. Without one, a pinned, conservative rule set is used.
  It is pinned because a linter's own default set can change between versions and suddenly flood you.
- **Get the linters up front.** An update that adds a linter to the catalog installs it
  automatically at the next session start (see Auto-install below), so a missing dependency is
  discovered on purpose, never mid-edit. `check-code.py setup` remains the way to choose a
  coverage tier and install it on the spot. Until setup has run (or when a linter recorded for
  coverage goes missing), check-code prints at most one quiet line per session pointing at the
  automatic install — never an install command, never a repeat.
- **Never block, never cost.** Findings are context for Claude, not a gate. A clean edit produces
  no findings; the first covered edit of a session prints one line naming the linter that ran
  (id, version, resolved path), and later covered edits of the session are silent again. Any
  error (timeout, crash, bad input) means no output and exit 0.

## Linters

Tier `basic` (installed by default by `setup`):

| Language | Linter | Picked by | Default rules (no repo config) |
|---|---|---|---|
| Python | `ruff check` | `.py`, `.pyi`, python shebang | `E4,E7,E9,F,B,E722`: errors, pyflakes, bugbear, bare except |
| Shell | `shellcheck` | `.sh`, `.bash`, `.ksh`, sh/bash shebang | all except `SC1091,SC2016,SC2034` |

Tier `polyglot` (add these; each verified single-file, zero-config, machine-parseable):

| Language | Linter | Picked by | Default rules (no repo config) |
|---|---|---|---|
| TS/JS | `biome lint` | `.ts`, `.tsx`, `.js`, `.jsx` | biome's recommended set (a repo `biome.json` still wins) |
| TS/JS | `typescript-lsp` | `.ts`, `.tsx`, `.js`, `.jsx`, `.mts`, `.cts`, `.mjs`, `.cjs` | tsserver's semantic diagnostics; a repo `tsconfig.json` is respected (JSX included). Uses a **private `typescript@6` lib** under `$CHECK_CODE_HOME/tsserver` (TypeScript 7 ships no `tsserver.js`); your global `typescript` is never touched |
| Swift | `swiftlint lint` | `.swift` | swiftlint's default rules (a repo `.swiftlint.yml` still wins). Needs the **full Xcode app** — without it check-code skips swiftlint with a one-time notice (never retried) and installs it automatically once Xcode appears |
| Swift | `swiftformat --lint` | `.swift` | swiftformat's default rules minus `trailingCommas` (swiftlint's `trailing_comma` forbids trailing commas, so the two never contradict). Needs no Xcode |
| Ruby | `rubocop --lint` | `.rb` | the Lint department only: error-class cops, as ruff's set is pinned |
| Actions | `actionlint` | `.github/workflows/*.ya?ml` | every check (schema, expressions, shell names, …) |

| Language | Linter | Picked by | Default rules |
|---|---|---|---|
| anything | yours | `linters.local.json` | whatever the command does |

zsh isn't checked, because shellcheck doesn't support it. **Rust isn't checked either**: clippy
lints a crate, not a file, so it can't honour "only the lines you touched" — and a fake per-file
Rust check is worse than none.

## Setup: choose the linters up front

```
sh "${CLAUDE_PLUGIN_ROOT}/bin/check-code" setup                  # interactive menu
sh "${CLAUDE_PLUGIN_ROOT}/bin/check-code" setup --yes            # scripted: polyglot
```

| Tier | Installs | Covers |
|---|---|---|
| `polyglot` — the default, recommended | ruff, shellcheck, biome, typescript-lsp, swiftlint, swiftformat, rubocop, actionlint | Python, shell, TS/JS (style + types), Swift, Ruby, GitHub Actions workflows |
| `basic` — opt in | ruff, shellcheck | Python and shell |
| `none` — opt in | nothing | built-in checks only; auto-install and coverage notices stay silent |

**polyglot is the default and opting out is yours.** The installs are small and being prepared
beats discovering a missing linter mid-edit; choose `basic` or `none` only if you know you will
not touch those languages. When stdin is a TTY the menu asks first (numbers = choices,
`Enter` = the shown default `polyglot`, `q` = quit), then shows the **plan** before touching
anything: per linter, `already installed` / `will install` (the exact command) /
`cannot install here` (why, plus the command to run yourself). Installs run only after
confirmation — `--yes` for scripts (with no `--tier`, that means the polyglot default),
`--dry-run` to look without changing anything — through the package manager the catalog names
(`brew`, `pipx`); never `sudo`, never a system-package override. A missing package manager prints
the command and continues. Each install is then verified **by outcome**: the binary is
re-resolved, so the report says `installed` / `FAILED`, not whatever the installer's exit code
claimed. The chosen tier is recorded in `$CHECK_CODE_HOME/config.json`; re-running `setup` is
idempotent and may change it — `doctor` shows the current one.

## Auto-install: missing linters install themselves at session start

A `SessionStart` hook runs `sync` through the `cc-door` door wrapper (5 s timeout, fail-open,
returns in under a second — it never installs anything itself). If linters of the recorded tier (or the `polyglot`
default when `setup` never ran) are **missing**, it spawns one detached worker
(`sync --worker`) and prints a single line — `🩻 check-code: installing <ids> for your
<polyglot> tier in the background`. The worker installs what is missing through the package
manager the catalog names (never `sudo`), re-checks each one **by outcome** (a typescript-lsp
probe runs the server on a fixture with one planted error, so a present-but-broken install
counts as failed), records the per-id result, and the next session's `sync` reports it once:
`installed: …` or `could not install <id>: <reason> — run: <cmd>`.

- One installer ever: `sync.lock` (stale after 30 min), so two sessions starting at once do
  not double-install.
- A failed install is retried at most once per 24 h — a broken package cannot loop.
- No `brew`/`pipx` on the machine: one line naming the command to run yourself, shown once.
- Opt out: `setup --tier none` (nothing is ever installed or announced) or `basic`.
- State lives in `$CHECK_CODE_HOME` (`sync-state.json`, the `sync.lock`, `sync.log`); delete
  them to force a fresh pass.

## Built-in checks

Nine checks ship inside the hook itself — no linter needed, nothing to install:

| Code | Fires on | What it tells you |
|---|---|---|
| `STDERR-PIPE` | a Python `Popen`/`call`/`check_call` on a touched line with `stderr=PIPE` that nothing in the file drains | an unread stderr pipe deadlocks the child once ~64KB of output accumulates: read it (`communicate()`, a stderr reader) or sink it (`DEVNULL`, a log file) |
| `GATED-IMPORT` | a module-top `import`/`from` of a stdlib module newer than the repo's Python floor (`CHECK_CODE_PYTHON_FLOOR`, else the nearest `pyproject.toml` `requires-python`, else 3.9) | a module-top import fails the WHOLE module on an older interpreter: import it lazily inside the feature, with a fallback chain (stdlib → vendored pinned copy → feature off with a visible reason) |
| `SILENT-STDERR` | a shell `NAME=$(… 2>/dev/null …) \|\| NAME=` with an empty fallback on a touched line (advisory) | the substitution throws away the command's failure reason AND falls back to empty, so a failure leaves blank output with no reason anywhere: keep stderr (`2>"$err"`) and show it when the fallback is taken |
| `BASH4-ONLY` | a bash-4.x construct in a file whose shebang names `bash` (`declare -A`, `declare -l`/`-u`, `mapfile`, `${x,,}` and `${arr[i],,}`, `\|&`, `&>>`, `coproc`, `declare -n`, `${x@Q}`, `shopt -s globstar`) | `/bin/bash` on macOS is 3.2, so the script breaks for anyone not running brew's bash — `${arr[i],,}` even returns the element UNCHANGED with exit 0: write a 3.2 form (parallel indexed arrays, `tr`) or use zsh/Python. An internal file reached only through a door may declare `# requires: bash>=4 (door: <path>)` (or `python>=3.N`, which raises the `GATED-IMPORT` floor) in its first 5 lines; the grant is bounded by the version named |
| `REQUIRES-NO-DOOR` | a `# requires:` header whose door path (relative to the repo root) does not exist, or that does not parse | the exemption is void and the floor checks apply as usual — name the door that bootstraps or explains the dependency, so a header cannot outlive its door. Shown on every edit of the file |
| `NO-HELP` | a `Write` of a new script file (a shebang, or `.py` with a `__main__` guard) that shows no argument-parsing signal | if it takes arguments, parse them, support `--help`, and verify by *running* `<script> --help` — a source grep proves nothing in either direction |
| `HARDCODED-PATH` | a touched line in a file inside a git repo carrying a literal `/Users/<name>/` home path, a `ClaudeWorkspace/<name>` checkout path, or a pinned plugin-cache VERSION path | machine-specific paths in committed content are wrong for every other reader: use `~/…`/`$HOME/…`, an env override, or a self-discovery helper. `$TMP`-built fixture lines and CHANGELOGs are exempt |
| `SKILL-BUDGET` | a `SKILL.md` whose body after frontmatter exceeds 1500 words (`CHECK_CODE_SKILL_BUDGET_WORDS` overrides) | skills stay lean: imperative rules and steps in the body; incidents, rationale and worked examples move to `references/` or `docs/`. Once per file per session |
| `MENU-NAV` | a touched menu row giving NAVIGATION a number (`echo "5) Exit"`) | house menu grammar: numbers = actions, letters = navigation (`q` Quit, `b` Back), Enter = the shown default |

They follow the same rules as the linters: touched lines only, never blocking, and a clean
file costs one quick scan. `NO-HELP` fires once per file per session. Built-ins also run when
no external linter matches the file, so a new zsh script still gets the `NO-HELP` check.

### Adding a linter

`~/.claude/check-code/linters.local.json`:

```json
{"linters": [{"id": "eslint", "language": "TypeScript", "ext": ["ts", "tsx", "js"],
              "command": ["eslint", "--format", "unix", "{file}"],
              "install": "npm install -g eslint"}],
 "disabled": []}
```

The command must print `file:line[:col]: message [(rule)]` lines. Most linters offer a
`unix`, `gcc` or `compact` format. Use `disabled` to turn off a built-in by id.

## CLI

```
sh "${CLAUDE_PLUGIN_ROOT}/bin/check-code" --help
  hook          PostToolUse entry point (hook JSON on stdin)
  check FILE    lint a whole file the way the hook would
  doctor        which linters are installed, and the recorded coverage tier
  setup         choose a coverage tier and install its linters (--tier/--yes/--dry-run)
  sync          SessionStart entry: install missing tier linters in the background
```

| Env var | Effect |
|---|---|
| `CHECK_CODE_OFF=1` | disable the hook |
| `CHECK_CODE_MAX` | max findings per edit (default 10) |
| `CHECK_CODE_HOME` | config dir (default `~/.claude/check-code`) |
| `CHECK_CODE_DEBUG=1` | log hook exceptions to `$CHECK_CODE_HOME/debug.log` |
| `CHECK_CODE_SKILL_BUDGET_WORDS` | SKILL.md body word budget for `SKILL-BUDGET` (default 1500) |

## Install

Through the haiggoh marketplace (get-haiggoh), or:

```
/plugin marketplace add haiggoh/get-haiggoh
/plugin install check-code@haiggoh
```

## Requirements and floor

Base floor = an untouched Mac: `/bin/sh`, `/bin/bash` 3.2, **no** Command Line Tools
(`/usr/bin/python3` is then only Apple's installer shim, which is never executed), no Homebrew.
Every entry point is a *door* routed through `bin/cc-door` (vendored `lib/door/`, drift-gated by
`door-kit check`):

| door | base-floor verdict | root-free route |
|---|---|---|
| `check-code` CLI (`bin/check-code` sh wrapper → `cc-door` → `bin/check-code.py`) | REASON | CLT (`xcode-select --install`), or on a TTY one confirmed private uv-fetched Python (~20 MB) |
| PostToolUse hook (`hook` via `cc-door --hook`) | WORKS (one reason on stdout, exit 0) | same |
| SessionStart hook (`sync` via `cc-door --hook`) | WORKS (one reason on stdout, exit 0) | same |

Full compatibility at the floor: **partial** — every door works or prints one reason naming the
root-free route; a non-interactive door (a hook) never downloads anything.
`tests/test_doors.sh` asserts WORKS/REASON for every door at the base floor
(`floor-sandbox.sh macos --probe`). Floors declared in `rtc-ship.json`: `python_floor` 3.9,
`shell_floor` 3.2 (door tests as the floor test command).

Requires a `python3` 3.9+. Then pick your coverage — one run, not per-package installs:

```
sh "${CLAUDE_PLUGIN_ROOT}/bin/check-code" setup --yes   # polyglot: the default
```

`polyglot` (ruff + shellcheck + biome + typescript-lsp, swiftlint, rubocop, actionlint) is the
recommended default — Python, shell, TS/JS, Swift, Ruby and GitHub Actions covered, installs
kept small on purpose. `basic` (ruff + shellcheck) is the opt-in if you know you will not touch
the other languages, and `none` deliberately runs no external linter. The hook works before
this too: even without `setup`, missing tier linters install automatically at the next session
start (see Auto-install), and `doctor` shows what is there — see Setup for what each tier covers.

## How it relates to other review tools

check-code is the cheap, instant, deterministic layer. It runs on every edit, finds pattern-level
mistakes, makes no model calls, and so costs nothing. It doesn't replace an LLM security review, a
PR review, or a human review. Those look at the whole change and its intent, run less often, and
cost tokens.

## Tests

```
pytest tests
```

Uses the real `ruff`/`shellcheck` when they're installed and skips those cases when they aren't.

Sibling plugins: summon-skills (use the skills you have; also flags plugins whose dependencies are
missing), measure-twice, brief-agents, audit-loose-ends.
