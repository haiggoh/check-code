---
name: check-code
description: "Use when a check-code line appears after an edit (\"check-code: N issue(s) in the lines you just edited ...\"), when the user asks why lint feedback appears, wants to add a linter for another language, silence a rule, or check which linters are installed."
---

# check-code

After every Edit, Write or MultiEdit, check-code lints the file with the linters already
installed and reports findings **on the lines the edit touched** (the whole file for a Write).

## Acting on a finding

- **Fix it in the same turn** before moving on. That is the point: the mistake is cheapest to
  fix while the change is still in view.
- **If it's intentional**, say so in one clause and move on. Only change the linter config to
  silence it (a `# noqa: CODE`, a `# shellcheck disable=SCxxxx`, or the repo's config) when the
  user agrees the rule doesn't fit.
- Never rewrite unrelated lines to satisfy the linter. Old debt elsewhere in the file is out of
  scope unless the user asks.
- `check-code: .ts edits are not linted — missing linters install automatically at the next
  session start …` means no installed linter covers the file's language. The install happens on
  its own at the next session start; `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-code.py setup
  --tier polyglot` (menu on a terminal) does it right now, and `setup --tier none` silences the
  notice instead.
- `check-code: <linter> is missing but your "<tier>" tier includes it — it installs automatically
  at the next session start` means a linter the recorded tier wanted went away; it repairs
  itself, or re-run `setup` to do it immediately.
- `check-code: shellcheck 0.11.0 (/opt/homebrew/bin/shellcheck) — installed and linting the lines
  you edit …` (once per session per linter) names the linter that just ran, its version and its
  install path — no hunting for an installed linter; `doctor` lists all of them.

## The built-in codes

- `STDERR-PIPE` — the edited Python line spawns a subprocess with `stderr=subprocess.PIPE`
  and nothing in the file reads that pipe. The child deadlocks once ~64KB of stderr fills
  the OS pipe buffer; pacing and retry do not help, it is output volume. Fix in the same
  turn: `proc.communicate()`, a stderr reader, or sink it (`stderr=subprocess.DEVNULL`, a
  log file). `subprocess.run` is safe — it drains internally.
- `GATED-IMPORT` — a module-top `import` line whose module needs a newer Python than the
  repo's floor (`CHECK_CODE_PYTHON_FLOOR`, else the nearest `pyproject.toml`
  `requires-python`, else 3.9). A module-top import fails the WHOLE module on an older
  interpreter: import it lazily inside that feature, with a fallback chain (stdlib →
  vendored pinned copy → feature off with a visible reason). Imports inside `try`/`if`
  or functions stay quiet.
- `SILENT-STDERR` — advisory: `NAME=$(… 2>/dev/null …) || NAME=` throws away the command's
  own failure reason AND falls back to empty, so a failure leaves blank output with no
  reason anywhere. Keep stderr (`2>"$err"`) and show the reason when the fallback is
  taken. Non-empty fallbacks, `|| true` / `|| :` inside the substitution, and `2>"$file"`
  stay quiet.
- `BASH4-ONLY` — a bash-4.x-only construct (`declare -A`, `declare -l`/`-u`, `mapfile`,
  `${x,,}` and `${arr[i],,}`, `|&`, `&>>`, `coproc`, `declare -n`, `${x@Q}`,
  `shopt -s globstar`) in a file whose shebang names `bash`. `/bin/bash` on macOS is 3.2, so the script breaks for anyone not running
  brew's bash: write a 3.2 form (parallel indexed arrays or a case statement instead of
  `declare -A`; `tr` instead of `${x,,}`), or write the script in zsh or Python. zsh/sh
  shebangs and shebangless files stay quiet. An INTERNAL file reached only through a door
  that bootstraps or explains may instead carry `# requires: bash>=4 (door: <path>)` (or
  `python>=3.N`) in its first 5 lines — exempt up to that version.
- `REQUIRES-NO-DOOR` — that header's door (repo-root relative) does not exist, or the
  header does not parse: the exemption is void. Fix the path, or fix the file.
- `NO-HELP` — the Write created a script file with no visible argument parsing. If it takes
  arguments, parse them before any work, exit non-zero on an unknown flag, and support
  `--help`. Then verify by **running** `<script> --help`: a source grep proves nothing in
  either direction (argparse supplies `-h/--help` with the string nowhere in the source;
  a script that ignores `--help` runs its real work on the probe). If the script
  deliberately takes no arguments, say so in one clause and move on.
- `HARDCODED-PATH` — a touched line inside a git repo pins a machine-specific path (a literal
  `/Users/<name>/` home, a `ClaudeWorkspace/<name>` checkout, or a plugin-cache VERSION
  path). Fix by writing `~/…`/`$HOME/…`, taking the location from an env override or a
  discovery helper, and never pinning a cache version. `$TMP`-built fixture lines and
  CHANGELOGs are exempt.
- `SKILL-BUDGET` — a SKILL.md's body exceeds the word budget (default 1500). Keep the body
  lean: imperative rules and steps; move incidents, rationale and worked examples to
  `references/` or `docs/`. Fires once per file per session.
- `MENU-NAV` — a menu row gives NAVIGATION a number (`5) Exit`). House grammar: numbers are
  actions, letters are navigation (`q` Quit, `b` Back); Enter is the shown default.

## During a bulk fix-sweep

When you are fixing one error class across many files, the class you are removing is the one you
are most likely to write again — in a new file especially, which gets less scrutiny than the
broken files around it. (Observed: a sweep fixing a too-shallow import path wrote that same path
into a newly created file; check-code caught it the same turn.)

- **Keep check-code on for the whole sweep.** Don't set `CHECK_CODE_OFF`, batch the findings for
  later, or skim past them to go faster. During a sweep it also catches your own new instances.
- **After writing a new file, read its findings before moving to the next file.** A Write is
  checked in full, so a new file is where a repeat of the class shows up.

## Configuration

The repo's own config always wins (`ruff.toml`, `pyproject.toml [tool.ruff]`, `.shellcheckrc`).
Without one, check-code uses a pinned conservative set: for ruff, errors, pyflakes, bugbear and bare
except; for shellcheck, everything except SC1091, SC2016 and SC2034.

Extra linters go in `~/.claude/check-code/linters.local.json`:

```json
{"linters": [{"id": "eslint", "language": "TypeScript", "ext": ["ts", "tsx", "js"],
              "command": ["eslint", "--format", "unix", "{file}"],
              "install": "npm install -g eslint"}],
 "disabled": []}
```

The command must print `file:line[:col]: message [(rule)]` lines (most linters have a
`unix`/`gcc`/`compact` format). Check the setup with
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check-code.py" doctor`, and try a file with `check <file>`.

## Branding (🩻🔬)

The findings report leads with the 🩻 check-code mark — its credit moment, the instant it just
caught something. When the report fired and you continue under this skill, lead your first
substantive reply with 🩻 check-code: too; on turns with nothing flagged, no mark.
