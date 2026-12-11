"""Tests for check-code. Real ruff/shellcheck are used when installed; stubs otherwise."""
import argparse
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "bin" / "check-code.py"
spec = importlib.util.spec_from_file_location("check_code", SCRIPT)
assert spec is not None and spec.loader is not None   # spec_from_file_location only fails on a bad name
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

needs_ruff = pytest.mark.skipif(not shutil.which("ruff"), reason="ruff not installed")
needs_sc = pytest.mark.skipif(not shutil.which("shellcheck"), reason="shellcheck not installed")


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_CODE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cc.tempfile, "tempdir", str(tmp_path / "tmp"))
    cc._VERSION_CACHE.clear()
    monkeypatch.delenv("CHECK_CODE_OFF", raising=False)
    monkeypatch.delenv("CHECK_CODE_MAX", raising=False)
    # the HARDCODED-PATH check only speaks inside a git repo: give every test one
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)


def edit_payload(path, new, tool="Edit", session="s", **extra):
    tool_input = {"file_path": str(path), "old_string": "x", "new_string": new}
    tool_input.update(extra)
    return {"session_id": session, "tool_name": tool, "tool_input": tool_input}


def hook(payload):
    out, old = io.StringIO(), sys.stdout
    sys.stdout = out
    try:
        code = cc.run_hook(io.StringIO(json.dumps(payload)))
    finally:
        sys.stdout = old
    text = out.getvalue()
    return code, (json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else "")


# ---------------------------------------------------------------- touched ranges

def test_ranges_edit_multiedit_write_and_replace_all():
    content = "a\nb\nNEW1\nNEW2\nc\nNEW1\nNEW2\n"
    assert cc.touched_ranges("Edit", {"new_string": "NEW1\nNEW2"}, content) == [(3, 4)]
    assert cc.touched_ranges("Edit", {"new_string": "NEW1\nNEW2", "replace_all": True},
                             content) == [(3, 4), (6, 7)]
    assert cc.touched_ranges("MultiEdit", {"edits": [{"new_string": "b"}, {"new_string": "c"}]},
                             content) == [(2, 2), (5, 5)]
    assert cc.touched_ranges("Write", {}, content) is None
    assert cc.touched_ranges("Edit", {"new_string": "moved away"}, content) is None
    assert cc.touched_ranges("Edit", {"new_string": ""}, content) == []


def test_in_ranges_margin():
    assert cc.in_ranges(12, [(10, 10)]) and not cc.in_ranges(13, [(10, 10)])
    assert cc.in_ranges(999, None)


# ---------------------------------------------------------------- dispatch

def test_linters_for_extension_and_shebang(tmp_path):
    linters = cc.load_linters()
    script = tmp_path / "deploy"
    script.write_text("#!/usr/bin/env bash\necho hi\n")
    zsh = tmp_path / "prompt"
    zsh.write_text("#!/bin/zsh\necho hi\n")
    py = tmp_path / "tool"
    py.write_text("#!/usr/bin/env python3\nprint(1)\n")
    ids = lambda p: [lin["id"] for lin in cc.linters_for(p, linters)]  # noqa: E731
    assert ids(tmp_path / "a.py") == ["ruff"]
    assert ids(tmp_path / "a.sh") == ["shellcheck"]
    assert ids(script) == ["shellcheck"]
    assert ids(zsh) == []            # shellcheck does not support zsh
    assert ids(py) == ["ruff"]
    assert ids(tmp_path / "a.md") == []


# ---------------------------------------------------------------- real linters

@needs_ruff
def test_ruff_reports_only_touched_lines(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("import os\n\n\n\n\n\n\ndef f(x=[]):\n    return x\n")  # F401 on 1, B006 on 8
    _, out = hook(edit_payload(f, "def f(x=[]):\n    return x"))
    assert "B006" in out and "F401" not in out and "L8" in out


@needs_ruff
def test_ruff_write_reports_whole_file(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("import os\n\n\n\n\n\n\ndef f(x=[]):\n    return x\n")
    _, out = hook({"session_id": "w", "tool_name": "Write", "tool_input": {"file_path": str(f)}})
    assert "F401" in out and "B006" in out and "file you just wrote" in out


@needs_ruff
def test_repo_ruff_config_wins(tmp_path):
    (tmp_path / "ruff.toml").write_text('[lint]\nselect = ["F"]\n')
    f = tmp_path / "m.py"
    f.write_text("def f(x=[]):\n    return x\n")
    first = hook(edit_payload(f, "def f(x=[]):\n    return x"))[1]
    assert "B006" not in first  # B006 not selected (first call may carry the linter notice)
    assert hook(edit_payload(f, "def f(x=[]):\n    return x"))[1] == ""  # notice is once per session


@needs_ruff
def test_clean_edit_prints_linter_notice_once_then_silent(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text("def f(x):\n    return x\n")
    first = hook(edit_payload(f, "def f(x):\n    return x"))[1]
    assert "ruff" in first and "issue(s)" not in first  # the once-per-session linter notice
    assert hook(edit_payload(f, "def f(x):\n    return x")) == (0, "")


@needs_sc
def test_shellcheck_catches_unquoted_var_and_skips_noisy_defaults(tmp_path):
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\nunused=1\necho '$HOME'\nrm $1\n")
    _, out = hook(edit_payload(f, "unused=1\necho '$HOME'\nrm $1"))
    assert "SC2086" in out
    assert "SC2034" not in out and "SC2016" not in out


@needs_sc
def test_shellcheckrc_wins(tmp_path):
    (tmp_path / ".shellcheckrc").write_text("disable=SC2086\n")
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\nunused=1\nrm $1\n")
    _, out = hook(edit_payload(f, "unused=1\nrm $1"))
    assert "SC2034" in out and "SC2086" not in out


def test_cap_and_more_line(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_CODE_MAX", "2")
    f = tmp_path / "a.py"
    f.write_text("x\n")
    monkeypatch.setattr(cc, "find_binary", lambda name: "/bin/" + name)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [(1, "X%d" % i, "m") for i in range(5)])
    out = hook({"tool_name": "Write", "tool_input": {"file_path": str(f)}})[1]
    assert out.count("\n  L1") == 2 and "+3 more" in out


# ---------------------------------------------------------------- missing linter / fail-open

def test_missing_linter_is_one_quiet_notice_per_session_total(tmp_path, monkeypatch):
    # the per-linter "not installed (install cmd)" line is REPLACED by the coverage notice
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    first = hook(edit_payload(f, "x = 1", session="m"))[1]
    # 0.5.0: the notice now says the auto-install happens at the next session start
    assert "not linted" in first and "next session start" in first
    assert '"setup"' in first and '"setup --tier none"' in first
    assert "pipx install ruff" not in first and "not installed" not in first
    assert hook(edit_payload(f, "x = 1", session="m"))[1] == ""
    assert "not linted" in hook(edit_payload(f, "x = 1", session="other"))[1]


# ---------------------------------------------------------------- linter visibility (0.5.4)

def _fake_shellcheck_bin(tmp_path, version=True):
    fake = tmp_path / "bin" / "shellcheck"
    fake.parent.mkdir(exist_ok=True)
    if version:
        fake.write_text("#!/bin/sh\nif [ \"$1\" = \"--version\" ]; "
                        "then echo 'ShellCheck - version: 9.9.9'; else echo '[]'; fi\n")
    else:
        fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    return fake


def _patch_fake_shellcheck(monkeypatch, fake):
    monkeypatch.setattr(cc, "find_binary", lambda name: str(fake) if name == "shellcheck" else None)


def test_linter_notice_names_version_and_path_once_per_session(tmp_path, monkeypatch):
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    first = hook(edit_payload(f, "echo ok", session="vis"))[1]
    assert "shellcheck" in first and "9.9.9" in first and str(fake) in first
    assert hook(edit_payload(f, "echo ok", session="vis"))[1] == ""
    again = hook(edit_payload(f, "echo ok", session="other-session"))[1]
    assert "shellcheck" in again and str(fake) in again


def test_findings_still_name_the_linter_once_per_session(tmp_path, monkeypatch):
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [(2, "SC2086", "Double quote")])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\nrm $1\n")
    first = hook(edit_payload(f, "rm $1", session="f"))[1]
    assert "SC2086" in first and str(fake) in first
    second = hook(edit_payload(f, "rm $1", session="f"))[1]
    assert "SC2086" in second and str(fake) not in second


def test_linter_notice_survives_a_failing_version_probe(tmp_path, monkeypatch):
    fake = _fake_shellcheck_bin(tmp_path, version=False)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    first = hook(edit_payload(f, "echo ok", session="nv"))[1]
    assert "shellcheck" in first and str(fake) in first


def test_linter_notice_survives_undecodable_version_output(tmp_path, monkeypatch):
    fake = tmp_path / "bin" / "shellcheck"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text("#!/bin/sh\nprintf '\\xff\\xfe\\x00'\n")   # --version emits non-UTF-8 bytes
    fake.chmod(0o755)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [(2, "SC2086", "Double quote")])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\nrm $1\n")
    out = hook(edit_payload(f, "rm $1", session="bin"))[1]
    # the notice probe must never take the edit's linting down with it
    assert "SC2086" in out and str(fake) in out


def test_notice_line_is_exactly_id_version_path_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setenv("QC_SECRET_SENTINEL", "s3cr3t-value")
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    first = hook(edit_payload(f, "echo ok", session="pure"))[1]
    # exact equality: pins the "id version (path)" format AND that no env/argv/token leaks in
    assert first == ('check-code: shellcheck 9.9.9 (%s) — installed and linting the lines you '
                     'edit ("check-code.py doctor" lists all installed linters)' % fake)
    assert "s3cr3t-value" not in first


def test_notice_then_findings_in_same_session(tmp_path, monkeypatch):
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    calls = {"n": 0}

    def fake_run(lin, p):
        calls["n"] += 1
        return [(2, "SC2086", "Double quote")] if calls["n"] > 1 else []
    monkeypatch.setattr(cc, "run_linter", fake_run)
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    first = hook(edit_payload(f, "echo ok", session="cf"))[1]
    assert str(fake) in first and "SC2086" not in first     # clean edit: notice only
    f.write_text("#!/bin/bash\nrm $1\n")
    second = hook(edit_payload(f, "rm $1", session="cf"))[1]
    assert "SC2086" in second and str(fake) not in second   # findings appear, notice suppressed


def test_check_help_names_the_notice_as_hook_only():
    r = cli("--help")   # the subcommand's help= text shows in the TOP-LEVEL command list
    text = " ".join(re.sub(r"-\n\s*", "-", r.stdout).split())   # unwrap argparse's hyphen line breaks
    assert r.returncode == 0 and "notice is hook-only" in text


def test_notice_fails_quiet_when_state_dir_is_unwritable(tmp_path, monkeypatch):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    monkeypatch.setattr(cc.tempfile, "tempdir", str(ro))
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    try:
        # unwritable state dir: the notice must NOT refire on every edit, and never crash
        assert hook(edit_payload(f, "echo ok", session="ro"))[1] == ""
        assert hook(edit_payload(f, "echo ok", session="ro"))[1] == ""
    finally:
        ro.chmod(0o755)


def test_notice_skipped_without_session_id(tmp_path, monkeypatch):
    fake = _fake_shellcheck_bin(tmp_path)
    _patch_fake_shellcheck(monkeypatch, fake)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])
    f = tmp_path / "s.sh"
    f.write_text("#!/bin/bash\necho ok\n")
    # no session id: the shared "nosession.json" would leak the once-flag across sessions
    assert hook(edit_payload(f, "echo ok", session=""))[1] == ""


def test_tier_none_silences_the_notice_even_when_linter_installed(tmp_path, monkeypatch):
    _setup_tier("none")
    monkeypatch.setattr(cc, "find_binary", lambda name: "/bin/" + name)  # linter "installed"
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [(1, "F401", "unused")])
    f = tmp_path / "a.py"
    f.write_text("import os\n")
    # tier "none" must block the notice path too, not just the linting
    assert hook(edit_payload(f, "import os", session="tn"))[1] == ""


@pytest.mark.parametrize("payload", [
    "{garbage", json.dumps({}), json.dumps({"tool_input": {"file_path": "/nonexistent/x.py"}}),
])
def test_fail_open_on_bad_input(payload):
    out, old = io.StringIO(), sys.stdout
    sys.stdout = out
    try:
        assert cc.run_hook(io.StringIO(payload)) == 0
    finally:
        sys.stdout = old
    assert out.getvalue() == ""


def test_fail_open_when_linter_crashes(tmp_path, monkeypatch):
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    monkeypatch.setattr(cc, "find_binary", lambda name: "/bin/" + name)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: (_ for _ in ()).throw(
        subprocess.TimeoutExpired("ruff", 10)))
    assert hook(edit_payload(f, "x = 1")) == (0, "")


def test_off_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_CODE_OFF", "1")
    f = tmp_path / "a.py"
    f.write_text("import os\n")
    assert hook(edit_payload(f, "import os")) == (0, "")


# ---------------------------------------------------------------- local linters

def test_local_linter_and_disable(tmp_path, monkeypatch):
    home = Path(os.environ["CHECK_CODE_HOME"])
    home.mkdir(parents=True)
    fake = tmp_path / "fakelint"
    fake.write_text('#!/bin/sh\necho "$1:2:5: warning: bad thing (R42)"\n')
    fake.chmod(0o755)
    (home / "linters.local.json").write_text(json.dumps({
        "disabled": ["ruff"],
        "linters": [{"id": "fake", "language": "Toy", "ext": ["toy"], "command": [str(fake), "{file}"]}]}))
    f = tmp_path / "a.toy"
    f.write_text("one\ntwo\n")
    ids = [lin["id"] for lin in cc.load_linters()]
    assert "ruff" not in ids and "fake" in ids
    out = hook(edit_payload(f, "two"))[1]
    assert "L2 R42 bad thing" in out


# ---------------------------------------------------------------- CLI (real subprocess)

def cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env=dict(os.environ))


def test_help_runs_without_side_effects():
    r = cli("--help")
    assert r.returncode == 0 and "CHECK_CODE_OFF" in r.stdout and "doctor" in r.stdout
    assert not Path(os.environ["CHECK_CODE_HOME"]).exists()


def test_unknown_flag_and_no_command_exit_2():
    assert cli("--bogus").returncode == 2
    assert cli().returncode == 2


def test_doctor_lists_builtins():
    r = cli("doctor")
    assert "ruff" in r.stdout and "shellcheck" in r.stdout


def test_doctor_lists_the_floor_checks():
    r = cli("doctor")
    for code in ("GATED-IMPORT", "SILENT-STDERR", "BASH4-ONLY", "REQUIRES-NO-DOOR"):
        assert code in r.stdout, code


def test_help_lists_requires_no_door_and_the_new_bash4_rows():
    out = cli("--help").stdout
    assert "REQUIRES-NO-DOOR" in out and "declare -l/-u" in out and "${arr[i],,}" in out


def test_doctor_marks_probe_broken_linter_as_not_functional(monkeypatch, capsys):
    """0.5.1 deferred minor: doctor must not call a present-but-broken linter "installed" —
    the probe decides (same rule as sync/setup)."""
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    monkeypatch.setattr(cc, "load_linters", lambda: [dict(lin)])
    monkeypatch.setattr(cc, "find_binary", lambda name: "/fake/" + name)
    monkeypatch.setattr(cc, "linter_ready", lambda lin, probe_runner=None: False)
    rc = cc.cmd_doctor(argparse.Namespace())
    out = capsys.readouterr().out
    assert "fake" in out and "NOT functional" in out
    assert rc == 1                       # a broken linter cannot lint: counts as missing


@needs_ruff
def test_hook_via_subprocess_emits_hook_json(tmp_path):
    f = tmp_path / "m.py"
    f.write_text("def f(x=[]):\n    return x\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "hook"], capture_output=True, text=True,
                       input=json.dumps(edit_payload(f, "def f(x=[]):\n    return x")),
                       env=dict(os.environ))
    assert r.returncode == 0
    assert json.loads(r.stdout)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"


# ---------------------------------------------------------------- built-in checks: stderr-pipe

def write_payload(path, session="w"):
    return {"session_id": session, "tool_name": "Write", "tool_input": {"file_path": str(path)}}


def test_popen_stderr_pipe_unread_is_flagged(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "proc.wait()\n")
    _, out = hook(edit_payload(f, "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)"))
    assert "STDERR-PIPE" in out and "L3" in out and "communicate()" in out


def test_unassigned_popen_stderr_pipe_is_flagged(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "subprocess.Popen(cmd, stderr=subprocess.PIPE)\n")
    _, out = hook(edit_payload(f, "subprocess.Popen(cmd, stderr=subprocess.PIPE)"))
    assert "STDERR-PIPE" in out and "L3" in out


def test_check_call_stderr_pipe_is_flagged(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "subprocess.check_call(cmd, stderr=subprocess.PIPE)\n")
    _, out = hook(edit_payload(f, "subprocess.check_call(cmd, stderr=subprocess.PIPE)"))
    assert "STDERR-PIPE" in out and "L3" in out


def test_popen_stderr_pipe_without_any_linter_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "proc.wait()\n")
    _, out = hook(edit_payload(f, "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)"))
    assert "STDERR-PIPE" in out and "not installed" not in out


def test_popen_stderr_pipe_on_untouched_line_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "proc.wait()\n"
        "a0 = 0\n"
        "a1 = 0\n"
        "y = 2\n")
    _, out = hook(edit_payload(f, "y = 2"))
    assert "STDERR-PIPE" not in out


def test_popen_stderr_pipe_drained_via_communicate_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "proc.communicate()\n")
    _, out = hook(write_payload(f))
    assert "STDERR-PIPE" not in out


def test_popen_stderr_pipe_read_directly_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "proc.stderr.read()\n")
    _, out = hook(write_payload(f))
    assert "STDERR-PIPE" not in out


def test_run_stderr_pipe_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "subprocess.run(cmd, stderr=subprocess.PIPE)\n")
    _, out = hook(write_payload(f))
    assert "STDERR-PIPE" not in out


def test_popen_devnull_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.DEVNULL)\n"
        "proc.wait()\n")
    _, out = hook(write_payload(f))
    assert "STDERR-PIPE" not in out


def test_popen_handed_to_a_reader_stays_quiet(tmp_path):
    f = tmp_path / "probe.py"
    f.write_text(
        "import subprocess\n"
        "cmd = ['echo', 'hi']\n"
        "proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)\n"
        "def drain(p):\n"
        "    p.stderr.read()\n"
        "drain(proc)\n")
    _, out = hook(write_payload(f))
    assert "STDERR-PIPE" not in out


def test_broken_python_file_does_not_crash_the_builtin(tmp_path):
    f = tmp_path / "broken.py"
    f.write_text("def broken(:\n")
    code, out = hook(write_payload(f))
    assert code == 0 and "STDERR-PIPE" not in out


# ---------------------------------------------------------------- built-in checks: gated-import

# verbatim module-top import block of cost-tracker v0.26.2 bin/shared_costs.py (lines 9-19;
# the plan named bin/cost-tracker, but at v0.26.2 the tomllib import is shared_costs.py:17)
COST_TRACKER_IMPORTS = (
    "import hashlib\n"
    "import json\n"
    "import math\n"
    "import os\n"
    "import pathlib\n"
    "import re\n"
    "import sqlite3\n"
    "import time\n"
    "import tomllib\n"
    "from datetime import datetime, timezone\n"
    "from urllib.parse import urlparse\n"
)


def test_gated_import_tomllib_module_top_is_flagged(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("import tomllib\n")
    _, out = hook(write_payload(f))
    # exact lines: a bare "L1" is satisfied by ruff's L1 F401 (final review 2026-12-08)
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"] and "tomllib" in out and "3.11" in out


def test_gated_import_from_form_is_flagged(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("from tomllib import loads\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"] and "tomllib" in out


def test_gated_import_dotted_compression_zstd_is_flagged(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("from compression import zstd\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"] and "compression.zstd" in out


def test_gated_import_in_try_except_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("try:\n    import tomllib\nexcept ImportError:\n    tomllib = None\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_under_version_if_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("import sys\nif sys.version_info >= (3, 11):\n    import tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_inside_function_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("def load():\n    import tomllib\n    return tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_floor_from_pyproject_311_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nrequires-python = ">=3.11"\n')
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    f = pkg / "m.py"
    f.write_text("import tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_env_floor_invalid_reports_error(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_CODE_PYTHON_FLOOR", "banana")
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" in out and "CHECK_CODE_PYTHON_FLOOR" in out


def test_gated_import_env_floor_invalid_reports_error_on_edit(tmp_path, monkeypatch):
    # M3 QC 2026-12-08: the env error sat on line 1 under a range-filtered code, so an Edit far
    # from line 1 dropped it — after _note_once had already spent the session's one notice.
    monkeypatch.setenv("CHECK_CODE_PYTHON_FLOOR", "banana")
    f = tmp_path / "m.py"
    f.write_text("a = 1\n\nb = 2\nc = 3\ny = 2\n")
    _, out = hook(edit_payload(f, "y = 2", session="env-edit-far"))
    assert "CHECK_CODE_PYTHON_FLOOR" in out


def test_gated_import_env_invalid_without_session_id_is_shown_every_time(tmp_path, monkeypatch):
    # final review 2026-12-08: with no session_id the once-flag lived under the shared
    # "nosession" key, so the first id-less session spent it for every later one
    monkeypatch.setenv("CHECK_CODE_PYTHON_FLOOR", "banana")
    f = tmp_path / "m.py"
    f.write_text("x = 1\n")
    payload = write_payload(f)
    payload.pop("session_id", None)
    _, first = hook(payload)
    _, second = hook(payload)
    assert "CHECK_CODE_PYTHON_FLOOR" in first and "CHECK_CODE_PYTHON_FLOOR" in second


def test_gated_import_ordinary_stdlib_stays_quiet(tmp_path, monkeypatch):
    # planted negative: a widened GATED_MODULES (e.g. json) must turn this RED
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("import json\nimport os\nfrom pathlib import Path\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_untouched_line_stays_quiet(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("import tomllib\n\na = 1\nb = 2\nc = 3\ny = 2\n")
    _, out = hook(edit_payload(f, "y = 2"))
    assert "GATED-IMPORT" not in out


def test_gated_import_cost_tracker_regression(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "shared_costs.py"
    f.write_text(COST_TRACKER_IMPORTS)
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" in out and "L9" in out and "tomllib" in out
    # exactly L9 — not a count, and not a bare "L9" (ruff's L9 F401 satisfies that): the output caps
    # at 10 findings, so a widened match on L2 (json) pushes L9's GATED-IMPORT out of view
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["9"]


def test_gated_import_picks_the_highest_version_module(tmp_path, monkeypatch):
    # floor 3.11: tomllib (3.11) is within the floor, annotationlib (3.14) is not — the 3.14 hit must win
    monkeypatch.setenv("CHECK_CODE_PYTHON_FLOOR", "3.11")
    f = tmp_path / "m.py"
    f.write_text("import tomllib, annotationlib\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"]
    assert "annotationlib" in out and "3.14" in out
    assert "import of tomllib" not in out


def test_gated_import_whole_compression_package_is_3_14(tmp_path, monkeypatch):
    # the compression package itself is new in 3.14 — `from compression import gzip` counts too
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = tmp_path / "m.py"
    f.write_text("from compression import gzip\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"]
    assert "of compression needs Python 3.14" in out


def test_gated_import_pyproject_compatible_release_floor(tmp_path, monkeypatch):
    # ~=3.11 means >=3.11,<4: tomllib (3.11) is within the floor
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nrequires-python = "~=3.11"\n')
    f = tmp_path / "m.py"
    f.write_text("import tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_pyproject_strictly_greater_floor(tmp_path, monkeypatch):
    # >3.10 means at least 3.11 — same floor as >=3.11
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nrequires-python = ">3.10"\n')
    f = tmp_path / "m.py"
    f.write_text("import tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out


def test_gated_import_commented_requires_python_does_not_set_floor(tmp_path, monkeypatch):
    # a commented-out requires-python must not raise the floor (anchored to line start)
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n# requires-python = ">=3.12"\n')
    f = tmp_path / "m.py"
    f.write_text("import tomllib\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"]


# ---------------------------------------------------------------- built-in checks: silent-stderr

# verbatim lines from cost-tracker v0.26.2 bin/statusline-render.sh (537 and 552),
# re-verified 2026-12-08 against `git show v0.26.2:bin/statusline-render.sh` in that repo
SILENT_STDERR_537 = 'JSON_OUT=$(python3 "$CT_BIN" statusline --fast --json 2>/dev/null) || JSON_OUT='
SILENT_STDERR_552 = ("TODAY_SEG=$(printf '%s' \"$INPUT\" | python3 \"$CT_BIN\" statusline --fast"
                     " --payload - 2>/dev/null | head -1) || TODAY_SEG=")


def test_silent_stderr_cost_tracker_537_is_flagged(tmp_path):
    f = tmp_path / "render.sh"
    f.write_text("#!/bin/bash\n" + SILENT_STDERR_537 + "\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" in out and "L2" in out and "advisory:" in out


def test_silent_stderr_cost_tracker_552_is_flagged(tmp_path):
    # the redirect sits mid-pipeline inside the substitution
    f = tmp_path / "render.sh"
    f.write_text("#!/bin/bash\n" + SILENT_STDERR_552 + "\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" in out and "L2" in out


def test_silent_stderr_empty_quotes_variant_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/sh\nX=$(cmd 2>/dev/null) || X=\"\"\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" in out and "L2" in out


def test_silent_stderr_local_variant_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nf() {\n  local X=$(cmd 2>/dev/null) || X=\n}\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) SILENT-STDERR", out) == ["3"]   # a bare "L3" matches shellcheck's own L3


def test_silent_stderr_nonempty_fallback_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nX=$(cmd 2>/dev/null) || X=0\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_true_inside_substitution_stays_quiet(tmp_path):
    # the optional-value idiom: the substitution itself cannot fail
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nv=$(git rev-parse HEAD 2>/dev/null || true) || v=\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_colon_inside_substitution_stays_quiet(tmp_path):
    # `|| :` is the same cannot-fail idiom as `|| true` (final review 0.7.0 #12)
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nv=$(git rev-parse HEAD 2>/dev/null || :) || v=\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_colon_word_inside_is_still_flagged(tmp_path):
    # negative twin: `|| :foo` is not the no-op builtin, the substitution can still fail
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nv=$(cmd 2>/dev/null || :foo) || v=\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) SILENT-STDERR", out) == ["2"]


def test_silent_stderr_redirect_to_file_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nX=$(cmd 2>\"$err\") || X=\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_no_redirect_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nX=$(cmd) || X=\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_no_fallback_stays_quiet(tmp_path):
    # no `|| NAME=` after the substitution: nothing falls back to empty, nothing to advise
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nX=$(cmd 2>/dev/null)\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_python_file_stays_quiet(tmp_path):
    # not valid Python, so ast-based rules stay quiet too — this line WOULD match the
    # SILENT-STDERR shape if the rule ran on .py files; the extension gate must block it
    f = tmp_path / "m.py"
    f.write_text("x=$(cmd 2>/dev/null) || x=\n")
    _, out = hook(write_payload(f))
    assert "SILENT-STDERR" not in out


def test_silent_stderr_untouched_line_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nX=$(cmd 2>/dev/null) || X=\na=1\nb=2\nc=3\ny=2\n")
    _, out = hook(edit_payload(f, "y=2"))
    assert "SILENT-STDERR" not in out


# ---------------------------------------------------------------- built-in checks: bash4-only

# one runnable snippet per BASH4_TABLE row; test_bash4_real_bash32_agrees runs each under
# the real /bin/bash -c and expects a NON-zero exit — failure of the snippet IS the proof
# the row is bash-4-only, not self-consistency
BASH4_RUNNABLE = [
    "declare -A m=([a]=1)",
    "typeset -A m=([a]=1)",
    "mapfile -t arr < /dev/null",
    "readarray -t arr < /dev/null",
    "x=HELLO; echo ${x,,}",
    "y=hello; echo ${y^^}",
    "z=hello; echo ${z^}",
    "printf 'hi\\n' |& wc -l",
    "echo hi &>>/dev/null",
    "coproc echo hi",
    "declare -n ref=x",
    "v=hi; echo ${v@Q}",
    "shopt -s globstar",
    # 0.7.1 (final review 0.7.0 #12): each must ALSO fail under the real 3.2 below
    "declare -l lo=ABC",
    "declare -u up=abc",
    "declare -r -A ro=([a]=1)",
]


def test_bash4_declare_A_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + BASH4_RUNNABLE[0] + "\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" in out and "L2" in out


def test_bash4_mapfile_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + BASH4_RUNNABLE[2] + "\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" in out and "L2" in out


def test_bash4_lowercase_expansion_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + BASH4_RUNNABLE[4] + "\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" in out and "L2" in out


def test_bash4_pipe_amp_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + BASH4_RUNNABLE[7] + "\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" in out and "L2" in out


def test_bash4_nameref_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + BASH4_RUNNABLE[10] + "\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" in out and "L2" in out


def test_bash4_every_table_row_is_flagged(tmp_path, monkeypatch):
    # 15 constructs in one file: raise the output cap so every finding renders
    monkeypatch.setenv("CHECK_CODE_MAX", "99")
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n" + "\n".join(BASH4_RUNNABLE)
                 + "\nf() {\n  local -A m=([a]=1)\n  local -n r=m\n}\n")
    _, out = hook(write_payload(f))
    n = len(BASH4_RUNNABLE)
    expected = [str(i + 2) for i in range(n)] + [str(n + 3), str(n + 4)]  # the two local lines
    assert sorted(re.findall(r"L(\d+) BASH4-ONLY", out), key=int) == expected
    # the shebang line must not be a BASH4-ONLY hit (NO-HELP on L1 is a different rule)
    assert "L1 BASH4-ONLY" not in out


def test_bash4_in_zsh_script_stays_quiet(tmp_path):
    # zsh spells these its own way; a zsh shebang script must never be flagged
    f = tmp_path / "a.zsh"
    f.write_text("#!/bin/zsh\ntypeset -A m\nmsg=${x:l}\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_sh_and_shebangless_stay_quiet(tmp_path):
    # /bin/sh is POSIX sh, and a file without a shebang is not claimed to be bash at all
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/sh\ndeclare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out
    g = tmp_path / "b.bash"
    g.write_text("declare -A m=([a]=1)\n")
    _, out = hook(write_payload(g))
    assert "BASH4-ONLY" not in out


def test_bash4_in_comment_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\n# features: declare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_in_single_quotes_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\necho 'declare -A m'\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_trailing_comment_stays_quiet(tmp_path):
    # the rule's own advice ends in a trailing comment — flagging it would be self-defeating
    f = tmp_path / "a.sh"
    f.write_text('#!/bin/bash\nwhile read -r l; do a+=("$l"); done < f  # bash 3.2: no mapfile\n')
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_construct_with_trailing_comment_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\ndeclare -A m  # map\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2"]


def test_bash4_hash_inside_expansion_is_not_a_comment(tmp_path):
    # ${#arr[@]} keeps its # (no whitespace before it); the mapfile after `;` is command position
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\necho ${#arr[@]}; mapfile -t a < f\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2"]


def test_bash4_mapfile_as_plain_word_stays_quiet(tmp_path):
    # only command position counts: cat "$mapfile" / cp a mapfile.json are not mapfile calls
    f = tmp_path / "a.sh"
    f.write_text('#!/bin/bash\ncat "$mapfile"\ncp a mapfile.json b\n')
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_mapfile_in_command_position_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nmapfile -t a < f\ntrue && readarray -t b < g\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2", "3"]


def test_bash4_shopt_query_globstar_stays_quiet(tmp_path):
    # `shopt -q globstar` only ASKS whether the option is set — safe on bash 3.2
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nshopt -q globstar 2>/dev/null && echo on\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_shopt_s_globstar_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\nshopt -s globstar\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2"]


def test_bash4_untouched_line_stays_quiet(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\ndeclare -A m=([a]=1)\na=1\nb=2\ny=2\n")
    _, out = hook(edit_payload(f, "y=2"))
    assert "BASH4-ONLY" not in out


def test_bash4_real_bash32_agrees():
    # prove the table against the real interpreter: on this Mac /bin/bash is 3.2, so every
    # flagged construct must FAIL to run under it (skip visibly where it is not)
    ver = subprocess.run(["/bin/bash", "--version"], capture_output=True, text=True).stdout
    if "version 3.2." not in ver:
        pytest.skip("/bin/bash is not 3.2: %r" % ver.splitlines()[0])
    for snippet in BASH4_RUNNABLE:
        rc = subprocess.run(["/bin/bash", "-c", snippet], capture_output=True).returncode
        assert rc != 0, "bash 3.2 ACCEPTED a flagged construct: %r" % snippet


def test_bash4_declare_r_alone_stays_quiet(tmp_path):
    # negative twin of `declare -r -A`: a read-only scalar is bash 3.2
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\ndeclare -r x=1\nlocal -r y=2\ndeclare -a arr\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_array_element_case_is_flagged(tmp_path):
    f = tmp_path / "a.sh"
    f.write_text("#!/bin/bash\narr=(HI); echo ${arr[0],,} ${arr[i]^^}\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2"]


def test_bash4_array_element_case_is_silently_wrong_on_real_bash32():
    # why the row exists although 3.2 does NOT reject it: measured 2026-12-09, 3.2 returns
    # the element UNCHANGED with exit 0 (bash 5: "hi") — a silent wrong answer, not an error
    ver = subprocess.run(["/bin/bash", "--version"], capture_output=True, text=True).stdout
    if "version 3.2." not in ver:
        pytest.skip("/bin/bash is not 3.2: %r" % ver.splitlines()[0])
    r = subprocess.run(["/bin/bash", "-c", "arr=(HI); echo ${arr[0],,}"], capture_output=True, text=True)
    assert (r.returncode, r.stdout) == (0, "HI\n")


def test_bash4_array_element_plain_expansion_stays_quiet(tmp_path):
    # negative twin of ${arr[0],,}: indexing and length are 3.2
    f = tmp_path / "a.sh"
    f.write_text('#!/bin/bash\necho "${arr[0]}" ${#arr[@]} ${arr[i]:-x}\n')
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


def test_bash4_apostrophe_in_dquotes_does_not_hide_code(tmp_path):
    # the two apostrophes used to pair up as one 'single-quoted' span and swallow the declare;
    # NOT in BASH4_RUNNABLE: under 3.2 the last echo succeeds, so bash -c exits 0 anyway
    f = tmp_path / "a.sh"
    f.write_text('#!/bin/bash\necho "can\'t"; declare -A q; echo "won\'t"\n')
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["2"]


def test_bash4_single_quotes_after_dquoted_apostrophe_still_stripped(tmp_path):
    # negative twin: a real single-quoted span after a dquoted apostrophe stays prose
    f = tmp_path / "a.sh"
    f.write_text('#!/bin/bash\necho "can\'t" \'declare -A m\'\n')
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out


# ---------------------------------------------------------------- built-in checks: requires: marker

def _door_repo(tmp_path, door=True):
    """tmp_path (already a git repo via the autouse fixture) with bin/run as the door when door=True."""
    (tmp_path / "lib").mkdir()
    if door:
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "run").write_text("#!/bin/sh\nexec bash lib/x.sh\n")
    return tmp_path / "lib"


def test_requires_marker_exempts_bash4_internal(tmp_path):
    f = _door_repo(tmp_path) / "x.sh"
    f.write_text("#!/bin/bash\n# requires: bash>=4 (door: bin/run)\ndeclare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert "BASH4-ONLY" not in out and "REQUIRES-NO-DOOR" not in out


def test_requires_marker_absent_still_flags(tmp_path):
    f = _door_repo(tmp_path) / "x.sh"
    f.write_text("#!/bin/bash\n# reached through bin/run\ndeclare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["3"]


def test_requires_marker_missing_door_is_flagged_and_exempts_nothing(tmp_path):
    f = _door_repo(tmp_path, door=False) / "x.sh"
    f.write_text("#!/bin/bash\n# requires: bash>=4 (door: bin/run)\ndeclare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) REQUIRES-NO-DOOR", out) == ["2"]
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["3"]


def test_requires_marker_without_door_clause_is_flagged(tmp_path):
    f = _door_repo(tmp_path) / "x.sh"
    f.write_text("#!/bin/bash\n# requires: bash>=4\ndeclare -A m=([a]=1)\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) REQUIRES-NO-DOOR", out) == ["2"]
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["3"]


def test_requires_marker_is_version_bounded(tmp_path):
    # bash>=4 covers 4.0 constructs only: a nameref needs 4.3 and must still fire
    f = _door_repo(tmp_path) / "x.sh"
    f.write_text("#!/bin/bash\n# requires: bash>=4 (door: bin/run)\ndeclare -A m\ndeclare -n r=m\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["4"]


def test_requires_marker_python_raises_the_floor(tmp_path, monkeypatch):
    monkeypatch.delenv("CHECK_CODE_PYTHON_FLOOR", raising=False)
    f = _door_repo(tmp_path) / "m.py"
    f.write_text("# requires: python>=3.11 (door: bin/run)\nimport tomllib\n")
    _, out = hook(write_payload(f))
    assert "GATED-IMPORT" not in out
    g = tmp_path / "lib" / "n.py"   # same repo, no marker: the 3.9 floor still applies
    g.write_text("import tomllib\n")
    _, out = hook(write_payload(g))
    assert re.findall(r"L(\d+) GATED-IMPORT", out) == ["1"]


def test_requires_marker_after_line_5_is_ignored(tmp_path):
    f = _door_repo(tmp_path) / "x.sh"
    f.write_text("#!/bin/bash\n:\n:\n:\n:\n# requires: bash>=4 (door: bin/run)\ndeclare -A m\n")
    _, out = hook(write_payload(f))
    assert re.findall(r"L(\d+) BASH4-ONLY", out) == ["7"]


def test_requires_no_door_shows_on_a_far_edit(tmp_path):
    # file-level: an Edit nowhere near the header still reports the dead exemption
    f = _door_repo(tmp_path, door=False) / "x.sh"
    f.write_text("#!/bin/bash\n# requires: bash>=4 (door: bin/run)\na=1\nb=2\nc=3\ny=2\n")
    _, out = hook(edit_payload(f, "y=2"))
    assert "REQUIRES-NO-DOOR" in out


# ---------------------------------------------------------------- built-in checks: no --help

def test_write_new_shell_script_without_help_is_flagged(tmp_path):
    f = tmp_path / "do-thing.sh"
    f.write_text("#!/bin/bash\necho doing\n")
    _, out = hook(write_payload(f, session="h1"))
    assert "NO-HELP" in out and "RUNNING" in out


def test_write_new_zsh_script_without_help_is_flagged(tmp_path):
    # zsh matches no external linter at all -- the built-ins must still run
    f = tmp_path / "prompt"
    f.write_text("#!/bin/zsh\necho hi\n")
    _, out = hook(write_payload(f, session="h2"))
    assert "NO-HELP" in out


def test_write_main_guard_py_script_without_parsing_is_flagged(tmp_path):
    f = tmp_path / "runner.py"
    f.write_text("if __name__ == \"__main__\":\n    print(\"go\")\n")
    _, out = hook(write_payload(f, session="h3"))
    assert "NO-HELP" in out


def test_write_py_script_with_argparse_stays_quiet(tmp_path):
    f = tmp_path / "cli.py"
    f.write_text("#!/usr/bin/env python3\nimport argparse\n"
                 "parser = argparse.ArgumentParser()\nparser.parse_args()\n")
    _, out = hook(write_payload(f, session="h4"))
    assert "NO-HELP" not in out


def test_write_shell_script_with_getopts_stays_quiet(tmp_path):
    f = tmp_path / "do.sh"
    f.write_text("#!/bin/bash\nwhile getopts \"v\" o; do :; done\n")
    _, out = hook(write_payload(f, session="h5"))
    assert "NO-HELP" not in out


def test_write_py_module_stays_quiet(tmp_path):
    # no shebang and no __main__ guard: a library module, not a script
    f = tmp_path / "lib.py"
    f.write_text("def add(a, b):\n    return a + b\n")
    _, out = hook(write_payload(f, session="h6"))
    assert "NO-HELP" not in out


def test_write_pytest_file_under_tests_dir_stays_quiet(tmp_path):
    # pytest collects it; nobody runs it by hand, so --help would be meaningless
    d = tmp_path / "tests"
    d.mkdir()
    f = d / "test_thing.py"
    f.write_text("#!/usr/bin/env python3\ndef test_x():\n    pass\n\n"
                 "if __name__ == \"__main__\":\n    test_x()\n")
    _, out = hook(write_payload(f, session="h6a"))
    assert "NO-HELP" not in out


def test_write_test_named_py_outside_tests_dir_stays_quiet(tmp_path):
    f = tmp_path / "test_thing.py"
    f.write_text("#!/usr/bin/env python3\nif __name__ == \"__main__\":\n    pass\n")
    _, out = hook(write_payload(f, session="h6b"))
    assert "NO-HELP" not in out


def test_write_sourced_library_header_stays_quiet(tmp_path):
    f = tmp_path / "lib.sh"
    f.write_text("#!/bin/bash\n# Shared helpers -- sourced by launch.sh, not executable on its own.\n"
                 "helper() { echo hi; }\n")
    _, out = hook(write_payload(f, session="h6c"))
    assert "NO-HELP" not in out


def test_sourced_mention_deep_in_body_does_not_exempt(tmp_path):
    # the exemption reads the HEADER only: a script that merely mentions 'sourced by'
    # far down is still a runnable script and must still be flagged
    f = tmp_path / "run.sh"
    f.write_text("#!/bin/bash\n" + "echo step\n" * 30 + "# note: sourced by nobody\n")
    _, out = hook(write_payload(f, session="h6d"))
    assert "NO-HELP" in out


def test_tests_in_name_but_not_a_dir_component_still_flagged(tmp_path):
    f = tmp_path / "mytests-runner.sh"
    f.write_text("#!/bin/bash\necho go\n")
    _, out = hook(write_payload(f, session="h6e"))
    assert "NO-HELP" in out


def test_write_markdown_stays_quiet(tmp_path):
    f = tmp_path / "notes.md"
    f.write_text("# notes\n")
    assert hook(write_payload(f, session="h7")) == (0, "")


def test_no_help_not_repeated_within_a_session(tmp_path):
    f = tmp_path / "do-thing.sh"
    f.write_text("#!/bin/bash\necho doing\n")
    _, first = hook(write_payload(f, session="h8"))
    _, second = hook(write_payload(f, session="h8"))
    assert "NO-HELP" in first and "NO-HELP" not in second


def test_edit_of_existing_script_gets_no_help_check(tmp_path):
    f = tmp_path / "do-thing.sh"
    f.write_text("#!/bin/bash\necho doing\n")
    _, out = hook(edit_payload(f, "echo doing"))
    assert "NO-HELP" not in out


def test_doctor_lists_builtin_checks():
    r = cli("doctor")
    assert "builtin" in r.stdout


def test_doctor_shows_the_recorded_tier(tmp_path, monkeypatch, capsys):
    _setup_tier("polyglot")
    rc = cc.cmd_doctor(None)
    out = capsys.readouterr().out
    assert rc == 0 and out.splitlines()[0] == "tier: polyglot"


def test_doctor_reports_setup_never_run(capsys):
    home = Path(os.environ["CHECK_CODE_HOME"])
    assert not home.exists() or not (home / "config.json").exists()
    rc = cc.cmd_doctor(None)
    assert rc == 0 and capsys.readouterr().out.splitlines()[0] == "tier: setup never run"


def test_doctor_reports_an_invalid_recorded_tier_loudly(tmp_path, monkeypatch, capsys):
    home = Path(os.environ["CHECK_CODE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text('{"tier": "zzz"}', encoding="utf-8")
    cc.cmd_doctor(None)
    out = capsys.readouterr().out
    assert "setup never run" in out and "zzz" in out      # loud, not a silent default


def test_doctor_marks_linters_outside_the_recorded_tier(tmp_path, monkeypatch, capsys):
    _setup_tier("basic")
    monkeypatch.setattr(cc, "find_binary", lambda n: "/bin/" + n if n in ("ruff", "biome") else None)
    cc.cmd_doctor(None)
    out = capsys.readouterr().out
    # installed: shows the path, even out of tier (an installed linter still runs)
    assert "ruff        Python   /bin/ruff" in out
    assert "biome       TS/JS    /bin/biome" in out
    # missing AND out of tier: excluded on purpose, so not a MISSING
    assert "not in your tier (basic)" in out
    # missing but IN tier: the drift case (C4), still a MISSING with its install hint
    assert "shellcheck" in out and ("MISSING (brew install shellcheck — or: uv tool install "
                                    "shellcheck-py — or: pixi global install shellcheck)") in out


# ---------------------------------------------------------------- built-in checks: hardcoded paths

def test_hardcoded_cache_version_path_is_flagged(tmp_path):
    f = tmp_path / "tool.sh"
    f.write_text("#!/bin/bash\nls ~/.claude/plugins/cache/haiggoh/free-agents/0.44.1/bin\n")
    _, out = hook(edit_payload(f, 'ls ~/.claude/plugins/cache/haiggoh/free-agents/0.44.1/bin'))
    assert "HARDCODED-PATH" in out and "L2" in out and "portability" in out.lower()


def test_hardcoded_workspace_checkout_path_is_flagged(tmp_path):
    f = tmp_path / "tool.sh"
    f.write_text("#!/bin/bash\ncd ~/ClaudeWorkspace/free-agents && git status\n")
    _, out = hook(edit_payload(f, 'cd ~/ClaudeWorkspace/free-agents && git status'))
    assert "HARDCODED-PATH" in out


def test_hardcoded_home_path_is_flagged(tmp_path):
    f = tmp_path / "tool.py"
    f.write_text('x = 1\np = "/Users/bra0002h/.claude/settings.json"\n')
    _, out = hook(edit_payload(f, 'p = "/Users/bra0002h/.claude/settings.json"'))
    assert "HARDCODED-PATH" in out


def test_users_shared_stays_quiet(tmp_path):
    f = tmp_path / "tool.sh"
    f.write_text("#!/bin/bash\nls /Users/Shared/fonts\n")
    out = hook(edit_payload(f, 'ls /Users/Shared/fonts'))[1]
    assert "HARDCODED-PATH" not in out
    assert hook(edit_payload(f, 'ls /Users/Shared/fonts'))[1] == ""


def test_changelog_lines_stay_quiet(tmp_path):
    f = tmp_path / "CHANGELOG.md"
    f.write_text("# Changelog\nshipped from ~/.claude/plugins/cache/haiggoh/free-agents/0.44.1 today\n")
    assert hook(edit_payload(f, "shipped from ~/.claude/plugins/cache/haiggoh/free-agents/0.44.1 today"))[1] == ""


def test_tmp_built_fixture_lines_stay_quiet(tmp_path):
    f = tmp_path / "test_fix.py"
    line = '# fixture: p = tmp_path / "plugins/cache/own/name/1.2.3"  ($TMP-built)'
    f.write_text("x = 1\n" + line + "\n")
    out = hook(edit_payload(f, line))[1]
    assert "HARDCODED-PATH" not in out
    assert hook(edit_payload(f, line))[1] == ""


def test_hardcoded_path_on_untouched_line_stays_quiet(tmp_path):
    f = tmp_path / "tool.sh"
    f.write_text("#!/bin/bash\nls ~/.claude/plugins/cache/a/b/1.0.0/x\necho hi\necho ho\necho he\ny = 3\n")
    _, out = hook(edit_payload(f, "y = 3"))
    assert "HARDCODED-PATH" not in out


def test_hardcoded_path_scope_is_git_repos_only(tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside")  # a sibling dir: no .git above it
    outside.mkdir(exist_ok=True)
    f = outside / "notes.py"
    # split so this test file's own source line carries no full path (the hook would flag it)
    line = 'p = "/Users/' + "bra0002h" + '/.claude/x"'
    f.write_text("x = 1\n" + line + "\n")
    _, out = hook(edit_payload(f, line))
    # not a git repo: out of scope (the first call may carry the once-per-session linter notice)
    assert "HARDCODED-PATH" not in out
    subprocess.run(["git", "init", "-q", str(outside)], check=True, capture_output=True)
    _, out = hook(edit_payload(f, line))
    assert "HARDCODED-PATH" in out  # the same line, now inside a repo


def test_hardcoded_path_in_plan_or_doc_md_is_exempt(tmp_path):
    """waypoint check-code-hardcoded-path: plans and docs describe THIS machine's local state
    (a ~/.claude/plans entry naming a worktree path is correct there), so the portability rule
    is for code/published files, not prose. Measured 2026-11-03: the hook flagged L33 of a
    plans/*.md file."""
    plans = tmp_path / "plans"
    plans.mkdir()
    f = plans / "2026-11-03-thing.md"
    # split so the test source carries no full path AND the content line has no fixture
    # marker — otherwise the exemption under test would be vacuous
    line = "work in " + "~/ClaudeWorkspace/" + ".wt/rtc-110 off main a79cf58"
    f.write_text("# plan\n" + line + "\n")
    assert hook(edit_payload(f, line))[1] == ""  # .md in a git repo: exempt
    docs = tmp_path / "docs"
    docs.mkdir()
    f2 = docs / "notes.md"
    f2.write_text("x\n" + line + "\n")
    assert hook(edit_payload(f2, line))[1] == ""


def test_hardcoded_path_in_skill_md_is_still_flagged(tmp_path):
    """skills/*.md is PUBLISHED plugin content — the portability rule applies there (the repo's
    own test_skills.sh greps skills/ for machine paths independently). The docs exemption must
    not swallow it."""
    s = tmp_path / "skills" / "demo"
    s.mkdir(parents=True)
    f = s / "SKILL.md"
    line = "edit " + "~/ClaudeWorkspace/" + "free-agents/bin/x.py"
    f.write_text("---\nname: demo\ndescription: d\n---\n" + line + "\n")
    _, out = hook(edit_payload(f, line))
    assert "HARDCODED-PATH" in out


# ---------------------------------------------------------------- built-in checks: skill budget

def skill_doc(body_words, front_words=0):
    front = "---\nname: x\ndescription: d %s\n---\n" % ("fw" * front_words)
    return front + "\n" + " ".join(["word"] * body_words) + "\n"


def test_oversized_skill_md_is_flagged_on_write(tmp_path):
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(1600))
    _, out = hook(write_payload(f, session="sb1"))
    assert "SKILL-BUDGET" in out and "references/" in out


def test_undersized_skill_md_stays_quiet(tmp_path):
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(800))
    assert hook(write_payload(f, session="sb2"))[1] == ""


def test_skill_budget_counts_body_not_frontmatter(tmp_path):
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(100, front_words=1400))
    assert hook(write_payload(f, session="sb3"))[1] == ""


def test_non_skill_markdown_stays_quiet(tmp_path):
    f = tmp_path / "notes.md"
    f.write_text(" ".join(["word"] * 1600) + "\n")
    assert hook(write_payload(f, session="sb4"))[1] == ""


def test_skill_budget_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_CODE_SKILL_BUDGET_WORDS", "10")
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(12))
    _, out = hook(write_payload(f, session="sb5"))
    assert "SKILL-BUDGET" in out


def test_skill_budget_fires_once_per_session(tmp_path):
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(1600))
    _, first = hook(write_payload(f, session="sb6"))
    _, second = hook(write_payload(f, session="sb6"))
    assert "SKILL-BUDGET" in first and "SKILL-BUDGET" not in second


def test_skill_budget_on_far_edit_still_fires(tmp_path):
    # a whole-file property must not be silenced by the touched-lines filter
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(1600) + "\n" + "\n".join("pad line %d" % i for i in range(400)))
    _, out = hook(edit_payload(f, "pad line 399 touched"))
    assert "SKILL-BUDGET" in out


def test_skill_budget_refires_when_word_count_grows(tmp_path):
    # obs 0225: a count larger than the last reported one must warn again;
    # an unchanged count keeps the once-per-session dedupe
    f = tmp_path / "SKILL.md"
    f.write_text(skill_doc(1600))
    _, first = hook(write_payload(f, session="sb7"))
    assert "SKILL-BUDGET" in first
    f.write_text(skill_doc(1601))  # one word of growth must already re-fire (no rounding)
    _, grown = hook(write_payload(f, session="sb7"))
    assert "SKILL-BUDGET" in grown
    _, same = hook(write_payload(f, session="sb7"))
    assert "SKILL-BUDGET" not in same


# ---------------------------------------------------------------- built-in checks: menu nav

def test_numbered_quit_is_flagged(tmp_path):
    f = tmp_path / "menu.sh"
    f.write_text('#!/bin/bash\necho "5) Exit"\n')
    _, out = hook(edit_payload(f, 'echo "5) Exit"'))
    assert "MENU-NAV" in out and "numbers = actions" in out


def test_numbered_back_is_flagged(tmp_path):
    f = tmp_path / "menu.py"
    f.write_text('x = 1\nprint("2) Back")\n')
    _, out = hook(edit_payload(f, 'print("2) Back")'))
    assert "MENU-NAV" in out


def test_numbered_cancel_is_flagged(tmp_path):
    f = tmp_path / "menu.py"
    f.write_text('x = 1\n_box row "3) Cancel"\n')
    _, out = hook(edit_payload(f, '_box row "3) Cancel"'))
    assert "MENU-NAV" in out


def test_numbered_action_stays_quiet(tmp_path):
    f = tmp_path / "menu.sh"
    f.write_text('#!/bin/bash\necho "1) Install everything"\n')
    out = hook(edit_payload(f, 'echo "1) Install everything"'))[1]
    assert "MENU-NAV" not in out
    assert hook(edit_payload(f, 'echo "1) Install everything"'))[1] == ""


def test_lowercase_label_stays_quiet(tmp_path):
    # the plan's grammar pattern targets capitalised label rows; keep scope
    f = tmp_path / "menu.sh"
    f.write_text('#!/bin/bash\necho "5) exit"\n')
    out = hook(edit_payload(f, 'echo "5) exit"'))[1]
    assert "MENU-NAV" not in out
    assert hook(edit_payload(f, 'echo "5) exit"'))[1] == ""


def test_letter_navigation_stays_quiet(tmp_path):
    f = tmp_path / "menu.sh"
    f.write_text('#!/bin/bash\necho "q) Quit  ·  b Back"\n')
    out = hook(edit_payload(f, 'echo "q) Quit  ·  b Back"'))[1]
    assert "MENU-NAV" not in out
    assert hook(edit_payload(f, 'echo "q) Quit  ·  b Back"'))[1] == ""


# ---------------------------------------------------------------- mutation: each check is what fires

def test_mutation_new_checks_are_what_fire(tmp_path, monkeypatch):
    f = tmp_path / "tool.sh"
    f.write_text('#!/bin/bash\necho "5) Exit"\nls ~/.claude/plugins/cache/a/b/1.0.0/x\n')
    monkeypatch.setattr(cc, "_menu_nav_lines", lambda content: [])
    assert "MENU-NAV" not in hook(edit_payload(f, 'echo "5) Exit"'))[1]
    assert "HARDCODED-PATH" in hook(edit_payload(f, 'ls ~/.claude/plugins/cache/a/b/1.0.0/x'))[1]
    monkeypatch.setattr(cc, "_hardcoded_path_lines", lambda content: [])
    assert "HARDCODED-PATH" not in hook(edit_payload(f, 'ls ~/.claude/plugins/cache/a/b/1.0.0/x'))[1]
    big = tmp_path / "SKILL.md"
    big.write_text(skill_doc(1600))
    monkeypatch.setattr(cc, "_skill_body_after_frontmatter", lambda content: "tiny")
    assert "SKILL-BUDGET" not in hook(write_payload(big, session="mut1"))[1]


# ---------------------------------------------------------------- branding: the mark leads the findings report

def test_findings_header_leads_with_the_branding_mark(tmp_path):
    f = tmp_path / "do-thing.sh"
    f.write_text("#!/bin/bash\necho doing\n")
    _, out = hook(write_payload(f, session="brand1"))
    assert out.splitlines()[0].startswith("🩻 check-code: ")
    assert "issue(s) in" in out and "NO-HELP" in out


def test_findings_header_exact_string(tmp_path):
    # Exact-string pin on the formatter seam: synthetic findings, so the header is
    # deterministic and independent of which linters this machine happens to have.
    out = cc._format_findings([(1, "NO-HELP", "msg")], None, tmp_path / "do-thing.sh")
    assert out.splitlines()[0] == (
        "🩻 check-code: 1 issue(s) in the file you just wrote, do-thing.sh (as of THIS edit -- "
        "a sibling edit in the same batch may already fix them) -- fix them now, or say why a "
        "finding is intentional:")


# ---------------------------------------------------------------- catalog: the verified polyglot linters

FIXTURES = ROOT / "tests" / "fixtures"


def test_biome_parser_reads_real_fixture():
    out = cc._biome_parse((FIXTURES / "biome-checkstyle.xml").read_text(encoding="utf-8"))
    assert (1, "noExplicitAny", "Unexpected any. Specify a different type.") in out
    assert (2, "noDebugger", "This is an unexpected use of the debugger statement.") in out
    assert {code for _, code, _ in out} >= {"noUnusedVariables", "useConst"}


def test_biome_parser_empty_stdout_is_no_findings():
    assert cc._biome_parse("") == []


def test_swiftlint_parser_reads_real_fixture():
    out = cc._gcc_parse((FIXTURES / "swiftlint.txt").read_text(encoding="utf-8"))
    assert (6, "colon", "Colon Spacing Violation: Colons should be next to the identifier "
             "when specifying a type and next to the key in dictionary literals") in out
    assert (5, "identifier_name", "Identifier Name Violation: Function name 'Fetchdata()' "
             "should start with a lowercase character") in out


def test_actionlint_parser_reads_real_fixture():
    assert cc._actionlint_parse(
        (FIXTURES / "actionlint.txt").read_text(encoding="utf-8")) == [
        (7, "shell-name", 'shell name "fish" is invalid. available names are '
                           '"bash", "pwsh", "python", "sh"')]


def test_rubocop_parser_reads_real_fixture():
    assert cc._rubocop_parse(
        (FIXTURES / "rubocop.json").read_text(encoding="utf-8")) == [
        (2, "Lint/UselessAssignment", "Useless assignment to variable - `x`.")]
    assert cc._rubocop_parse("") == []


def test_catalog_dispatch_new_languages(tmp_path):
    linters = cc.load_linters()
    ids = lambda p: [lin["id"] for lin in cc.linters_for(p, linters)]  # noqa: E731
    assert ids(tmp_path / "a.ts") == ["biome", "typescript-lsp"]
    assert ids(tmp_path / "a.tsx") == ["biome", "typescript-lsp"]
    assert ids(tmp_path / "a.js") == ["biome", "typescript-lsp"]
    assert ids(tmp_path / "a.jsx") == ["biome", "typescript-lsp"]
    assert ids(tmp_path / "a.swift") == ["swiftlint", "swiftformat"]   # 0.5.3: both run on .swift
    assert ids(tmp_path / "a.rb") == ["rubocop"]
    assert ids(tmp_path / "a.json") == []       # no catalog entry claims json (notice rule C1)
    assert ids(tmp_path / "compose.yml") == []  # non-workflow yaml never reaches actionlint


def test_actionlint_matches_by_workflow_path(tmp_path):
    linters = cc.load_linters()
    wf = tmp_path / ".github" / "workflows" / "ci.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text("on: push\n")
    assert [lin["id"] for lin in cc.linters_for(wf, linters)] == ["actionlint"]
    other = tmp_path / ".github" / "workflows" / "release.yaml"
    other.write_text("on: push\n")
    assert [lin["id"] for lin in cc.linters_for(other, linters)] == ["actionlint"]


def test_version_is_the_same_everywhere():
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert cc.VERSION == manifest["version"]
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## [%s]" % cc.VERSION in changelog


def test_catalog_tiers_and_install_data(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: "/stub/brew" if name == "brew" else None)
    cat = {lin["id"]: lin for lin in cc.load_linters()}
    assert cat["ruff"]["tier"] == "basic" and cat["shellcheck"]["tier"] == "basic"
    for ident in ("biome", "swiftlint", "rubocop", "actionlint"):
        assert cat[ident]["tier"] == "polyglot"
        assert cat[ident]["install"]["manager"] == "brew"
    assert {k: v for k, v in cat["ruff"]["install"].items() if k != "alt"} == \
        {"manager": "pipx", "cmd": ["pipx", "install", "ruff"]}
    assert cc.install_hint(cat["biome"]) == "brew install biome"   # brew here: just its route
    assert cc.install_hint({"id": "x", "install": "npm install -g x"}) == "npm install -g x"


def test_install_hint_tolerates_malformed_local_entries():
    # a local linters.local.json entry may carry install as a dict with a plain-string cmd
    assert cc.install_hint({"id": "x", "install": {"cmd": "npm install x"}}) == "npm install x"
    assert cc.install_hint({"id": "x"}) == ""
    # no "manager" key: never drivable, and must not crash the route lookup
    assert cc.install_route({"id": "x", "install": {"cmd": "npm install x"}}) is None


def test_doctor_shows_install_hint_for_missing_linters(monkeypatch, capsys):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    cc.cmd_doctor(None)
    out = capsys.readouterr().out
    # no manager at all: every route is offered, primary first (0.7.1 root-free routes)
    assert "MISSING (pipx install ruff — or: uv tool install ruff — or: pixi global install ruff)" in out
    assert "MISSING (brew install biome — or: pixi global install biome)" in out
    assert "MISSING (brew install rubocop)" in out          # no root-free route: brew only
    assert "{" not in out   # no raw install dict may leak into the display


def _stub_bin(tmp_path, monkeypatch, name, fixture):
    stub_dir = tmp_path / ("stubs-" + name)
    stub_dir.mkdir(exist_ok=True)
    stub = stub_dir / name
    # /bin/cat: the stub must not depend on PATH, which this helper re-points at the stub dir
    stub.write_text('#!/bin/sh\n/bin/cat "%s"\n' % fixture)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(stub_dir))
    monkeypatch.setattr(cc, "EXTRA_PATH", [])


def test_stubbed_linters_run_end_to_end(tmp_path, monkeypatch):
    # biome: real captured XML via a stub binary, filtered to the touched line
    f = tmp_path / "a.ts"
    f.write_text("const a: any = 1;\ndebugger;\nlet x =  1;\n")
    _stub_bin(tmp_path, monkeypatch, "biome", FIXTURES / "biome-checkstyle.xml")
    _, out = hook(edit_payload(f, "debugger;"))
    assert "noDebugger" in out and "L2" in out

    # swiftlint: gcc-style parse, rule from the trailing parens
    s = tmp_path / "a.swift"
    s.write_text("import Foundation\n\nclass MyVC {\n    var dsfsd = 0\n"
                 "    func Fetchdata() -> Void {\n        let x:Int = 1\n        print(x)\n"
                 "    }\n}\n")
    _stub_bin(tmp_path, monkeypatch, "swiftlint", FIXTURES / "swiftlint.txt")
    _, out = hook(edit_payload(s, "let x:Int = 1"))
    assert "L6 colon" in out and "identifier_name" in out

    # rubocop: json parse, cop name as the code, cop prefix stripped from the message
    r = tmp_path / "a.rb"
    r.write_text("def f\n  x = 1\nend\ny = 2\nputs y\n")
    _stub_bin(tmp_path, monkeypatch, "rubocop", FIXTURES / "rubocop.json")
    _, out = hook(edit_payload(r, "x = 1"))
    assert "L2 Lint/UselessAssignment" in out and "Useless assignment" in out


def test_stubbed_actionlint_gets_the_format_template(tmp_path, monkeypatch):
    stub_dir = tmp_path / "stubs-actionlint"
    stub_dir.mkdir()
    calls = tmp_path / "argv.txt"
    stub = stub_dir / "actionlint"
    stub.write_text('#!/bin/sh\nprintf "%%s\\n" "$@" >> "%s"\n/bin/cat "%s"\n'
                    % (calls, FIXTURES / "actionlint.txt"))  # append: the linter is also probed with --version
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(stub_dir))
    monkeypatch.setattr(cc, "EXTRA_PATH", [])
    wf = tmp_path / ".github" / "workflows" / "ci.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text("on: push\njobs:\n  b:\n    runs-on: l\n    steps:\n"
                  "      - run: x\n        shell: fish\n")
    _, out = hook(edit_payload(wf, "shell: fish"))
    assert "L7 shell-name" in out
    argv = calls.read_text()
    assert "-format" in argv and cc.ACTIONLINT_FORMAT in argv and str(wf) in argv


# ---------------------------------------------------------------- the quiet coverage notice

def _setup_tier(tier=None):
    """Record a setup tier in the isolated CHECK_CODE_HOME (None = setup never ran)."""
    home = Path(os.environ["CHECK_CODE_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    if tier is not None:
        (home / "config.json").write_text(json.dumps({"tier": tier}))


def test_c1_uncovered_file_types_are_always_silent(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier()  # no setup ever recorded
    for name, body in (("notes.md", "hello\n"), ("data.json", "{}\n"), ("list.txt", "x\n")):
        f = tmp_path / name
        f.write_text(body)
        assert hook(edit_payload(f, body.strip(), session="c1"))[1] == ""


def test_c3_notice_once_per_session_in_total(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier()
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    first = hook(edit_payload(f, "x = 1", session="n"))[1]
    assert ".py edits are not linted" in first and "next session start" in first
    assert '"setup --tier none"' in first
    assert not first.startswith("🩻")   # 0.3.1: the notice stays unbranded (credit-moments rule)
    # once per session in TOTAL, not per language: a different language stays silent
    t = tmp_path / "b.ts"
    t.write_text("const a = 1;\n")
    assert hook(edit_payload(t, "const a = 1;", session="n"))[1] == ""
    assert hook(edit_payload(f, "x = 1", session="n"))[1] == ""      # same file too
    assert ".py edits" in hook(edit_payload(f, "x = 1", session="n2"))[1]  # new session: fires


def test_c3_label_for_extensionless_files(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier()
    s = tmp_path / "deploy"
    s.write_text("#!/bin/bash\necho hi\n")
    out = hook(edit_payload(s, "echo hi", session="sb"))[1]
    assert "shell edits are not linted" in out


def test_c2_tier_excluding_language_is_silent(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier("basic")
    t = tmp_path / "b.ts"
    t.write_text("const a = 1;\n")
    assert hook(edit_payload(t, "const a = 1;", session="t"))[1] == ""  # C2: user chose basic


def test_c4_missing_in_tier_linter_points_at_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier("basic")
    p = tmp_path / "a.py"
    p.write_text("x = 1\n")
    first = hook(edit_payload(p, "x = 1", session="t"))[1]
    assert "ruff" in first and "setup" in first and "pipx install" not in first
    assert hook(edit_payload(p, "x = 1", session="t"))[1] == ""        # once per session per linter


def test_c4_is_per_linter_not_per_session_total(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier("polyglot")
    p = tmp_path / "a.py"
    p.write_text("x = 1\n")
    first = hook(edit_payload(p, "x = 1", session="u"))[1]
    t = tmp_path / "b.ts"
    t.write_text("const a = 1;\n")
    second = hook(edit_payload(t, "const a = 1;", session="u"))[1]
    # C4 names the linter and the tier, not the per-tool install command; per linter, not once total
    assert "ruff" in first and "tier" in first and "pipx install" not in first
    assert "biome" in second and "brew install" not in second


def test_c2_tier_none_silences_and_stops_external_linters(tmp_path, monkeypatch):
    _setup_tier("none")
    monkeypatch.setattr(cc, "find_binary", lambda name: "/bin/" + name)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [(1, "F401", "unused import")])
    f = tmp_path / "a.py"
    f.write_text("import os\n")
    assert hook(edit_payload(f, "import os", session="v"))[1] == ""    # runs nothing, says nothing


def test_clean_covered_edit_prints_the_linter_notice_once(tmp_path, monkeypatch):
    def fake_find(name):
        return "/bin/ruff" if name == "ruff" else None
    monkeypatch.setattr(cc, "find_binary", fake_find)
    monkeypatch.setattr(cc, "run_linter", lambda lin, p: [])   # covered, and the lint is clean
    _setup_tier()
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    first = hook(edit_payload(f, "x = 1", session="w"))[1]
    assert "ruff" in first and "/bin/ruff" in first and "issue(s)" not in first
    assert hook(edit_payload(f, "x = 1", session="w"))[1] == ""  # covered + clean: notice once per session


def test_findings_print_without_the_notice(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier()
    f = tmp_path / "probe.py"
    f.write_text("import subprocess\nproc = subprocess.Popen(['x'], stderr=subprocess.PIPE)\n"
                 "proc.wait()\n")
    _, out = hook(edit_payload(f, "proc = subprocess.Popen(['x'], stderr=subprocess.PIPE)",
                               session="z"))
    assert "STDERR-PIPE" in out and "not linted" not in out


def test_invalid_recorded_tier_reads_as_never_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    _setup_tier("banana")
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    out = hook(edit_payload(f, "x = 1", session="q"))[1]
    assert "not linted" in out    # C3: an invalid tier is not a choice the user made


# ---------------------------------------------------------------- setup: tiers, installs, config

def _stub_setup(monkeypatch, present=(), managers=("brew", "pipx"), runner=None):
    """Stub find_binary + the injectable install runner; returns the call log."""
    def fake_find(name):
        return "/bin/" + name if (name in present or name in managers) else None
    monkeypatch.setattr(cc, "find_binary", fake_find)
    calls = []

    def fake_run(cmd):
        calls.append(list(cmd))
        return True, "ok"
    monkeypatch.setattr(cc, "_run_install", runner or fake_run)
    return calls


def _config():
    return json.loads((Path(os.environ["CHECK_CODE_HOME"]) / "config.json").read_text())


def setup_args(tier, yes=True, dry_run=False):
    return argparse.Namespace(tier=tier, yes=yes, dry_run=dry_run)


def test_setup_dry_run_changes_nothing(monkeypatch, capsys):
    calls = _stub_setup(monkeypatch)
    rc = cc.cmd_setup(setup_args("polyglot", dry_run=True))
    out = capsys.readouterr().out
    assert rc == 0 and "dry run" in out and "brew install biome" in out
    assert calls == []                                                  # runner never called
    assert not (Path(os.environ["CHECK_CODE_HOME"]) / "config.json").exists()


def test_setup_yes_installs_and_records_the_tier(monkeypatch, capsys):
    installed = set()                      # shared with find_binary: an install makes it appear
    monkeypatch.setattr(cc, "find_binary",
                        lambda name: "/bin/" + name
                        if (name in installed or name in ("brew", "pipx")) else None)
    calls = []

    def fake_run(cmd):
        calls.append(list(cmd))
        installed.add(cmd[-1])
        return True, "ok"
    monkeypatch.setattr(cc, "_run_install", fake_run)
    rc = cc.cmd_setup(setup_args("basic"))
    out = capsys.readouterr().out
    assert rc == 0
    assert calls == [["pipx", "install", "ruff"], ["brew", "install", "shellcheck"]]
    assert "installed: /bin/ruff" in out and "installed: /bin/shellcheck" in out
    assert _config() == {"tier": "basic"}


def test_setup_reports_a_planted_failed_install(monkeypatch, capsys):
    # planted positive: the runner "succeeds" but leaves no binary -> FAILED, tier still recorded
    _stub_setup(monkeypatch, runner=lambda cmd: (True, "Everything up-to-date"))
    rc = cc.cmd_setup(setup_args("basic"))
    out = capsys.readouterr().out
    assert rc == 0 and "FAILED" in out and "ruff" in out
    assert _config() == {"tier": "basic"}


def test_setup_missing_manager_prints_the_command_and_continues(monkeypatch, capsys):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)          # nothing, no manager
    calls = []
    monkeypatch.setattr(cc, "_run_install",
                        lambda cmd: (calls.append(list(cmd)), (True, "ok"))[1])
    rc = cc.cmd_setup(setup_args("basic"))
    out = capsys.readouterr().out
    assert rc == 0 and "cannot install here" in out and calls == []
    assert "pipx install ruff" in out                                   # the command to run yourself
    assert _config() == {"tier": "basic"}


def test_setup_records_none_and_installs_nothing(monkeypatch, capsys):
    calls = _stub_setup(monkeypatch)
    rc = cc.cmd_setup(setup_args("none"))
    out = capsys.readouterr().out
    assert rc == 0 and calls == [] and "silent" in out
    assert _config() == {"tier": "none"}


def test_setup_rerun_changes_the_tier(monkeypatch):
    _stub_setup(monkeypatch, present=("ruff", "shellcheck", "biome", "swiftlint", "rubocop",
                                      "actionlint"))
    cc.cmd_setup(setup_args("basic"))
    cc.cmd_setup(setup_args("none"))
    assert _config() == {"tier": "none"}


def test_setup_declined_confirmation_changes_nothing(monkeypatch, capsys):
    calls = _stub_setup(monkeypatch)
    monkeypatch.setattr(cc, "_isatty", lambda: True)
    monkeypatch.setattr(cc, "_confirm", lambda count: False)
    rc = cc.cmd_setup(setup_args("basic", yes=False))
    assert rc == 0 and "aborted" in capsys.readouterr().out and calls == []
    assert not (Path(os.environ["CHECK_CODE_HOME"]) / "config.json").exists()


def test_setup_requires_yes_when_not_a_tty(monkeypatch, capsys):
    _stub_setup(monkeypatch)
    monkeypatch.setattr(cc, "_isatty", lambda: False)
    rc = cc.cmd_setup(setup_args("basic", yes=False))
    assert rc == 2 and "yes" in capsys.readouterr().err.lower()


def test_setup_yes_without_a_tier_installs_the_polyglot_default(monkeypatch, capsys):
    # the owner's default is opt-out: `setup --yes` with no --tier = confirmed polyglot
    monkeypatch.setattr(cc, "_isatty", lambda: False)
    monkeypatch.setattr(cc, "xcode_present", lambda: True)   # host-independent: gate met
    installed = set()
    monkeypatch.setattr(cc, "find_binary",
                        lambda n: "/bin/" + n
                        if (n in installed or n in ("brew", "pipx")) else None)
    calls = []

    def fake_run(cmd):
        calls.append(list(cmd))
        installed.add(cmd[-1])
        return True, "ok"
    monkeypatch.setattr(cc, "_run_install", fake_run)
    rc = cc.cmd_setup(setup_args(None))
    out = capsys.readouterr().out
    assert rc == 0
    assert calls == [["pipx", "install", "ruff"], ["brew", "install", "shellcheck"],
                     ["brew", "install", "biome"], ["brew", "install", "swiftlint"],
                     ["brew", "install", "swiftformat"],
                     ["brew", "install", "rubocop"],
                     ["brew", "install", "typescript-language-server", "typescript"],
                     ["npm", "install", "--prefix", str(cc.config_home() / "tsserver"),
                      "typescript@6"],
                     ["brew", "install", "actionlint"]]
    assert _config() == {"tier": "polyglot"}
    assert "installed: /bin/actionlint" in out


def test_setup_bare_non_tty_run_still_refuses(monkeypatch, capsys):
    # no --tier, no --yes, no TTY: nothing is confirmed, so nothing happens
    _stub_setup(monkeypatch)
    monkeypatch.setattr(cc, "_isatty", lambda: False)
    rc = cc.cmd_setup(setup_args(None, yes=False))
    assert rc == 2 and not (Path(os.environ["CHECK_CODE_HOME"]) / "config.json").exists()


def test_setup_menu_enter_is_the_shown_default_and_q_quits(capsys):
    lines = iter(["", "2", "q", "3"])
    read = lambda prompt="": next(lines)   # noqa: E731
    assert cc._prompt_tier(read) == "polyglot"   # Enter = the shown default (owner: opt-out)
    assert cc._prompt_tier(read) == "basic"      # 2 = opt-in
    assert cc._prompt_tier(read) is None
    assert cc._prompt_tier(read) == "none"


def test_setup_menu_reprompts_on_garbage(capsys):
    lines = iter(["banana", "1"])
    assert cc._prompt_tier(lambda prompt="": next(lines)) == "polyglot"
    assert "1, 2, 3" in capsys.readouterr().out


def test_setup_menu_shows_polyglot_first_as_the_default():
    assert "Enter = polyglot" in cc.SETUP_MENU
    assert cc.SETUP_MENU.index("polyglot") < cc.SETUP_MENU.index("basic")


def test_setup_menu_opens_with_the_branded_title_and_subtitle():
    """csl-style header (user spec 2026-11-03): the About pair + proper name on the title
    line, a styled subtitle, the '=' rule — all before the menu's own caption."""
    block = (
        "🩻🔬 Check Code\n"
        "   Lints the lines Claude just edited\n"
        + "=" * 72 + "\n"
    )
    assert block in cc.SETUP_MENU
    assert cc.SETUP_MENU.index("🩻🔬 Check Code") < cc.SETUP_MENU.index("check-code setup")


# ------------------------------------------- 0.5.0: help/menu text built FROM the catalog

def test_help_epilog_lists_every_catalog_linter():
    for lin in cc.BUILTIN:
        assert lin["id"] in cc.HELP_EPILOG, lin["id"]


def test_help_cli_lists_every_catalog_linter():
    r = cli("--help")
    assert r.returncode == 0
    for lin in cc.BUILTIN:
        assert lin["id"] in r.stdout, lin["id"]


def test_setup_help_cli_lists_every_catalog_linter():
    r = cli("setup", "--help")
    assert r.returncode == 0
    for lin in cc.BUILTIN:
        assert lin["id"] in r.stdout, lin["id"]


def test_setup_epilog_lists_every_catalog_linter():
    for lin in cc.BUILTIN:
        assert lin["id"] in cc.SETUP_EPILOG, lin["id"]


def test_setup_menu_lists_every_catalog_linter_on_its_tier_line():
    menu = cc.SETUP_MENU
    seg_poly = menu[menu.index("1) polyglot"):menu.index("2) basic")]
    seg_basic = menu[menu.index("2) basic"):menu.index("3) none")]
    for lin in cc.BUILTIN:
        # polyglot covers basic too (tier_covers), so its line lists every catalog linter
        assert lin["id"] in seg_poly, lin["id"]
        if lin["tier"] == "basic":
            assert lin["id"] in seg_basic, lin["id"]


def test_tier_summary_polyglot_covers_every_catalog_linter():
    # the same rule setup_plan installs by: polyglot includes the basic linters
    for lin in cc.BUILTIN:
        assert cc.tier_covers("polyglot", lin["tier"])
        assert lin["id"] in cc._tier_summary("polyglot"), lin["id"]


# ------------------------------------------- 0.5.0: functional probes (linter_ready)

def _fake_linter(**over):
    base = {"id": "fake", "language": "Fake", "binary": "fake-bin", "tier": "polyglot",
            "install": {"manager": "brew", "cmd": ["brew", "install", "fake"]},
            "ext": ["fake"], "shebang": None,
            "command": lambda path: ["fake-bin", str(path)], "parse": lambda out: []}
    base.update(over)
    return base


def test_typescript_lsp_entry_carries_probe_and_full_install():
    entry = next(e for e in cc.BUILTIN if e["id"] == "typescript-lsp")
    assert entry["install"]["cmd"] == ["brew", "install", "typescript-language-server", "typescript"]
    assert entry["probe"]["expect_code"] == "2322"
    fixture = SCRIPT.parent.parent / entry["probe"]["fixture"]
    assert fixture.is_file(), fixture


# ---- 0.5.3: private typescript@6 lib (TS 7 ships no tsserver.js) ---------------------

def test_install_cmds_expands_home_in_extra():
    entry = next(e for e in cc.BUILTIN if e["id"] == "typescript-lsp")
    cmds = cc.install_cmds(entry)
    assert cmds[0][:2] == ["brew", "install"]
    assert cmds[-1] == ["npm", "install", "--prefix", str(cc.config_home() / "tsserver"),
                        "typescript@6"]


def test_install_hint_shows_every_step():
    entry = next(e for e in cc.BUILTIN if e["id"] == "typescript-lsp")
    assert " && npm install --prefix " in cc.install_hint(entry)


def test_run_installs_stops_at_first_failure():
    calls = []

    def run(cmd):
        calls.append(list(cmd))
        return cmd[0] != "npm", ("npm: command not found" if cmd[0] == "npm" else "ok")

    ok, reason = cc._run_installs([["brew", "install", "x"], ["npm", "i"], ["gem", "i"]], run)
    assert ok is False and reason == "npm: command not found"
    assert calls == [["brew", "install", "x"], ["npm", "i"]]


def test_worker_runs_extra_commands_then_probes(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    calls = []
    seen = {"n": 0}

    def run_install(cmd):
        calls.append(list(cmd))
        return True, "ok"

    def ready(_lin):
        seen["n"] += 1
        return seen["n"] > 1          # not ready before the installs, ready after them

    cc._sync_worker(home, "polyglot", _sync_clock(5000.0), run_install, ready)
    assert calls == [["brew", "install", "fake"],
                     ["npm", "install", "--prefix", str(home / "tsserver"),
                      "typescript@6"]]          # {home} expands to the home the worker was given
    state = json.loads((home / "sync-state.json").read_text())
    assert state["results"]["fake"]["status"] == "installed"


def test_extra_command_failure_is_reported(tmp_path, monkeypatch):
    """npm missing (node not installed yet): the failed extra step is reported with a reason
    naming npm — the worker neither crashes nor loops."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    calls = []

    def run_install(cmd):
        calls.append(list(cmd))
        return (cmd[0] != "npm"), ("npm: command not found" if cmd[0] == "npm" else "ok")

    cc._sync_worker(home, "polyglot", _sync_clock(5000.0), run_install, lambda _lin: False)
    assert len(calls) == 2            # stopped at the failed extra step
    state = json.loads((home / "sync-state.json").read_text())
    res = state["results"]["fake"]
    assert res["status"] == "failed" and "npm" in res["reason"]


# ---- 0.5.3: `requires` gate — swiftlint only when full Xcode is present ---------------

XCODE_NOTICE = ("swiftlint skipped: it needs the full Xcode app (a multi-GB App Store "
                "download), which is not installed. Install Xcode yourself if you want "
                "swiftlint; check-code then installs it automatically.")


def _swiftlint_entry():
    return next(e for e in cc.BUILTIN if e["id"] == "swiftlint")


def test_swiftlint_requires_carries_the_exact_notice_copy():
    req = _swiftlint_entry()["requires"]
    assert req["check"] == "xcode" and req["reason"] == XCODE_NOTICE


def test_xcode_present_rejects_command_line_tools(monkeypatch):
    monkeypatch.setattr(cc, "_xcode_select", lambda: "/Library/Developer/CommandLineTools")
    assert cc.xcode_present() is False          # CLT is NOT full Xcode
    monkeypatch.setattr(cc, "_xcode_select",
                        lambda: "/Applications/Xcode.app/Contents/Developer")
    assert cc.xcode_present() is True

    def boom():
        raise OSError("xcode-select missing")
    monkeypatch.setattr(cc, "_xcode_select", boom)
    assert cc.xcode_present() is False


def test_setup_plan_skips_unmet_requirement(monkeypatch):
    monkeypatch.setattr(cc, "xcode_present", lambda: False)
    monkeypatch.setattr(cc, "find_binary", lambda n: "/fake/brew" if n == "brew" else None)
    plan = cc.setup_plan("polyglot")
    sw = [p for p in plan if p[0]["id"] == "swiftlint"][0]
    assert sw[1] == "skipped"
    assert sw[2].startswith("swiftlint skipped: it needs the full Xcode app")


def test_requires_met_installs_normally(monkeypatch):
    monkeypatch.setattr(cc, "xcode_present", lambda: True)
    monkeypatch.setattr(cc, "find_binary", lambda n: "/fake/brew" if n == "brew" else None)
    plan = cc.setup_plan("polyglot")
    sw = [p for p in plan if p[0]["id"] == "swiftlint"][0]
    assert sw[1] == "install"                    # Xcode users see no change


def test_print_plan_labels_skipped_and_setup_never_installs_it(monkeypatch, capsys):
    calls = _stub_setup(monkeypatch)
    monkeypatch.setattr(cc, "xcode_present", lambda: False)
    rc = cc.cmd_setup(setup_args("polyglot"))
    out = capsys.readouterr().out
    assert rc == 0
    assert "skipped (needs Xcode)" in out
    assert all("swiftlint" not in " ".join(c) for c in calls)   # never installed while gated


def test_sync_says_gate_reason_once_and_spawns_nothing_for_it(tmp_path, monkeypatch):
    # M2 QC: one notice PER LINTER (two gated linters here), none for a gated linter that
    # has a probe and its binary present (it must not land in `due` either), no spawn,
    # and no re-say even after 24 h — the notice has no TTL.
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(id="swiftlint", binary="swiftlint",
                       requires={"check": "xcode", "reason": XCODE_NOTICE})
    lin2 = _fake_linter(id="gated2", binary="gated2-bin",
                        requires={"check": "xcode", "reason": "gated2 skipped: reason"})
    probed = _fake_linter(id="gated3", binary="gated3-bin",
                          probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"},
                          requires={"check": "xcode", "reason": "gated3 skipped: reason"})
    monkeypatch.setattr(cc, "BUILTIN", [lin, lin2, probed])
    monkeypatch.setattr(cc, "xcode_present", lambda: False)
    said, spawned = [], []

    def find_bin(n):
        return "/fake/brew" if n == "brew" else "/fake/" + n if n == "gated3-bin" else None

    for t in (1000.0, 2000.0, 1000.0 + 86401):    # the last run is > 24 h later
        cc._sync_main_run(home, "polyglot", _sync_clock(t), spawned.append, find_bin, said.append)
    assert said == [XCODE_NOTICE, "gated2 skipped: reason", "gated3 skipped: reason"]
    assert spawned == []                          # unmet gate: never spawns, never in due


def test_gate_lifts_when_xcode_appears(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(id="swiftlint", binary="swiftlint",
                       requires={"check": "xcode", "reason": XCODE_NOTICE})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    state = {"flip": False}
    monkeypatch.setattr(cc, "xcode_present", lambda: state["flip"])
    said, spawned = [], []

    def find_bin(n):
        return "/fake/brew" if n == "brew" else None

    cc._sync_main_run(home, "polyglot", _sync_clock(1000.0), spawned.append, find_bin, said.append)
    assert said == [XCODE_NOTICE] and spawned == []
    state["flip"] = True                         # Xcode installed since: the gate lifts
    cc._sync_main_run(home, "polyglot", _sync_clock(2000.0), spawned.append, find_bin, said.append)
    assert len(spawned) == 1
    assert any("installing swiftlint" in m for m in said)
    st = json.loads((home / "sync-state.json").read_text())
    assert not (st.get("requires_notice") or {}).get("swiftlint")   # flag cleared


def test_worker_never_installs_unmet(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(id="swiftlint", binary="swiftlint",
                       requires={"check": "xcode", "reason": XCODE_NOTICE})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    monkeypatch.setattr(cc, "xcode_present", lambda: False)
    calls = []
    cc._sync_worker(home, "polyglot", _sync_clock(1000.0),
                    lambda cmd: (calls.append(list(cmd)), (True, "ok"))[1],
                    lambda lin: False)
    assert calls == []
    state_file = home / "sync-state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    assert "swiftlint" not in (state.get("results") or {})
    assert "swiftlint" not in (state.get("probes") or {})   # never probed either


def test_requirement_unmet_with_empty_reason_is_still_unmet(monkeypatch):
    monkeypatch.setattr(cc, "xcode_present", lambda: False)
    lin = _fake_linter(requires={"check": "xcode", "reason": ""})
    assert cc.requirement_unmet(lin)                 # truthy, never "" -> callers can't miss it


def test_setup_help_names_the_xcode_gate():
    line = next(ln for ln in cc.HELP_EPILOG.splitlines() if "swiftlint" in ln)
    assert "requires xcode" in line
    assert "xcode" in cc.SETUP_EPILOG
    assert "requirements:" in cc.SETUP_EPILOG       # gated linters get their own section, not a tier row
    for argv in (("--help",), ("setup", "--help")):   # the shipped CLI text, not just constants
        r = cli(*argv)
        assert r.returncode == 0 and "xcode" in (r.stdout + r.stderr), argv


def test_xcode_select_nonzero_or_timeout_means_no_xcode(monkeypatch):
    """M2 QC: the production failure modes of xcode-select (nonzero exit, timeout) go
    through _xcode_select's None path — fail closed."""
    class FakeProc:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(cc.subprocess, "run", lambda *a, **k: FakeProc())
    assert cc._xcode_select() is None and cc.xcode_present() is False

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired(cmd="xcode-select", timeout=5)
    monkeypatch.setattr(cc.subprocess, "run", timeout)
    assert cc._xcode_select() is None and cc.xcode_present() is False


def test_sync_main_merged_message_carries_the_gate_reason(tmp_path, monkeypatch, capsys):
    """M2 QC: through the shipped entry point (_sync_main), the 0.5.2 single-JSON
    systemMessage carries the gate reason verbatim."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(id="swiftlint", binary="swiftlint",
                       requires={"check": "xcode", "reason": XCODE_NOTICE})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    monkeypatch.setattr(cc, "xcode_present", lambda: False)

    def find_bin(n):
        return "/fake/brew" if n == "brew" else None

    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda argv: None,
                       find_bin=find_bin)
    out = capsys.readouterr().out.strip()
    assert rc == 0
    assert json.loads(out)["systemMessage"] == "🩻 check-code: " + XCODE_NOTICE


# ---- 0.5.3: swiftformat (no Xcode needed) joins the polyglot tier --------------------

def test_swiftformat_in_catalog_polyglot_swift_ext():
    entry = next(e for e in cc.BUILTIN if e["id"] == "swiftformat")
    assert entry["tier"] == "polyglot" and entry["ext"] == ["swift"] and entry["shebang"] is None
    assert entry["binary"] == "swiftformat"
    assert entry["install"] == {"manager": "brew", "cmd": ["brew", "install", "swiftformat"]}
    # trailingCommas is disabled: swiftlint's default trailing_comma rule FORBIDS trailing
    # commas while swiftformat's default ADDS them — opposite verdicts, so swiftlint wins
    assert entry["command"](Path("/x/y.swift")) == \
        ["swiftformat", "--lint", "--reporter", "json", "--disable", "trailingCommas",
         "/x/y.swift"]


def test_swiftformat_parser_reads_real_fixture():
    out = cc._swiftformat_parse((FIXTURES / "swiftformat-lint.txt").read_text(encoding="utf-8"))
    assert (3, "redundantVoidReturnType", "Remove explicit Void return type.") in out
    assert (8, "redundantParens", "Remove redundant parentheses.") in out
    assert all(rule != "trailingCommas" for _, rule, _ in out)   # disabled rule never reported
    assert all(line >= 1 for line, _, _ in out)      # 1-based lines, rule id as the code


def test_swiftformat_parser_empty_is_no_findings():
    assert cc._swiftformat_parse("") == []
    assert cc._swiftformat_parse("[\n\n]") == []       # clean file: empty JSON array on stdout


def test_swiftformat_parser_tolerates_non_json_stdout():
    """A crashed/odd swiftformat (error text or whitespace on stdout) must not crash the
    parser — fail quiet to no findings, like the gcc parser skipping unmatched lines."""
    assert cc._swiftformat_parse("  \n") == []
    assert cc._swiftformat_parse("error: Unexpected end of file at 4:1") == []


BAD_SWIFT = """class Fetchdata {
    var x = 1
    func load() -> Void {
        let arr = [
            1,
            2
        ]
        if (arr.count > 0) {
            print(arr)
        }
    }
}
"""


@pytest.mark.skipif(shutil.which("swiftformat") is None or shutil.which("swiftlint") is None,
                    reason="swift linters not installed")
def test_swiftformat_output_introduces_no_swiftlint_violations(tmp_path):
    """Review Focus 5, measured 2026-11-25: after swiftformat rewrites the file, swiftlint
    must NOT report the rules swiftformat already fixed (redundant_void_return,
    control_statement) nor complain (trailing_comma) about the comma swiftformat added —
    the two linters do not contradict on default rules."""
    src = tmp_path / "bad.swift"
    src.write_text(BAD_SWIFT)
    entry = next(e for e in cc.BUILTIN if e["id"] == "swiftformat")
    apply_cmd = [c for c in entry["command"](src) if c != "--lint"]   # same rules, mutating
    subprocess.run(apply_cmd, capture_output=True, text=True, timeout=60)
    r = subprocess.run(["swiftlint", "lint", "--no-cache", str(src)],
                       capture_output=True, text=True, timeout=60)
    codes = [ln.split("(")[-1].rstrip(")").rstrip() for ln in r.stdout.splitlines() if "(" in ln]
    assert "redundant_void_return" not in codes
    assert "control_statement" not in codes
    assert "trailing_comma" not in codes


@pytest.mark.skipif(shutil.which("swiftformat") is None, reason="swiftformat not installed")
def test_swiftformat_fixture_is_reproducible_by_the_declared_command(tmp_path):
    """M3 QC: the captured fixture must be reproducible by running the catalog's OWN command
    on the same bad file and parsing its stdout — pins that the command (JSON on stdout)
    was measured, not guessed. Dropping --reporter json moves findings to stderr and this
    goes RED."""
    src = tmp_path / "bad.swift"
    src.write_text(BAD_SWIFT)
    entry = next(e for e in cc.BUILTIN if e["id"] == "swiftformat")
    proc = subprocess.run(entry["command"](src), capture_output=True, text=True, timeout=60)
    live = entry["parse"](proc.stdout)
    fixture = cc._swiftformat_parse((FIXTURES / "swiftformat-lint.txt").read_text(encoding="utf-8"))
    assert live == fixture


def test_linter_ready_needs_the_binary(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    assert cc.linter_ready(_fake_linter()) is False


def test_linter_ready_without_probe_is_binary_only(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", lambda name: "/fake/" + name)
    assert cc.linter_ready(_fake_linter()) is True


def test_linter_ready_runs_probe_only_when_binary_present(monkeypatch):
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    calls = []

    def runner(l):
        calls.append(l["id"])
        return True, "ok"

    monkeypatch.setattr(cc, "find_binary", lambda name: "/fake/" + name)
    assert cc.linter_ready(lin, probe_runner=runner) is True
    assert calls == ["fake"]
    monkeypatch.setattr(cc, "find_binary", lambda name: None)
    calls.clear()
    assert cc.linter_ready(lin, probe_runner=runner) is False
    assert calls == []          # no binary -> the probe never runs


def test_linter_ready_broken_probe_is_not_ready(monkeypatch):
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    monkeypatch.setattr(cc, "find_binary", lambda name: "/fake/" + name)
    assert cc.linter_ready(lin, probe_runner=lambda lin: (False, "noServer")) is False


def test_setup_plan_plans_present_but_broken_linter_as_install(monkeypatch):
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    monkeypatch.setattr(cc, "find_binary",
                        lambda name: "/fake/brew" if name == "brew" else "/fake/" + name)
    plan = cc.setup_plan("polyglot", probe_runner=lambda lin: (False, "noServer"))
    assert [(lin["id"], s) for lin, s, _ in plan] == [("fake", "install")]
    assert plan[0][2] == "brew install fake"
    plan = cc.setup_plan("polyglot", probe_runner=lambda lin: (True, "ok"))
    assert [(lin["id"], s) for lin, s, _ in plan] == [("fake", "installed")]


@pytest.mark.skipif(shutil.which("typescript-language-server") is None,
                    reason="typescript-language-server not installed")
def test_default_probe_runs_the_real_driver_on_the_fixture():
    entry = next(e for e in cc.BUILTIN if e["id"] == "typescript-lsp")
    ok, detail = cc._default_probe(entry)
    assert ok, detail


def test_default_probe_can_fail_when_the_code_is_absent(monkeypatch):
    """Negative control for the probe itself: a command that reports NOTHING must make
    the probe fail — otherwise 'probe passed' proves nothing (planted-positive rule)."""
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    lin["command"] = lambda path: ["true"]          # runs, prints nothing
    monkeypatch.setattr(cc, "find_binary", lambda name: None)   # cmd[0] stays "true"
    ok, detail = cc._default_probe(lin)
    assert ok is False
    assert "2322" in detail


def test_failed_probe_detail_carries_the_last_stderr_line(monkeypatch):
    """M1 QC finding: the failing probe detail must carry the driver's own last stderr
    line (the TS7 hint), not just the missing codes — a real subprocess writes it."""
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    lin["command"] = lambda path: ["/bin/sh", "-c",
                                   "echo first-stderr-line >&2; echo probe-stderr-tail >&2"]
    monkeypatch.setattr(cc, "find_binary", lambda name: None)   # cmd[0] stays "/bin/sh"
    ok, detail = cc._default_probe(lin)
    assert ok is False
    assert "probe-stderr-tail" in detail and "first-stderr-line" not in detail


# ------------------------------------------- 0.5.0: sync (SessionStart auto-install)

def _sync_clock(t):
    return lambda: t


def test_sync_spawns_one_worker_and_announces_the_installs(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    out = capsys.readouterr().out.strip()
    assert rc == 0
    assert len(argvs) == 1 and argvs[0][-2:] == ["sync", "--worker"]
    assert json.loads(out)["systemMessage"] == \
        "🩻 check-code: installing fake for your polyglot tier in the background"
    assert (home / "sync.lock").is_file()


def test_sync_fresh_user_many_missing_spawn_one_worker_naming_all(tmp_path, monkeypatch, capsys):
    """The design target: a user who just installed the plugin has MOST linters missing.
    They get ONE worker for all of them and ONE message, never per-linter spam."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [
        _fake_linter(),
        _fake_linter(id="b2", binary="b2-bin"),
        _fake_linter(id="c3", binary="c3-bin",
                     install={"manager": "pipx", "cmd": ["pipx", "install", "c3"]}),
    ])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/brew" if n == "brew"
                  else "/fake/pipx" if n == "pipx" else None)
    out = capsys.readouterr().out.strip()
    assert len(argvs) == 1
    assert json.loads(out)["systemMessage"] == \
        "🩻 check-code: installing fake, b2, c3 for your polyglot tier in the background"


def test_sync_silent_when_everything_ready(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: "/fake/" + n)
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""


def test_sync_tier_none_does_nothing(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    rc = cc._sync_main(home, "none", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: None)
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""


def test_sync_fresh_lock_blocks_second_spawn(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    (home / "sync.lock").write_text(json.dumps({"at": 990.0}))    # 10 s old: fresh
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""


def test_sync_stale_lock_is_broken_and_worker_spawns(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lock = home / "sync.lock"
    lock.write_text(json.dumps({"at": 1000.0 - 1801}))   # > 30 min
    old = time.time() - 4000
    os.utime(lock, (old, old))                           # mtime agrees: stale on both clocks
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    assert len(argvs) == 1
    assert json.loads((home / "sync.lock").read_text())["at"] == 1000.0


# ------------------- 0.5.0 final review: probe-due spawn, lock mtime fallback, notice reset

def test_sync_spawns_worker_when_a_probe_is_due_despite_binary_present(tmp_path, monkeypatch, capsys):
    """Review Critical 1: a PRESENT-but-broken linter (probe fails) must still get a worker.
    The main sync cannot probe (must stay < 1 s), so it trusts the worker's cached probe
    verdict and re-spawns at most once per PROBE_INTERVAL."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    argvs = []
    # binary present, NO probe record -> worker must run to probe it
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/" + n)
    assert len(argvs) == 1
    msg = json.loads(capsys.readouterr().out.strip())["systemMessage"]
    assert "fake" in msg and "verifying" in msg
    # a FRESH probe record -> silent, no spawn
    (home / "sync-state.json").write_text(json.dumps(
        {"results": {}, "probes": {"fake": {"ok": True, "at": 1000.0}}}))
    argvs.clear()
    cc._sync_main(home, "polyglot", _sync_clock(1000.0 + 3600), spawn=argvs.append,
                  find_bin=lambda n: "/fake/" + n)
    assert argvs == [] and capsys.readouterr().out == ""
    # after PROBE_INTERVAL the probe is due again
    cc._sync_main(home, "polyglot", _sync_clock(1000.0 + cc.PROBE_INTERVAL + 1),
                  spawn=argvs.append, find_bin=lambda n: "/fake/" + n)
    assert len(argvs) == 1


def test_worker_records_probe_verdicts_for_the_main_sync(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    cc._sync_worker(home, "polyglot", _sync_clock(7000.0),
                    run_install=lambda cmd: (True, "ok"), ready=lambda lin: True)
    state = json.loads((home / "sync-state.json").read_text())
    assert state["probes"]["fake"] == {"ok": True, "at": 7000.0}
    assert "fake" not in state["results"]     # ready -> nothing installed, nothing to report


def test_sync_empty_lock_with_fresh_mtime_is_held(tmp_path, monkeypatch, capsys):
    """Review Important 3: the O_EXCL create makes the file exist before its JSON is
    visible; an unparseable lock must fall back to its MTIME, not be read as stale."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lock = home / "sync.lock"
    lock.write_text("")                        # created, content not visible yet
    now = time.time()
    os.utime(lock, (now, now))                 # fresh mtime
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    assert argvs == [] and capsys.readouterr().out == ""


def test_sync_empty_lock_with_old_mtime_is_stale(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lock = home / "sync.lock"
    lock.write_text("")
    old = time.time() - 4000
    os.utime(lock, (old, old))
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    assert len(argvs) == 1


def test_manager_notice_resets_once_a_spawn_happens(tmp_path, monkeypatch):
    """Review Important 4: if the user later installs the package manager, a later
    no-manager state must be able to print the line again."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    (home / "sync-state.json").write_text(json.dumps({"results": {}, "manager_notice": True}))
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda argv: None,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    state = json.loads((home / "sync-state.json").read_text())
    assert state["manager_notice"] is False


def test_probe_fixture_candidates_and_fallback(tmp_path):
    """Review Critical 2: the probe fixture must resolve in both layouts (plugin bin/..,
    portable scripts/..), and when an install shipped the CLI alone, a temp fallback keeps
    the probe runnable instead of failing forever. The fallback must equal the fixture."""
    packaged = cc._probe_fixture_path("scripts/probe/bad.ts")
    assert packaged.is_file() and packaged.name == "bad.ts"
    fixture_body = packaged.read_text(encoding="utf-8")
    assert cc.PROBE_FALLBACK_SOURCE.strip() in fixture_body   # the planted-error line is the fixture
    fb = cc._probe_fixture_path("no-such-dir/definitely-missing.ts")
    assert fb.is_file() and fb.read_text(encoding="utf-8") == cc.PROBE_FALLBACK_SOURCE


def test_worker_records_installed_and_failed_per_id(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    good = _fake_linter()                    # install cmd ends in "fake" = its id
    bad = _fake_linter(id="bad", binary="bad-bin",
                       install={"manager": "brew", "cmd": ["brew", "install", "broken-pkg"]})
    monkeypatch.setattr(cc, "BUILTIN", [good, bad])
    (home / "sync.lock").write_text(json.dumps({"at": 1.0}))
    installed = set()

    def run_install(cmd):
        installed.add(cmd[-1])
        return True, "ok"

    def ready(lin):
        return lin["id"] == "fake" and "fake" in installed   # bad never becomes ready

    rc = cc._sync_worker(home, "polyglot", _sync_clock(5000.0), run_install, ready)
    assert rc == 0
    state = json.loads((home / "sync-state.json").read_text())
    assert state["results"]["fake"]["status"] == "installed"
    assert not state["results"]["fake"]["reported"]
    assert state["results"]["bad"]["status"] == "failed"
    assert state["results"]["bad"]["cmd"] == "brew install broken-pkg"
    assert "probe" in state["results"]["bad"]["reason"]   # not the bare "ok" of a succeeded cmd
    assert not (home / "sync.lock").exists()   # worker releases the lock


def test_worker_retries_failed_ids_only_after_24h(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(id="fake2", binary="fake2-bin",
                                                     install={"manager": "brew",
                                                              "cmd": ["brew", "install", "fake2"]})])
    (home / "sync-state.json").write_text(json.dumps({"results": {"fake2": {
        "status": "failed", "reason": "boom", "cmd": "brew install fake2",
        "at": 1000.0, "reported": True}}}))
    calls = []

    def run_install(cmd):
        calls.append(list(cmd))
        return True, "ok"

    cc._sync_worker(home, "polyglot", _sync_clock(1000.0 + 3600), run_install,
                    lambda lin: False)
    assert calls == []                                  # 1 h old: not retried
    cc._sync_worker(home, "polyglot", _sync_clock(1000.0 + 86401), run_install,
                    lambda lin: False)
    assert calls == [["brew", "install", "fake2"]]      # > 24 h: retried once


def test_main_spawns_for_failed_probe_when_extra_pending(tmp_path, monkeypatch):
    """Review Focus 3: a user whose typescript-lsp probe FAILED (cached fresh under 0.5.2)
    must be respawned on the NEXT sync after 0.5.3 — the catalog now has repair steps (extra)
    that never succeeded — not wait out PROBE_INTERVAL."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"},
                       install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    (home / "sync-state.json").write_text(json.dumps({
        "probes": {"fake": {"ok": False, "at": 1000.0}},
        "results": {"fake": {"status": "failed", "reason": "noServer",
                             "cmd": "brew install fake", "at": 1000.0, "reported": True}}}))
    spawned = []
    cc._sync_main_run(home, "polyglot", _sync_clock(2000.0), spawned.append,
                      lambda n: "/fake/" + n, lambda m: None)
    assert len(spawned) == 1             # fresh-but-FAILED probe + pending extra -> due now


def test_main_silent_for_fresh_passing_probe_when_extra_pending(tmp_path, monkeypatch, capsys):
    """Mirror of the failed-probe rule: a FRESH PASSING probe means the linter works, so
    repair steps that never ran (extra_ok unset) must NOT make every session re-verify.
    2026-11-30: typescript-lsp was functional via a non-sync install, the worker's probe
    passed and took the skip path, extra_ok was never written, and SessionStart printed
    'verifying typescript-lsp in the background' on EVERY launch."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(probe={"fixture": "scripts/probe/bad.ts", "expect_code": "2322"},
                       install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    (home / "sync-state.json").write_text(json.dumps(
        {"probes": {"fake": {"ok": True, "at": 1000.0}}, "results": {}}))
    spawned = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(2000.0), spawned.append,
                         lambda n: "/fake/" + n)
    assert rc == 0 and spawned == [] and capsys.readouterr().out == ""
    # after PROBE_INTERVAL a passing probe is still re-verified once (daily cadence kept)
    cc._sync_main(home, "polyglot", _sync_clock(1000.0 + cc.PROBE_INTERVAL + 1),
                  spawned.append, lambda n: "/fake/" + n)
    assert len(spawned) == 1


def test_worker_retries_failed_extra_linter_within_24h(tmp_path, monkeypatch):
    """The worker's 24 h failed-retry guard must NOT suppress the new extra repair steps:
    with extra pending, the installs run even 1 h after the last failure."""
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    (home / "sync-state.json").write_text(json.dumps({"results": {"fake": {
        "status": "failed", "reason": "noServer", "cmd": "brew install fake",
        "at": 1000.0, "reported": True}}}))
    calls = []
    cc._sync_worker(home, "polyglot", _sync_clock(1000.0 + 3600),
                    lambda cmd: (calls.append(list(cmd)), (True, "ok"))[1],
                    lambda lin: False)       # probe still fails — but the repair must RUN
    assert len(calls) == 2               # brew cmd + npm extra both ran despite the 24 h guard
    state = json.loads((home / "sync-state.json").read_text())
    assert state.get("extra_ok", {}).get("fake") is True


def test_worker_keeps_24h_guard_once_extra_succeeded(tmp_path, monkeypatch):
    home = tmp_path / "sync-home"
    home.mkdir()
    lin = _fake_linter(install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "extra": [["npm", "install", "--prefix", "{home}/tsserver",
                                           "typescript@6"]]})
    monkeypatch.setattr(cc, "BUILTIN", [lin])
    (home / "sync-state.json").write_text(json.dumps({
        "extra_ok": {"fake": True},
        "results": {"fake": {"status": "failed", "reason": "probe", "cmd": "x",
                             "at": 1000.0, "reported": True}}}))
    calls = []
    cc._sync_worker(home, "polyglot", _sync_clock(1000.0 + 3600),
                    lambda cmd: (calls.append(list(cmd)), (True, "ok"))[1],
                    lambda lin: False)
    assert calls == []                   # extra already applied: the 24 h guard holds


def test_sync_reports_worker_results_once(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    (home / "sync-state.json").write_text(json.dumps({"results": {
        "fake": {"status": "installed", "reason": "ok", "cmd": "brew install fake",
                 "at": 1.0, "reported": False},
        "bad": {"status": "failed", "reason": "boom", "cmd": "brew install bad",
                "at": 1.0, "reported": False}}}))
    monkeypatch.setattr(cc, "BUILTIN",
                        [_fake_linter(), _fake_linter(id="bad", binary="bad-bin")])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(2000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/" + n)      # all present: no spawn
    msg = json.loads(capsys.readouterr().out.strip())["systemMessage"]
    assert argvs == []
    assert "installed: fake" in msg
    assert "could not install bad: boom — run: brew install bad" in msg
    state = json.loads((home / "sync-state.json").read_text())
    assert state["results"]["fake"]["reported"] is True
    cc._sync_main(home, "polyglot", _sync_clock(3000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/" + n)
    assert capsys.readouterr().out == ""                # reported once, not per session


def test_sync_without_a_package_manager_prints_the_command_once(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: None)              # no binary, no manager
    msg = json.loads(capsys.readouterr().out.strip())["systemMessage"]
    assert argvs == []
    assert "brew install fake" in msg
    cc._sync_main(home, "polyglot", _sync_clock(2000.0), spawn=argvs.append,
                  find_bin=lambda n: None)
    assert capsys.readouterr().out.strip() == ""        # once


# ------------------------------------------- root-free install routes (0.7.1, dependency floor)

ALT_FAKE = {"manager": "brew", "cmd": ["brew", "install", "fake"],
            "alt": [{"manager": "uv", "cmd": ["uv", "tool", "install", "fake-py"]},
                    {"manager": "pixi", "cmd": ["pixi", "global", "install", "fake"]}]}


def _present(*names):
    return lambda n: "/stub/" + n if n in names else None


def test_install_route_keeps_brew_first_when_present(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", _present("brew", "uv", "pixi"))
    assert cc.install_route(_fake_linter(install=ALT_FAKE))["manager"] == "brew"


def test_install_route_no_brew_takes_uv(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", _present("uv", "pixi"))
    lin = _fake_linter(install=ALT_FAKE)
    assert cc.install_route(lin)["manager"] == "uv"
    assert cc.install_cmds(lin) == [["uv", "tool", "install", "fake-py"]]


def test_install_route_no_brew_no_uv_takes_pixi(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", _present("pixi"))
    assert cc.install_cmds(_fake_linter(install=ALT_FAKE)) == [["pixi", "global", "install", "fake"]]


def test_install_route_none_present_names_every_route(monkeypatch):
    monkeypatch.setattr(cc, "find_binary", _present())
    lin = _fake_linter(install=ALT_FAKE)
    assert cc.install_route(lin) is None
    hint = cc.install_hint(lin)
    assert "brew install fake" in hint and "uv tool install fake-py" in hint and "pixi global install fake" in hint


def test_setup_plan_uses_the_root_free_route_without_brew(monkeypatch):
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(install=ALT_FAKE)])
    monkeypatch.setattr(cc, "find_binary", _present("uv"))
    monkeypatch.setattr(cc, "linter_ready", lambda lin, probe_runner=None: False)
    (_, status, detail), = cc.setup_plan("polyglot")
    assert (status, detail) == ("install", "uv tool install fake-py")


def test_setup_plan_cannot_names_all_managers(monkeypatch):
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(install=ALT_FAKE)])
    monkeypatch.setattr(cc, "find_binary", _present())
    monkeypatch.setattr(cc, "linter_ready", lambda lin, probe_runner=None: False)
    (_, status, detail), = cc.setup_plan("polyglot")
    assert status == "cannot" and "brew or uv or pixi" in detail


def test_sync_spawns_via_a_root_free_route_without_brew(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(install=ALT_FAKE)])
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=_present("pixi"))             # no brew, no uv, pixi present
    assert len(argvs) == 1                                # the worker was spawned
    assert "no brew" not in capsys.readouterr().out


def test_sync_notice_names_a_fallback_when_no_route_has_a_manager(tmp_path, monkeypatch, capsys):
    # review 0.7.1 #1: a local entry without "manager" must not print "no  here"
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(install={"cmd": ["npm", "install", "fake"]})])
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda a: None, find_bin=_present())
    msg = json.loads(capsys.readouterr().out.strip())["systemMessage"]
    assert "no a package manager here" in msg and "no  here" not in msg


def test_malformed_alt_routes_degrade_instead_of_crashing(monkeypatch):
    # review 0.7.1 #2: a local linters.local.json may carry any shape under "alt"
    monkeypatch.setattr(cc, "find_binary", _present())
    lin = _fake_linter(install={"manager": "brew", "cmd": ["brew", "install", "fake"],
                                "alt": ["uv tool install fake", {"manager": "pixi"}, {"cmd": "x y"}]})
    assert cc.install_route(lin) is None
    assert cc.install_hint(lin).startswith("brew install fake")
    assert cc.route_managers(lin) == "brew or pixi"


def test_catalog_root_free_routes_exist_where_a_registry_has_the_tool():
    # pinned 2026-12-09 against PyPI / conda-forge (osx-arm64 + linux-64 builds present);
    # rubocop, swiftlint, swiftformat, typescript-lsp, jdtls have none and stay brew-only
    routes = {e["id"]: [r["manager"] for r in e["install"].get("alt", [])]
              for e in cc.BUILTIN + cc.LSP_BINARIES}
    assert routes["ruff"] == ["uv", "pixi"]
    assert routes["shellcheck"] == ["uv", "pixi"]
    for tool in ("biome", "actionlint", "gopls", "rust-analyzer"):
        assert routes[tool] == ["pixi"], tool
    assert routes["pyright"] == ["uv"]
    assert "~/.pixi/bin" in cc.EXTRA_PATH and "~/.local/bin" in cc.EXTRA_PATH


def test_hooks_json_runs_sync_on_session_start():
    hooks = json.loads((SCRIPT.parent.parent / "hooks" / "hooks.json")
                       .read_text(encoding="utf-8"))
    hook_cmds = [h for e in (hooks["hooks"].get("SessionStart") or [])
                 for h in e.get("hooks", [])]
    assert any(h.get("command") == 'sh "${CLAUDE_PLUGIN_ROOT}/bin/cc-door" --hook '
                                    '"${CLAUDE_PLUGIN_ROOT}/bin/check-code.py" sync'
               for h in hook_cmds)
    assert all(h.get("timeout") == 5 for h in hook_cmds)   # the hook must never block


def test_all_hooks_route_through_the_door_wrapper():
    hooks = json.loads((SCRIPT.parent.parent / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    cmds = [h.get("command") for e in hooks["hooks"].values()
            for hh in e for h in hh.get("hooks", [])]
    assert cmds, "no hooks registered"
    for c in cmds:
        assert c.startswith('sh "${CLAUDE_PLUGIN_ROOT}/bin/cc-door" --hook '), c
    assert any(c.endswith('bin/check-code.py" hook') for c in cmds)
    assert any(c.endswith('bin/check-code.py" sync') for c in cmds)


@pytest.mark.skipif(sys.platform != "darwin",
                    reason="the CLT-shim simulation (DEVELOPER_DIR=/nonexistent) is macOS-only; "
                           "on Linux /usr/bin/python3 is a real python and the door finds it")
def test_hook_command_survives_a_no_clt_spawner_path(tmp_path):
    # spawn seam: run the exact SessionStart command under the worst spawner PATH —
    # /usr/bin:/bin with DEVELOPER_DIR=/nonexistent makes /usr/bin/python3 Apple's
    # installer shim, which the door must not execute. Hook mode prints ONE reason on
    # stdout and exits 0, so the session never breaks.
    hooks = json.loads((SCRIPT.parent.parent / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    cmd = next(h["command"] for e in hooks["hooks"]["SessionStart"] for h in e["hooks"])
    cmd = cmd.replace("${CLAUDE_PLUGIN_ROOT}", str(SCRIPT.parent.parent))
    env = {"PATH": "/usr/bin:/bin", "DEVELOPER_DIR": "/nonexistent",
           "HOME": str(tmp_path), "TMPDIR": str(tmp_path)}
    r = subprocess.run(["sh", "-c", cmd], env=env, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert "needs Python" in r.stdout, r.stdout


def test_cc_door_sources_the_uv_library():
    # regression guard: door_need_uv lives in lib/door/door-uv.sh and is NOT defined by
    # door.sh — a wrapper that forgets to source it breaks the private-uv route with
    # "door_need_uv: not found" (caught by the 0.9.0 validator review)
    root = SCRIPT.parent.parent
    wrapper = (root / "bin" / "cc-door").read_text(encoding="utf-8")
    assert "lib/door/door-uv.sh" in wrapper
    r = subprocess.run(["sh", "-c",
                        '. "$1/lib/door/door.sh"; . "$1/lib/door/door-uv.sh"; '
                        'command -v door_need_uv >/dev/null && echo LOADED',
                        "sh", str(root)], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0 and "LOADED" in r.stdout, r.stdout + r.stderr


@pytest.mark.skipif(sys.platform != "darwin",
                    reason="the CLT-shim simulation (DEVELOPER_DIR=/nonexistent) is macOS-only")
def test_cc_door_reuses_a_uv_fetched_python_in_hook_mode(tmp_path):
    # a private uv from an earlier interactive run is rediscovered via `uv python find`
    # (a local lookup, never a download); the hook then runs the entry with that Python
    root = SCRIPT.parent.parent
    fake_home = tmp_path / "door-home"
    uv_dir = fake_home / "uv-0.13.9"
    uv_dir.mkdir(parents=True)
    fake_py = tmp_path / "fake-python"
    fake_py.write_text("#!/bin/sh\necho RAN_WITH_FAKE_PY \"$@\"\n")
    fake_py.chmod(0o755)
    uv = uv_dir / "uv"
    uv.write_text('#!/bin/sh\nif [ "$1" = python ] && [ "$2" = find ]; then '
                  f'printf \'%s\\n\' "{fake_py}"; exit 0; fi\nexit 1\n')
    uv.chmod(0o755)
    entry = tmp_path / "entry.py"
    entry.write_text("print('unused')\n")
    env = {"PATH": "/usr/bin:/bin", "DEVELOPER_DIR": "/nonexistent",
           "HOME": str(tmp_path), "DOOR_HOME": str(fake_home), "TMPDIR": str(tmp_path)}
    r = subprocess.run(["sh", str(root / "bin" / "cc-door"), "--hook", str(entry)],
                       env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0, r.stderr
    assert "RAN_WITH_FAKE_PY" in r.stdout, r.stdout + r.stderr


def test_sync_help_documents_worker_flag_and_unknown_flag_exits_2():
    r = cli("sync", "--help")
    assert r.returncode == 0 and "--worker" in r.stdout
    assert cli("sync", "--bogus").returncode == 2


def test_coverage_notices_mention_the_automatic_install():
    assert "next session start" in cc.COVERAGE_NOTICE_C3
    assert "next session start" in cc.COVERAGE_NOTICE_C4


# ---------------------------------------------------------------- setup CLI (real subprocess)

def test_setup_help_documents_tiers_and_env():
    r = cli("setup", "--help")
    assert r.returncode == 0
    for word in ("basic", "polyglot", "none", "CHECK_CODE_HOME", "--dry-run", "--yes", "--tier"):
        assert word in r.stdout
    assert not Path(os.environ["CHECK_CODE_HOME"]).exists()   # a probe must not write


def test_setup_usage_errors_exit_2():
    assert cli("setup", "--tier", "banana").returncode == 2
    assert cli("setup", "--bogus").returncode == 2


def test_setup_dry_run_via_cli_writes_nothing():
    r = cli("setup", "--tier", "polyglot", "--dry-run")
    assert r.returncode == 0 and "dry run" in r.stdout
    assert not (Path(os.environ["CHECK_CODE_HOME"]) / "config.json").exists()


def test_setup_dry_run_without_a_tier_shows_the_default_plan():
    # a probe with no --tier and no TTY still sees a plan (the polyglot default) and writes nothing
    r = cli("setup", "--dry-run")
    assert r.returncode == 0 and "tier: polyglot" in r.stdout and "dry run" in r.stdout
    assert not (Path(os.environ["CHECK_CODE_HOME"]) / "config.json").exists()


def test_setup_without_tty_requires_a_tier():
    r = subprocess.run([sys.executable, str(SCRIPT), "setup"], capture_output=True, text=True,
                       env=dict(os.environ), input="")
    assert r.returncode == 2 and "tier" in r.stderr.lower()


def test_check_missing_file_clean_error_exit_2():
    """`check` on a path that does not exist must fail CLEANLY: one stderr line naming the
    path, exit 2 (the usage-error code) — never a raw FileNotFoundError traceback whose
    unhandled-exception exit 1 is indistinguishable from "findings found" (P0 2026-11-13,
    probed: a traceback and rc=1). The hook treats a missing file as no-findings by design
    (check_edit's is_file guard, fail-open); the CLI's explicit ask must say so loudly
    instead of crashing."""
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "check", "/nonexistent/definitely-absent.py"],
        capture_output=True, text=True, timeout=30)
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "FileNotFoundError" not in r.stderr, r.stderr
    assert "no such file" in r.stderr.lower(), r.stderr


def test_check_report_interleaves_builtins_and_linters(tmp_path, monkeypatch, capsys):
    """ONE report, ONE order: cmd_check ran two separate loops (builtins, then each linter),
    so a builtin on line 9 always printed before a linter finding on line 3 no matter how
    each half was sorted. The first cut of this test mocked linters_for to [] and only ever
    proved builtins sort among themselves — the review (Gemini 3.8 Flash) called it a false
    green and it was: the halves never interleaved. This test puts a builtin at line 9 and
    a LINTER finding at line 3 and demands 3 prints first."""
    f = tmp_path / "sample.py"
    f.write_text("x = 1\n")
    monkeypatch.setattr(cc, "builtin_findings",
                        lambda path, content, tool, sid: [(9, "B-LATER", "later")])
    monkeypatch.setattr(cc, "linters_for", lambda path, linters: [{"id": "fake", "binary": "fake-bin"}])
    monkeypatch.setattr(cc, "load_linters", lambda: [])
    monkeypatch.setattr(cc, "find_binary", lambda b: "/fake/" + b)
    monkeypatch.setattr(cc, "run_linter", lambda linter, path: [(3, "R-EARLY", "linter found this")])
    rc = cc.cmd_check(argparse.Namespace(file=str(f)))
    out = capsys.readouterr().out
    assert rc == 1
    lines = [ln for ln in out.splitlines() if ":3 " in ln or ":9 " in ln]
    assert [ln.split()[0] for ln in lines] == ["sample.py:3", "sample.py:9"], out


def test_check_directory_is_not_a_file_error(tmp_path):
    """An existing DIRECTORY is not "no such file" — it exists; the message must say what
    is wrong (not a regular file), both exit 2 (review finding 2)."""
    r = subprocess.run([sys.executable, str(SCRIPT), "check", str(tmp_path)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "not a regular file" in r.stderr, r.stderr
    assert "no such file" not in r.stderr, r.stderr


def test_check_broken_symlink_error_names_the_typed_path(tmp_path):
    """resolve() ran BEFORE the existence check, so a dangling symlink's error named the
    nonexistent TARGET the user never typed (review finding 3). The check must run on the
    path as given."""
    target = tmp_path / "gone.py"          # never created
    link = tmp_path / "broken.py"
    link.symlink_to(target)
    r = subprocess.run([sys.executable, str(SCRIPT), "check", str(link)],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "broken.py" in r.stderr, r.stderr


def test_hook_missing_file_is_silent_fail_open(tmp_path):
    """Pins the OTHER side of the hook/CLI split: a hook payload naming a deleted file must
    produce NO output and rc 0 — fail-open. A maintainer unifying the two contracts would
    turn every delete-then-edit into a hook error; this test makes that loud."""
    out, old = io.StringIO(), sys.stdout
    sys.stdout = out
    try:
        code = cc.run_hook(io.StringIO(json.dumps(edit_payload(tmp_path / "deleted.py", "x"))))
    finally:
        sys.stdout = old
    assert code == 0
    assert out.getvalue() == ""


# ------------------------------- 0.5.2: SessionStart stdout must be ONE JSON document

def _assert_single_json_document(out):
    """Claude Code parses a SessionStart hook's whole stdout as ONE JSON value; two
    json.dumps lines are each valid but together fail with 'looks like a JSON object but
    is not valid JSON' (seen on colleagues' fresh installs, 2026-11-25)."""
    text = out.strip()
    assert text, "expected output — an empty capture would pass vacuously"
    return json.loads(text)          # raises JSONDecodeError: Extra data on two lines


def test_sync_pending_report_plus_spawn_prints_one_json_document(tmp_path, monkeypatch, capsys):
    """Second session after a failed install: the pending report AND the re-spawn
    announcement both fire — they must be merged into ONE systemMessage."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter()])
    (home / "sync-state.json").write_text(json.dumps({"results": {"fake": {
        "status": "failed", "reason": "boom", "cmd": "brew install fake", "at": 1,
        "reported": False}}, "manager_notice": False}))
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda argv: None,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    msg = _assert_single_json_document(capsys.readouterr().out)["systemMessage"]
    assert "could not install fake: boom" in msg
    assert "installing fake for your polyglot tier in the background" in msg


def test_sync_manager_notice_plus_spawn_prints_one_json_document(tmp_path, monkeypatch, capsys):
    """Fresh user with brew but no npm: the no-manager notice AND the background install
    announcement both fire on the FIRST session."""
    home = tmp_path / "sync-home"
    home.mkdir()
    brew_lin = _fake_linter()
    npm_lin = _fake_linter(id="npmthing", binary="npm-bin",
                           install={"manager": "npm", "cmd": ["npm", "i", "-g", "npmthing"]})
    monkeypatch.setattr(cc, "BUILTIN", [brew_lin, npm_lin])
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda argv: None,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    msg = _assert_single_json_document(capsys.readouterr().out)["systemMessage"]
    assert "no npm here" in msg and "installing fake" in msg


def test_sync_all_three_messages_print_one_json_document(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [_fake_linter(), _fake_linter(
        id="npmthing", binary="npm-bin",
        install={"manager": "npm", "cmd": ["npm", "i", "-g", "npmthing"]})])
    (home / "sync-state.json").write_text(json.dumps({"results": {"fake": {
        "status": "failed", "reason": "boom", "cmd": "brew install fake", "at": 1,
        "reported": False}}, "manager_notice": False}))
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=lambda argv: None,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None)
    msg = _assert_single_json_document(capsys.readouterr().out)["systemMessage"]
    assert "could not install fake" in msg and "no npm here" in msg and "installing fake" in msg


# ---- 0.6.0: LSP server binaries in sync (enabled plugins' lspServers) ---------------

def _fake_lsp(**over):
    base = {"id": "fake-lsp", "server": "fake-lsp", "binary": "fake-lsp-bin", "tier": "basic",
            "install": {"manager": "brew", "cmd": ["brew", "install", "fake-lsp"]}}
    base.update(over)
    return base


def test_lsp_worker_records_missing_then_installed(tmp_path, monkeypatch):
    """Planted positive: server declared by an enabled plugin, binary absent -> the worker
    installs and records 'installed'; with the binary already present nothing is recorded."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    calls = []

    def run_install(cmd):
        calls.append(list(cmd))
        return True, "ok"

    cc._sync_worker(home, "polyglot", _sync_clock(5000.0), run_install,
                    ready=lambda lin: bool(calls), lsp_commands=["fake-lsp"])
    assert calls == [["brew", "install", "fake-lsp"]]
    state = json.loads((home / "sync-state.json").read_text())
    assert state["results"]["fake-lsp"]["status"] == "installed"
    cc._sync_worker(home, "polyglot", _sync_clock(6000.0), run_install,
                    ready=lambda lin: True, lsp_commands=["fake-lsp"])
    state = json.loads((home / "sync-state.json").read_text())
    assert len(calls) == 1 and state["results"]["fake-lsp"]["status"] == "installed"


def test_lsp_main_spawns_one_worker_naming_the_server(tmp_path, monkeypatch, capsys):
    """Mutation guard: skipping the PATH probe (LSP entry never joins `missing`) leaves
    argvs empty — this test goes red."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: "/fake/brew" if n == "brew" else None,
                       lsp_commands=["fake-lsp"])
    out = capsys.readouterr().out.strip()
    assert rc == 0 and len(argvs) == 1 and argvs[0][-2:] == ["sync", "--worker"]
    assert "fake-lsp" in json.loads(out)["systemMessage"]


def test_lsp_disabled_plugin_triggers_nothing(tmp_path, monkeypatch, capsys):
    """Only ENABLED LSP plugins count: no declared server -> no spawn, no worker results."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: None, lsp_commands=[])
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""
    cc._sync_worker(home, "polyglot", _sync_clock(1000.0), lambda c: (True, "ok"),
                    lambda lin: False, lsp_commands=[])
    state_file = home / "sync-state.json"
    assert not state_file.exists() or \
        "fake-lsp" not in json.loads(state_file.read_text()).get("results", {})


def test_lsp_unknown_server_gets_one_notice_line(tmp_path, monkeypatch):
    """A server command with no catalog recipe gets ONE notice line, never a guess."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    said = []
    for t in (1000.0, 2000.0):
        cc._sync_main_run(home, "polyglot", _sync_clock(t), spawn=lambda a: None,
                          find_bin=lambda n: "/fake/" + n, say=said.append,
                          lsp_commands=["mystery-lsp"])
    notices = [m for m in said if "mystery-lsp" in m]
    assert len(notices) == 1 and "no auto-install recipe" in notices[0]


def test_lsp_tier_none_opt_out_unchanged(tmp_path, monkeypatch, capsys):
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    argvs = []
    rc = cc._sync_main(home, "none", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: None, lsp_commands=["fake-lsp"])
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""


def _write_registry(claude, plugins):
    reg = claude / "plugins" / "installed_plugins.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"version": 1, "plugins": plugins}))


def test_enabled_lsp_server_commands_reads_registry_and_skips_disabled(tmp_path):
    claude = tmp_path / "claude"
    root = claude / "plugins" / "cache" / "jdtls-lsp" / "1.0.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"lspServers": {"jdtls": {"command": "jdtls"},
                        "ts": {"command": ["typescript-language-server", "--stdio"]}}}))
    _write_registry(claude, {
        "jdtls-lsp@official": [{"installPath": str(root)}],
        "off-lsp@official": [{"installPath": str(claude / "nowhere")}],
    })
    (claude / ".claude.json").write_text(json.dumps(
        {"disabledPlugins": {"off-lsp@official": True}}))
    assert cc.enabled_lsp_server_commands(claude) == ["jdtls", "typescript-language-server"]


def test_enabled_lsp_server_commands_falls_back_to_marketplace_source(tmp_path):
    """A cache copy without a manifest (jdtls-lsp ships only LICENSE/README) still yields
    its servers via the marketplace source of the same plugin."""
    claude = tmp_path / "claude"
    _write_registry(claude, {"gopls-lsp@official": [{"installPath": str(claude / "nowhere")}]})
    mk = claude / "plugins" / "marketplaces" / "official" / "plugins" / "gopls-lsp" / ".claude-plugin"
    mk.mkdir(parents=True)
    (mk / "plugin.json").write_text(json.dumps({"lspServers": {"gopls": {"command": "gopls"}}}))
    assert cc.enabled_lsp_server_commands(claude) == ["gopls"]


def test_enabled_lsp_server_commands_fails_open(tmp_path):
    assert cc.enabled_lsp_server_commands(tmp_path / "missing") == []


def test_lsp_binary_present_spawns_nothing(tmp_path, monkeypatch, capsys):
    """Companion to the spawn test: binary ON PATH -> no worker, no message. Mutation
    (drop the find_bin filter for LSP entries in `missing`) spawns here -> RED."""
    home = tmp_path / "sync-home"
    home.mkdir()
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp()])
    argvs = []
    rc = cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                       find_bin=lambda n: "/fake/" + n, lsp_commands=["fake-lsp"])
    assert rc == 0 and argvs == [] and capsys.readouterr().out == ""


def test_lsp_discovery_end_to_end_disabled_plugin_excluded(tmp_path, monkeypatch, capsys):
    """Discovery drives sync: an enabled plugin's server spawns a worker naming it; a
    disabled plugin's server never appears."""
    home = tmp_path / "sync-home"
    home.mkdir()
    claude = tmp_path / "claude"
    root = claude / "plugins" / "cache" / "fake-lsp" / "1.0.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"lspServers": {"fake-lsp": {"command": "fake-lsp-bin"}}}))
    _write_registry(claude, {
        "fake-lsp@official": [{"installPath": str(root)}],
        "off-lsp@official": [{"installPath": str(claude / "nowhere")}],
    })
    (claude / ".claude.json").write_text(json.dumps(
        {"disabledPlugins": {"off-lsp@official": True}}))
    monkeypatch.setattr(cc, "BUILTIN", [])
    monkeypatch.setattr(cc, "LSP_BINARIES", [_fake_lsp(server="fake-lsp-bin")])
    cmds = cc.enabled_lsp_server_commands(claude)
    assert cmds == ["fake-lsp-bin"]
    argvs = []
    cc._sync_main(home, "polyglot", _sync_clock(1000.0), spawn=argvs.append,
                  find_bin=lambda n: "/fake/brew" if n == "brew" else None,
                  lsp_commands=cmds)
    out = capsys.readouterr().out
    assert len(argvs) == 1 and "fake-lsp" in json.loads(out)["systemMessage"]


def test_lsp_registry_list_shape_and_string_shorthand(tmp_path):
    """Hardening: a list-shaped plugins registry and a string lspServers shorthand are
    both tolerated instead of silently failing open to []."""
    claude = tmp_path / "claude"
    root = claude / "plugins" / "cache" / "x" / "1.0.0"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps(
        {"lspServers": {"jdtls": "jdtls"}}))     # string shorthand, not a dict
    reg = claude / "plugins" / "installed_plugins.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"version": 1, "plugins": [
        {"id": "jdtls-lsp@official", "installPath": str(root)}]}))
    assert cc.enabled_lsp_server_commands(claude) == ["jdtls"]
