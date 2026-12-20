"""Tests for the company-info hygiene scanner (scripts/check_hygiene.py).

Note: any email that should be *flagged* is built by concatenation so the literal
never appears in this file — otherwise the CI tree-scan would flag the test itself.
"""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "check_hygiene.py"

_spec = importlib.util.spec_from_file_location("check_hygiene", SCRIPT)
hygiene = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hygiene)

# A flagged email, assembled so no full address is a literal in this source.
BAD_EMAIL = "leak" + "@" + "evil" + "corp.io"


def _exact(*terms):
    return [re.compile(t, re.IGNORECASE) for t in terms]


# --- email_is_flagged ---
def test_placeholder_email_is_safe():
    assert hygiene.email_is_flagged("dev@example.com") is False
    assert hygiene.email_is_flagged("a.b@sub.example.org") is False


def test_coauthor_and_project_domains_safe():
    assert hygiene.email_is_flagged("noreply@anthropic.com") is False
    assert hygiene.email_is_flagged("x@users.noreply.github.com") is False
    assert hygiene.email_is_flagged("hi@valor.yihanzhu.com") is False


def test_foreign_email_is_flagged():
    assert hygiene.email_is_flagged(BAD_EMAIL) is True


# --- scan_line ---
def test_scan_line_flags_denylist_term():
    hits = hygiene.scan_line("working on ACME-123 today", _exact(r"\bACME-\d+"))
    assert hits and hits[0][0] == "denylist"


def test_scan_line_flags_foreign_email():
    hits = hygiene.scan_line(f"ping {BAD_EMAIL} about it", [])
    assert hits and hits[0][0] == "non-placeholder-email"


def test_scan_line_clean_line_passes():
    assert hygiene.scan_line("a normal line with dev@example.com", _exact(r"\bACME-\d+")) == []


def test_ignore_marker_suppresses():
    line = "ACME-123 is fine here  # hygiene:ignore"
    assert hygiene.scan_line(line, _exact(r"\bACME-\d+")) == []


# --- redact (CI output never echoes the term) ---
def test_redact_masks_middle():
    assert hygiene.redact("secret") == "s****t"
    assert hygiene.redact("ab") == "**"


# --- end-to-end CLI (msg mode) ---
def _run_msg(tmp_path, text, denylist_env=None):
    msg = tmp_path / "COMMIT_EDITMSG"
    msg.write_text(text)
    env = {**os.environ}
    env.pop("HYGIENE_DENYLIST", None)
    if denylist_env:
        env["HYGIENE_DENYLIST"] = denylist_env
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "msg",
         "--commit-msg-file", str(msg), "--denylist", "/nonexistent"],
        capture_output=True, text=True, env=env,
    )


def test_cli_clean_message_passes(tmp_path):
    r = _run_msg(tmp_path, "fix: tidy up the parser\n")
    assert r.returncode == 0, r.stderr


def test_cli_blocks_denylisted_term(tmp_path):
    r = _run_msg(tmp_path, "fix ACME-123 leak\n", denylist_env=r"\bACME-\d+")
    assert r.returncode == 1
    assert "BLOCKED" in r.stderr


def test_cli_blocks_foreign_email(tmp_path):
    r = _run_msg(tmp_path, f"contact {BAD_EMAIL}\n")
    assert r.returncode == 1


def test_cli_comment_lines_ignored(tmp_path):
    # Lines starting with '#' are git scissors/comments — not part of the message.
    r = _run_msg(tmp_path, "real subject\n# ACME-123 in a comment\n", denylist_env=r"\bACME-\d+")
    assert r.returncode == 0, r.stderr


def test_env_comment_with_commas_does_not_spawn_patterns(tmp_path):
    # Regression: a denylist *comment* line containing commas must not have its
    # fragments parsed as live patterns (env is split on newlines, not commas).
    env = "# org, git-ignored, names\n" + r"\bACME-\d+"
    r = _run_msg(tmp_path, "this line says git-ignored and names\n", denylist_env=env)
    assert r.returncode == 0, r.stderr  # 'git-ignored'/'names' must NOT be flagged


# --- text mode (PR title/body scanning) ---
def _run_text(tmp_path, text, denylist_env, redact=False):
    f = tmp_path / "pr_meta.txt"
    f.write_text(text)
    env = {**os.environ, "HYGIENE_DENYLIST": denylist_env}
    args = [sys.executable, str(SCRIPT), "--mode", "text",
            "--input-file", str(f), "--denylist", "/nonexistent"]
    if redact:
        args.append("--redact")
    return subprocess.run(args, capture_output=True, text=True, env=env)


def test_text_mode_does_not_skip_hash_lines(tmp_path):
    # PR descriptions use markdown headings ('#') — those must still be scanned
    # (unlike git commit-message comments).
    r = _run_text(tmp_path, "# Heading with ACME-9\nbody\n", r"\bACME-\d+")
    assert r.returncode == 1


def test_text_mode_redacts_matches(tmp_path):
    r = _run_text(tmp_path, "title mentions ACME-9\n", r"ACME-\d+", redact=True)
    assert r.returncode == 1
    assert "ACME-9" not in r.stderr  # the term is never echoed in redacted output


def test_text_mode_requires_input_file():
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "text", "--denylist", "/nonexistent"],
        capture_output=True, text=True,
        env={**os.environ, "HYGIENE_DENYLIST": ""},
    )
    assert r.returncode == 2  # usage error


# --- tracked paths are scanned too ---
def _repo_with_path(tmp_path, name):
    def git(*a):
        subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / name).write_text("clean body\n")
    git("add", "-A")


def _run_in(tmp_path, mode):
    env = {**os.environ, "HYGIENE_DENYLIST": r"\bacmeterm\b"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", mode, "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )


def test_banned_word_in_a_tracked_path_is_blocked_in_every_scan_mode(tmp_path):
    _repo_with_path(tmp_path, ".acmeterm/notes.md")
    for mode in ("ci", "staged", "tree"):
        r = _run_in(tmp_path, mode)
        assert r.returncode == 1, (mode, r.stderr)
        assert "path:denylist" in r.stderr


def test_clean_paths_pass(tmp_path):
    _repo_with_path(tmp_path, "docs/notes.md")
    for mode in ("ci", "staged", "tree"):
        assert _run_in(tmp_path, mode).returncode == 0, mode


def test_ci_mode_redacts_the_banned_path(tmp_path):
    _repo_with_path(tmp_path, "acmeterm.md")
    r = _run_in(tmp_path, "ci")
    assert r.returncode == 1
    assert "acmeterm" not in r.stderr
    assert "<tracked path>" in r.stderr


def test_every_finding_from_a_matching_path_hides_the_path(tmp_path):
    _repo_with_path(tmp_path, "acmeterm.md")
    (tmp_path / "acmeterm.md").write_text("mentions acmeterm inside\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    r = _run_in(tmp_path, "ci")
    assert r.returncode == 1 and "acmeterm" not in r.stderr
    assert r.stderr.count("<tracked path>") >= 2


def test_ignore_marker_in_a_path_does_not_hide_a_path_finding(tmp_path):
    _repo_with_path(tmp_path, "hygiene:ignore-acmeterm/x.md")
    assert _run_in(tmp_path, "tree").returncode == 1


def test_path_with_spaces_and_non_ascii_is_scanned_exactly(tmp_path):
    # The only match is in the body, so the scanner must open the exact path.
    name = "dir one/caf\u00e9 file.md"
    _repo_with_path(tmp_path, name)
    (tmp_path / name).write_text("mentions acmeterm inside\n")
    r = _run_in(tmp_path, "tree")
    assert r.returncode == 1 and f"{name}:1" in r.stderr


def test_staged_redaction_hides_a_matched_path_with_spaces(tmp_path):
    name = "my acmeterm dir/f.md"
    _repo_with_path(tmp_path, name)
    (tmp_path / name).write_text("mentions acmeterm inside\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    env = {**os.environ, "HYGIENE_DENYLIST": r"\bacmeterm\b"}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "staged", "--redact", "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert r.returncode == 1 and "acmeterm" not in r.stderr


def test_staged_diff_failure_is_a_setup_error(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "diff.algorithm",
           "GIT_CONFIG_VALUE_0": "bogus"}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "staged", "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert r.returncode == 2 and "OK" not in r.stdout


def test_missing_git_is_a_setup_error(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    env = {**os.environ, "PATH": str(tmp_path / "empty")}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "ci", "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert r.returncode == 2


def test_git_failure_is_a_setup_error_not_a_pass(tmp_path):
    env = {**os.environ, "HYGIENE_DENYLIST": r"\bacmeterm\b", "GIT_DIR": str(tmp_path / "nope")}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "ci", "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert r.returncode == 2 and "OK" not in r.stdout


def test_denylist_exemption_is_the_exact_file_only(tmp_path):
    _repo_with_path(tmp_path, ".hygiene/denylist.local-acmeterm")
    assert _run_in(tmp_path, "tree").returncode == 1


def test_invalid_denylist_entry_is_not_echoed(tmp_path):
    env = {**os.environ, "HYGIENE_DENYLIST": "(?P=secretterm)"}
    _repo_with_path(tmp_path, "a.md")
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", "ci", "--denylist", str(tmp_path / "none")],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )
    assert "secretterm" not in r.stderr
    assert "invalid denylist pattern" in r.stderr


# --- fail closed (C11) ---
def _run_env(tmp_path, mode, env_extra, args=()):
    env = {**os.environ, **env_extra}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--mode", mode, "--denylist", str(tmp_path / "none"), *args],
        cwd=tmp_path, capture_output=True, text=True, env=env,
    )


def test_an_invalid_denylist_pattern_fails_in_every_mode_without_echoing_it(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    (tmp_path / "t.txt").write_text("x\n")
    for mode, args in (("ci", ()), ("tree", ()), ("staged", ()), ("text", ("--input-file", "t.txt")),
                       ("msg", ("--commit-msg-file", "t.txt"))):
        r = _run_env(tmp_path, mode, {"HYGIENE_DENYLIST": "good\nsecret(term\n"}, args)
        assert r.returncode == 2, (mode, r.stdout, r.stderr)
        assert "secret" not in r.stderr and "entry 2" in r.stderr
        assert "OK" not in r.stdout


def test_an_unreadable_tracked_file_fails_the_scan(tmp_path):
    _repo_with_path(tmp_path, "locked.md")
    f = tmp_path / "locked.md"
    f.chmod(0o000)
    try:
        if os.access(f, os.R_OK):
            import pytest
            pytest.skip("running as a user that ignores file permissions")
        r = _run_env(tmp_path, "tree", {"HYGIENE_DENYLIST": r"\bacmeterm\b"})
    finally:
        f.chmod(0o644)
    assert r.returncode == 2 and "scan incomplete" in r.stderr


def test_a_file_deleted_from_the_working_tree_is_not_an_error(tmp_path):
    _repo_with_path(tmp_path, "gone.md")
    (tmp_path / "gone.md").unlink()
    assert _run_env(tmp_path, "tree", {"HYGIENE_DENYLIST": r"\bacmeterm\b"}).returncode == 0


def test_a_non_ascii_tracked_name_with_a_banned_term_is_flagged(tmp_path):
    _repo_with_path(tmp_path, "né.txt")
    (tmp_path / "né.txt").write_text("mentions acmeterm\n")
    r = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": r"\bacmeterm\b"})
    assert r.returncode == 1


def test_a_failed_git_listing_is_not_a_pass(tmp_path):
    r = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": r"\bacmeterm\b", "GIT_DIR": str(tmp_path / "nope")})
    assert r.returncode == 2 and "OK" not in r.stdout


# --- workflows (C3 code part) ---
def _workflow(name):
    return (REPO / ".github" / "workflows" / name).read_text()


def _job_block(workflow, job):
    text = _workflow(workflow)
    block = text.split(f"\n  {job}:", 1)[1]
    return re.split(r"\n  [a-z-]+:\n", block, maxsplit=1)[0]


def _code_lines(block):
    return "\n".join(ln for ln in block.splitlines() if not ln.lstrip().startswith("#"))


def test_hygiene_pr_rescans_when_the_title_or_body_is_edited():
    assert "types: [opened, synchronize, reopened, edited]" in _code_lines(_workflow("hygiene-pr.yml"))


def test_hygiene_pr_reads_the_text_from_the_event_file_not_from_env():
    code = _code_lines(_job_block("hygiene-pr.yml", "hygiene-pr"))
    assert "GITHUB_EVENT_PATH" in code
    assert "github.event.pull_request.title" not in code and "github.event.pull_request.body" not in code


def test_main_pushes_scan_the_new_head_commit_message():
    code = _code_lines(_job_block("tests.yml", "hygiene"))
    step = code.split("- name: Scan the newest main commit message for company info", 1)[1]
    assert "if: github.event_name == 'push' && github.ref == 'refs/heads/main'" in step
    assert "git log -1 --format=%B > head_msg.txt" in step
    assert "--mode text --input-file head_msg.txt --redact" in step


def test_workflow_comments_do_not_claim_checks_that_do_not_exist():
    assert not re.search(r"file/commit\s+#?\s*scans", _workflow("hygiene-pr.yml"))
    assert "commit scans" not in _workflow("hygiene-pr.yml")


def test_a_symlink_target_with_a_banned_term_is_flagged(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    (tmp_path / "link").symlink_to("somewhere/acmeterm/missing")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    r = _run_env(tmp_path, "tree", {"HYGIENE_DENYLIST": r"\bacmeterm\b"})
    assert r.returncode == 1


def test_a_pathological_pattern_is_reported_by_entry_number(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    r = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": "a{99999999999}"})
    assert r.returncode == 2 and "Traceback" not in r.stderr and "entry 1" in r.stderr


# --- --require-denylist (C4) ---
def test_require_denylist_fails_when_no_term_is_active(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    for mode, args in (("ci", ()), ("tree", ()), ("text", ("--input-file", "t.txt"))):
        (tmp_path / "t.txt").write_text("clean\n")
        r = _run_env(tmp_path, mode, {"HYGIENE_DENYLIST": ""}, ("--require-denylist", *args))
        assert r.returncode == 2 and "Failing on purpose" in r.stderr and "OK" not in r.stdout, mode


def test_require_denylist_passes_a_clean_run_with_terms_and_still_flags_leaks(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    ok = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": r"\bacmeterm\b"}, ("--require-denylist",))
    assert ok.returncode == 0 and "1 denylist pattern" in ok.stdout
    (tmp_path / "a.md").write_text("mentions acmeterm\n")
    bad = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": r"\bacmeterm\b"}, ("--require-denylist",))
    assert bad.returncode == 1


def test_comment_only_denylist_counts_as_empty(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    r = _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": "# just a comment\n\n"}, ("--require-denylist",))
    assert r.returncode == 2


def test_without_the_flag_behaviour_is_unchanged(tmp_path):
    _repo_with_path(tmp_path, "a.md")
    assert _run_env(tmp_path, "ci", {"HYGIENE_DENYLIST": ""}).returncode == 0  # local hooks still work


def test_every_ci_scan_requires_the_denylist():
    for wf, needle in (("tests.yml", "--mode ci"), ("tests.yml", "--mode text --input-file head_msg.txt"),
                       ("hygiene-pr.yml", "--mode text --input-file pr_meta.txt")):
        text = _workflow(wf)
        line = next(ln for ln in text.splitlines() if needle in ln and "check_hygiene.py" in ln)
        assert "--require-denylist" in line, (wf, needle)
