"""End-to-end tests for install.sh: the real script, run with HOME set to a
temp dir, per target. Covers the generated wrappers (D6), missing-marker safety
(D15), customised-framework drift (V9) and the printed update command (D12).
`--clone` is deliberately not exercised (it needs the network)."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
TARGETS = ["claude-code", "codex", "cursor"]
MARK_S = "# --- BEGIN VALOR ---"
MARK_E = "# --- END VALOR ---"


def sh(args, home, script=INSTALL, cwd=None, umask=None):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    cmd = ["bash", str(script), *args]
    if umask:
        cmd = ["bash", "-c", f'umask {umask}; exec "$@"', "sh", *cmd]
    return subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, text=True)


def command_map():
    text = INSTALL.read_text()
    block = text[text.index("COMMAND_MAP=("):]
    block = block[: block.index("\n)")]
    return [m.split(":", 3) for m in re.findall(r'^\s*"([^"]+)"', block, re.M)]


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    return h


@pytest.fixture
def repo_copy(tmp_path):
    """A copy of the repo (no .git) whose rule file can be edited."""
    dst = tmp_path / "repo"
    shutil.copytree(REPO, dst, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"))
    return dst


# --- V6: install, check, re-install, installed CLI, state ---------------------
@pytest.mark.parametrize("target", TARGETS)
def test_install_check_reinstall_and_cli_work_per_target(home, target):
    r = sh(["--target", target], home)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Drift detected" not in r.stdout
    assert sh(["--target", target, "--check"], home).returncode == 0
    rule = {"claude-code": ".claude/CLAUDE.md", "codex": ".codex/AGENTS.md", "cursor": ".cursor/rules/valor-agent.mdc"}[target]
    before = (home / rule).read_bytes()
    assert sh(["--target", target], home).returncode == 0  # re-install is idempotent
    assert (home / rule).read_bytes() == before
    assert sh(["--target", target, "--check"], home).returncode == 0
    cli = subprocess.run(
        ["python3", str(home / ".valor" / "evidence_cli.py"), "--help"],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        capture_output=True, text=True,
    )
    assert cli.returncode == 0, cli.stderr
    state = json.loads((home / ".valor" / "state.json").read_text())
    assert state["installed_version"] == (REPO / "VERSION").read_text().strip()


def test_install_all_targets_then_check(home):
    assert sh([], home).returncode == 0
    assert sh(["--check"], home).returncode == 0
    assert (home / ".valor" / "installed_targets").read_text().split() == sorted(TARGETS)


# --- D6: wrappers come from COMMAND_MAP ---------------------------------------
def test_command_map_stems_equal_command_files():
    stems = {row[0] for row in command_map()}
    assert stems == {p.stem for p in (REPO / "commands").glob("*.md")}
    assert len(command_map()) >= 11


@pytest.mark.parametrize("target,tdir", [("codex", ".codex"), ("cursor", ".cursor")])
def test_rule_command_refs_become_skill_paths_and_are_not_rewritten(repo_copy, home, target, tdir):
    rule = repo_copy / "rules" / "valor-agent.md"
    refs = "\n".join(f"Use the `/{cc}` command now, or run /{cc} directly." for _, cc, _, _ in command_map())
    rule.write_text(rule.read_text() + "\n" + refs + "\n")
    r = sh(["--target", target], home, script=repo_copy / "install.sh")
    assert r.returncode == 0, r.stdout + r.stderr
    rule_out = (home / tdir / ("AGENTS.md" if target == "codex" else "rules/valor-agent.mdc")).read_text()
    names = {row[2] for row in command_map()}
    for _, cc, skill, _ in command_map():
        assert f"`~/{tdir}/skills/{skill}/SKILL.md`" in rule_out, cc
        assert f"run {skill} skill directly" in rule_out, cc
    assert not re.search(r"(?<!skills)/valor-[a-z-]+", rule_out)  # only skill paths keep a slash
    for path in re.findall(r"skills/([a-z0-9-]+)/SKILL\.md", rule_out):
        assert path in names, path
    for name in names:
        assert (home / tdir / "skills" / name / "SKILL.md").is_file()


# --- D15: never delete past a missing END marker -------------------------------
@pytest.mark.parametrize("target,rel", [("claude-code", ".claude/CLAUDE.md"), ("codex", ".codex/AGENTS.md")])
def test_lone_begin_marker_leaves_the_users_file_untouched(home, target, rel):
    f = home / rel
    f.parent.mkdir(parents=True)
    original = f"my own first rule\n{MARK_S}\nthe owner's later line\nanother line of theirs\n"
    f.write_text(original)
    r = sh(["--target", target], home)
    assert r.returncode != 0
    assert f.read_text() == original
    assert "no '# --- END VALOR ---'" in (r.stderr + r.stdout)


@pytest.mark.parametrize("target,rel", [("claude-code", ".claude/CLAUDE.md"), ("codex", ".codex/AGENTS.md")])
def test_a_complete_block_is_replaced_and_user_lines_survive(home, target, rel):
    f = home / rel
    f.parent.mkdir(parents=True)
    f.write_text(f"before\n{MARK_S}\nstale\n{MARK_E}\nafter\n")
    assert sh(["--target", target], home).returncode == 0
    text = f.read_text()
    assert "stale" not in text and "before" in text and "after" in text
    assert text.count(MARK_S) == 1 and text.count(MARK_E) == 1


# --- V9: a customised career framework is not drift ---------------------------
def test_customised_framework_is_not_reported_as_drift(home):
    assert sh(["--target", "codex"], home).returncode == 0
    fw = home / ".valor" / "career_framework.md"
    fw.write_text(fw.read_text() + "\nMy own competency notes.\n")
    r = sh(["--target", "codex", "--check"], home)
    assert r.returncode == 0, r.stdout
    assert "[DRIFT]" not in r.stdout
    again = sh(["--target", "codex"], home)
    assert again.returncode == 0
    assert "Drift detected" not in again.stdout
    assert "My own competency notes." in fw.read_text()
    fw.unlink()
    assert sh(["--target", "codex", "--check"], home).returncode != 0  # missing is still drift


# --- D12 + --upgrade against a local origin -----------------------------------
@pytest.fixture
def upgrade_checkout(tmp_path):
    def git(*a, cwd=tmp_path):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                       env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})

    seed = tmp_path / "seed"
    shutil.copytree(REPO, seed, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"))
    git("init", "-q", "-b", "main", cwd=seed)
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "seed", cwd=seed)
    origin = tmp_path / "origin.git"
    git("clone", "-q", "--bare", str(seed), str(origin))
    git("tag", "v99.0.0", "main", cwd=origin)
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work))
    return work


@pytest.mark.parametrize("flags,expected", [
    (["--target", "codex"], "install.sh --target codex"),
    (["--upgrade-first", "--target", "codex"], "install.sh --target codex"),
    ([], "install.sh"),
])
def test_upgrade_notice_keeps_the_chosen_target(upgrade_checkout, home, flags, expected):
    flags = [f for f in flags if f != "--upgrade-first"] if "--upgrade-first" not in flags else flags
    args = ["--upgrade", *flags[1:]] if flags[:1] == ["--upgrade-first"] else [*flags, "--upgrade"]
    r = sh(args, home, script=upgrade_checkout / "install.sh")
    assert r.returncode == 0, r.stderr
    assert "v99.0.0" in r.stdout
    update_line = next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("Update:"))
    assert expected in update_line
    if flags:
        assert update_line.count("--target") == 1
        assert "install.sh install.sh" not in update_line
    else:
        assert "--target" not in update_line


def test_upgrade_notice_uses_the_recorded_single_host(upgrade_checkout, home):
    assert sh(["--target", "cursor"], home, script=upgrade_checkout / "install.sh").returncode == 0
    r = sh(["--upgrade"], home, script=upgrade_checkout / "install.sh")
    line = next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("Update:"))
    assert "--target cursor" in line and "claude-code" not in line and "codex" not in line


def test_upgrade_notice_for_two_recorded_hosts_runs_each(upgrade_checkout, home):
    for t in ("claude-code", "codex"):
        assert sh(["--target", t], home, script=upgrade_checkout / "install.sh").returncode == 0
    line = next(ln for ln in sh(["--upgrade"], home, script=upgrade_checkout / "install.sh").stdout.splitlines()
                if ln.strip().startswith("Update:"))
    assert "--target claude-code" in line and "--target codex" in line and "cursor" not in line


# --- D15 edge cases found in review -------------------------------------------
RULE_FILES = [("claude-code", ".claude/CLAUDE.md"), ("codex", ".codex/AGENTS.md")]


def _seed(home, rel, content):
    f = home / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(content if isinstance(content, bytes) else content.encode())
    return f


@pytest.mark.parametrize("target,rel", RULE_FILES)
@pytest.mark.parametrize("content", [
    f"user rule\n{MARK_S}\nuser later\n{MARK_S}\ngenerated\n{MARK_E}\n",  # BEGIN, BEGIN, END
    f"{MARK_S}\nold\n{MARK_E}\nmine\n{MARK_S}\ntheirs, no end\n",         # good block, then a lone BEGIN
])
def test_malformed_markers_stop_the_install_and_leave_the_file_byte_identical(home, target, rel, content):
    f = _seed(home, rel, content)
    r = sh(["--target", target], home)
    assert r.returncode != 0
    assert f.read_text() == content


@pytest.mark.parametrize("target,rel", RULE_FILES)
@pytest.mark.parametrize("content", [
    f"Example: {MARK_S} then my-rule-one then {MARK_E}\nmy-rule-two\n",     # markers inside prose
    f"    {MARK_S}\n    my-rule-one\n    {MARK_E}\nmy-rule-two\n",          # indented Markdown example
])
def test_markers_that_are_not_whole_lines_are_the_users_text(home, target, rel, content):
    f = _seed(home, rel, content)
    assert sh(["--target", target], home).returncode == 0
    text = f.read_text()
    assert text.startswith(content)
    assert text.count("my-rule-one") == 1 and text.count("my-rule-two") == 1
    assert sh(["--target", target, "--check"], home).returncode == 0
    assert sh(["--target", target], home).returncode == 0
    assert f.read_text() == text


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_two_complete_blocks_are_both_replaced(home, target, rel):
    f = _seed(home, rel, f"alpha-line\n{MARK_S}\nold1\n{MARK_E}\nbeta-line\n{MARK_S}\nold2\n{MARK_E}\ngamma-line\n")
    assert sh(["--target", target], home).returncode == 0
    t = f.read_text()
    assert "old1" not in t and "old2" not in t
    assert t.count(MARK_S) == 1 and t.count(MARK_E) == 1
    assert all(x in t for x in ("alpha-line", "beta-line", "gamma-line"))


def test_crlf_and_no_trailing_newline_survive_and_reinstall_is_stable(home):
    f = _seed(home, ".codex/AGENTS.md", f"mine\r\n{MARK_S}\r\nstale-body\r\n{MARK_E}\r\nlast line no newline")
    assert sh(["--target", "codex"], home).returncode == 0
    first = f.read_bytes()
    t = first.decode()
    assert "mine\r\n" in t and "last line no newline" in t and "stale-body" not in t
    assert sh(["--target", "codex"], home).returncode == 0
    assert f.read_bytes() == first


def test_a_file_without_a_final_newline_gets_one_separator_only(home):
    f = _seed(home, ".claude/CLAUDE.md", "mine")
    assert sh(["--target", "claude-code"], home).returncode == 0
    first = f.read_bytes()
    assert first.startswith(b"mine\n\n" + MARK_S.encode())
    assert sh(["--target", "claude-code"], home).returncode == 0
    assert f.read_bytes() == first


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_a_symlinked_rule_file_stays_a_symlink_and_keeps_its_mode(home, tmp_path, target, rel):
    real = tmp_path / "dotfiles" / "rules.md"
    real.parent.mkdir()
    real.write_text("my-rule\n")
    real.chmod(0o644)
    link = home / rel
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    assert sh(["--target", target], home).returncode == 0
    assert link.is_symlink()
    assert "my-rule" in real.read_text() and MARK_S in real.read_text()
    assert (real.stat().st_mode & 0o777) == 0o644
    assert sh(["--target", target], home).returncode == 0  # rewrites the existing block
    assert link.is_symlink()
    assert real.read_text().count(MARK_S) == 1 and "my-rule" in real.read_text()
    assert (real.stat().st_mode & 0o777) == 0o644


def test_target_all_with_a_malformed_file_installs_nothing(home):
    original = f"mine\n{MARK_S}\nno end\n"
    f = _seed(home, ".codex/AGENTS.md", original)
    r = sh([], home)
    assert r.returncode != 0
    assert f.read_text() == original
    assert not (home / ".valor").exists() and not (home / ".claude").exists()


def test_installed_targets_registry_survives_odd_content(home):
    (home / ".valor").mkdir()
    (home / ".valor" / "installed_targets").write_bytes(b"codex\n\xff\n")
    assert sh(["--target", "cursor"], home).returncode == 0
    assert (home / ".valor" / "installed_targets").read_text().split() == ["codex", "cursor"]
    (home / ".valor" / "installed_targets").write_text("claude-code")  # no final newline
    assert sh(["--target", "cursor"], home).returncode == 0
    assert (home / ".valor" / "installed_targets").read_text().split() == ["claude-code", "cursor"]


def test_upgrade_never_prints_an_unknown_target(upgrade_checkout, home):
    for args in (["--upgrade", "--target", "oops"], ["--target", "oops", "--upgrade"]):
        r = sh(args, home, script=upgrade_checkout / "install.sh")
        assert r.returncode == 1 and "Unknown target: oops" in r.stdout
        assert "Update:" not in r.stdout


def test_update_command_survives_a_shell_roundtrip_with_dollar_signs(upgrade_checkout, home, tmp_path):
    odd = tmp_path / "odd $HOME dir"
    shutil.copytree(upgrade_checkout, odd)
    r = sh(["--upgrade"], home, script=odd / "install.sh")
    line = next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("Update:"))
    cmd = line.split("Update:", 1)[1].strip().split("&& ")[-1]
    echoed = subprocess.run(["bash", "-c", "set -- " + cmd.replace("bash ", "", 1) + '; printf %s "$1"'],
                            capture_output=True, text=True, env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"})
    assert echoed.stdout == str(odd / "install.sh")


def test_a_stale_second_block_is_reported_as_drift(home):
    assert sh(["--target", "codex"], home).returncode == 0
    f = home / ".codex" / "AGENTS.md"
    f.write_text(f.read_text() + f"\n{MARK_S}\nstale extra block\n{MARK_E}\n")
    r = sh(["--target", "codex", "--check"], home)
    assert r.returncode != 0 and "[DRIFT]" in r.stdout


def test_a_failed_rewrite_leaves_the_rule_file_intact(home):
    f = _seed(home, ".codex/AGENTS.md", f"mine\n{MARK_S}\nbody\n{MARK_E}\n")
    f.chmod(0o444)
    f.parent.chmod(0o555)  # no temp file can be created next to it
    try:
        r = sh(["--target", "codex"], home)
    finally:
        f.parent.chmod(0o755)
    if r.returncode == 0:
        pytest.skip("running as a user that ignores directory permissions")
    assert f.read_text() == f"mine\n{MARK_S}\nbody\n{MARK_E}\n"


def test_an_empty_rule_file_gets_one_separator_at_most(home):
    f = _seed(home, ".claude/CLAUDE.md", b"")
    assert sh(["--target", "claude-code"], home).returncode == 0
    assert f.read_bytes().startswith(b"\n" + MARK_S.encode()) and not f.read_bytes().startswith(b"\n\n")


def test_bad_bytes_in_the_registry_do_not_invent_a_host(home):
    (home / ".valor").mkdir()
    (home / ".valor" / "installed_targets").write_bytes(b"co\xffdex\n")
    assert sh(["--target", "cursor"], home).returncode == 0
    assert (home / ".valor" / "installed_targets").read_text().split() == ["cursor"]


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_a_read_only_rule_file_with_a_block_is_refused_and_left_byte_identical(home, tmp_path, target, rel):
    content = f"ro-rule\n{MARK_S}\nold block\n{MARK_E}\nafter-rule\n"
    f = _seed(home, rel, content)
    f.chmod(0o444)
    r = sh(["--target", target], home)
    assert r.returncode != 0 and "not writable" in r.stderr
    assert f.read_text() == content
    # the same through a symlink to a read-only file
    f.unlink()
    real = tmp_path / "ro.md"
    real.write_text(content)
    real.chmod(0o444)
    f.symlink_to(real)
    r = sh(["--target", target], home)
    assert r.returncode != 0 and "not writable" in r.stderr
    assert real.read_text() == content and f.is_symlink()


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_the_rule_file_is_replaced_atomically(home, target, rel):
    f = _seed(home, rel, f"mine\n{MARK_S}\nold\n{MARK_E}\n")
    before = f.stat().st_ino
    assert sh(["--target", target], home).returncode == 0
    assert f.stat().st_ino != before  # a new file was renamed in; no in-place rewrite


def _split_block(text):
    """Cut the block at a line boundary inside its body; the halves joined
    again give exactly the original body."""
    head, rest = text.split(MARK_S + "\n", 1)
    body, tail = rest.split(MARK_E + "\n", 1)
    lines = body.splitlines(keepends=True)
    mid = len(lines) // 2
    assert 0 < mid < len(lines)
    split = (head + MARK_S + "\n" + "".join(lines[:mid]) + MARK_E + "\n"
             + "# a personal rule between two halves\n"
             + MARK_S + "\n" + "".join(lines[mid:]) + MARK_E + "\n" + tail)
    return split, body


@pytest.mark.parametrize("target,rel", RULE_FILES)
@pytest.mark.parametrize("shape", ["split", "extra-empty"])
def test_check_requires_exactly_one_block(home, target, rel, shape):
    assert sh(["--target", target], home).returncode == 0
    f = home / rel
    text = f.read_text()
    if shape == "split":
        broken, body = _split_block(text)
        assert broken.replace(MARK_E + "\n# a personal rule between two halves\n" + MARK_S + "\n", "") == text
    else:
        broken = text + f"{MARK_S}\n{MARK_E}\n"
    f.write_text(broken)
    r = sh(["--target", target, "--check"], home)
    assert r.returncode != 0 and "not exactly one block" in r.stdout
    assert sh(["--target", target], home).returncode == 0  # re-install merges them into one
    assert f.read_text().count(MARK_S) == 1
    assert sh(["--target", target, "--check"], home).returncode == 0


def test_upgrade_with_a_target_flag_but_no_value_errors(upgrade_checkout, home):
    r = sh(["--upgrade", "--target"], home, script=upgrade_checkout / "install.sh")
    assert r.returncode == 1 and "Missing value for --target" in r.stdout


def _expected_wrapper(text, ccs_skills):
    for cc, skill in ccs_skills:
        for _ in range(2):
            text = re.sub(rf"(^|[^A-Za-z0-9_.~])/{cc}([^A-Za-z0-9_/-]|$)", rf"\g<1>{skill} skill\g<2>", text, flags=re.M)
    return text.replace("Bash tool", "Shell tool")


@pytest.mark.parametrize("target,tdir", [("codex", ".codex"), ("cursor", ".cursor")])
def test_skill_wrappers_apply_the_command_transform(home, target, tdir):
    assert sh(["--target", target], home).returncode == 0
    pairs = [(cc, skill) for _, cc, skill, _ in command_map()]
    checked = 0
    for src, cc, skill, _ in command_map():
        body = (REPO / "commands" / f"{src}.md").read_text()
        wrapper = (home / tdir / "skills" / skill / "SKILL.md").read_text()
        assert wrapper.split("\n---\n\n", 1)[1] == _expected_wrapper(body, pairs), skill
        checked += body != _expected_wrapper(body, pairs)
    assert checked >= 1  # the transform really changed at least one real command file


def test_command_refs_are_rewritten_as_whole_words_only(repo_copy, home):
    rule = repo_copy / "rules" / "valor-agent.md"
    rule.write_text(rule.read_text() + (
        "\nTAIL-A /valor-prep /valor-prep\n"          # two refs one character apart
        "TAIL-B /valor-prep-extra and x/valor-prep and /valor-prep/sub\n"  # not whole words
        "TAIL-C (/valor-setup), /valor-setup.\n"
        "TAIL-D ./valor-prep and ~/valor-prep and ../valor-prep\n"))
    assert sh(["--target", "codex"], home, script=repo_copy / "install.sh").returncode == 0
    out = (home / ".codex" / "AGENTS.md").read_text()
    line = {k: next(ln for ln in out.splitlines() if ln.startswith(k)) for k in ("TAIL-A", "TAIL-B", "TAIL-C", "TAIL-D")}
    assert line["TAIL-D"] == "TAIL-D ./valor-prep and ~/valor-prep and ../valor-prep"
    assert line["TAIL-A"] == "TAIL-A valor-prep skill valor-prep skill"
    assert line["TAIL-B"] == "TAIL-B /valor-prep-extra and x/valor-prep and /valor-prep/sub"
    assert line["TAIL-C"] == "TAIL-C (valor-setup skill), valor-setup skill."


def test_a_rule_source_without_a_final_newline_does_not_report_drift(repo_copy, home):
    rule = repo_copy / "rules" / "valor-agent.md"
    rule.write_bytes(rule.read_bytes().rstrip(b"\n"))
    for target in TARGETS:
        assert sh(["--target", target], home, script=repo_copy / "install.sh").returncode == 0
        r = sh(["--target", target, "--check"], home, script=repo_copy / "install.sh")
        assert r.returncode == 0, (target, r.stdout)


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_a_content_changing_rewrite_keeps_the_existing_mode(home, target, rel):
    f = _seed(home, rel, f"mine\n{MARK_S}\nstale\n{MARK_E}\n")
    f.chmod(0o640)  # differs from mkstemp's 0600, so a lost copymode shows
    assert sh(["--target", target], home).returncode == 0
    assert "stale" not in f.read_text()
    assert (f.stat().st_mode & 0o777) == 0o640


@pytest.mark.parametrize("target,rel", RULE_FILES)
def test_a_new_rule_file_honours_the_umask(home, target, rel):
    assert sh(["--target", target], home, umask="077").returncode == 0
    assert ((home / rel).stat().st_mode & 0o777) == 0o600
    other = home.parent / "home2"
    other.mkdir()
    assert sh(["--target", target], other, umask="022").returncode == 0
    assert ((other / rel).stat().st_mode & 0o777) == 0o644


def test_a_read_only_host_folder_stops_target_all_before_any_write(home):
    codex = home / ".codex"
    codex.mkdir()
    codex.chmod(0o555)
    if os.access(codex, os.W_OK):
        codex.chmod(0o755)
        pytest.skip("running as a user that ignores directory permissions")
    try:
        r = sh([], home)
    finally:
        codex.chmod(0o755)
    assert r.returncode != 0
    assert "not writable" in r.stderr
    assert not (home / ".valor").exists() and not (home / ".claude").exists()


# --- P7: only a tag whose commit is on origin/main is offered --------------------
GIT_ENV = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def _git(args, cwd, home):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**GIT_ENV, "HOME": str(home)})


@pytest.fixture
def tag_origin(tmp_path):
    """A work clone plus a bare origin we can tag: `on_main(tag)` and `off_main(tag)`."""
    seed = tmp_path / "seed"
    shutil.copytree(REPO, seed, ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", ".pytest_cache", ".ruff_cache"))
    _git(["init", "-q", "-b", "main"], seed, tmp_path)
    _git(["add", "-A"], seed, tmp_path)
    _git(["commit", "-q", "-m", "seed"], seed, tmp_path)
    origin = tmp_path / "origin.git"
    _git(["clone", "-q", "--bare", str(seed), str(origin)], tmp_path, tmp_path)
    work = tmp_path / "work"
    _git(["clone", "-q", str(origin), str(work)], tmp_path, tmp_path)

    class Origin:
        def on_main(self, tag):
            _git(["tag", tag, "main"], origin, tmp_path)

        def off_main(self, tag):
            """Tag a commit that is on a side branch only (never merged into main)."""
            side = tmp_path / "side"
            if not side.exists():
                _git(["clone", "-q", str(origin), str(side)], tmp_path, tmp_path)
                _git(["checkout", "-q", "-b", "side"], side, tmp_path)
                (side / "unreviewed.txt").write_text("not reviewed\n")
                _git(["add", "-A"], side, tmp_path)
                _git(["commit", "-q", "-m", "unreviewed"], side, tmp_path)
                _git(["push", "-q", "origin", "side"], side, tmp_path)
            _git(["tag", tag, "side"], origin, tmp_path)

    o = Origin()
    o.work = work
    return o


def _upgrade(tag_origin, home):
    return sh(["--upgrade"], home, script=tag_origin.work / "install.sh")


def test_a_tag_on_an_unreviewed_branch_is_not_offered(tag_origin, home):
    tag_origin.off_main("v99.0.0")
    r = _upgrade(tag_origin, home)
    assert r.returncode == 0, r.stderr
    assert "v99.0.0" not in r.stdout
    assert "Ignoring release tag v99.0.0" in r.stderr
    assert "up to date" in r.stdout


def test_the_newest_tag_on_main_is_offered_when_a_newer_one_is_off_main(tag_origin, home):
    tag_origin.on_main("v98.0.0")
    tag_origin.off_main("v99.0.0")
    r = _upgrade(tag_origin, home)
    assert "v98.0.0" in r.stdout and "v99.0.0" not in r.stdout
    assert "Ignoring release tag v99.0.0" in r.stderr


def test_an_annotated_tag_on_main_is_offered(tag_origin, home):
    origin = tag_origin.work.parent / "origin.git"
    _git(["tag", "-a", "v97.0.0", "-m", "release", "main"], origin, home)
    assert "v97.0.0" in _upgrade(tag_origin, home).stdout


def _advance_main(tag_origin, home):
    """Push a new commit to origin's main (the clone does not have it yet)."""
    work2 = tag_origin.work.parent / "adv"
    origin = tag_origin.work.parent / "origin.git"
    _git(["clone", "-q", str(origin), str(work2)], tag_origin.work.parent, home)
    (work2 / "next.txt").write_text("next\n")
    _git(["add", "-A"], work2, home)
    _git(["commit", "-q", "-m", "next"], work2, home)
    _git(["push", "-q", "origin", "main"], work2, home)


def test_the_check_leaves_the_checkout_branches_and_local_tags_alone(tag_origin, home):
    _advance_main(tag_origin, home)
    tag_origin.on_main("v98.0.0")  # on the NEW main commit, which the clone has never fetched
    work = tag_origin.work
    (work / "scratch.txt").write_text("my local file\n")
    before = {k: _git(a, work, home).stdout for k, a in {
        "head": ["rev-parse", "HEAD"], "status": ["status", "--porcelain"],
        "branches": ["for-each-ref", "refs/heads"], "tags": ["tag", "--list"]}.items()}
    r = _upgrade(tag_origin, home)
    assert "v98.0.0" in r.stdout, r.stdout + r.stderr  # the check really ran its fetches and approved the tag
    after = {k: _git(a, work, home).stdout for k, a in {
        "head": ["rev-parse", "HEAD"], "status": ["status", "--porcelain"],
        "branches": ["for-each-ref", "refs/heads"], "tags": ["tag", "--list"]}.items()}
    assert after == before and before["tags"].strip() == ""
    assert (work / "scratch.txt").read_text() == "my local file\n"


def test_a_tag_mapping_in_the_remote_config_does_not_create_local_tags(tag_origin, home):
    tag_origin.on_main("v98.0.0")
    _git(["config", "--add", "remote.origin.fetch", "+refs/tags/*:refs/tags/*"], tag_origin.work, home)
    r = _upgrade(tag_origin, home)
    assert "v98.0.0" in r.stdout
    assert _git(["tag", "--list"], tag_origin.work, home).stdout.strip() == ""


def test_auto_update_stays_silent_when_every_newer_tag_is_off_main(tag_origin, home):
    tag_origin.off_main("v99.0.0")
    # --auto-update looks in ~/.valor/repo; point it at the clone
    (home / ".valor").mkdir(parents=True, exist_ok=True)
    (home / ".valor" / "repo").symlink_to(tag_origin.work)
    r = sh(["--auto-update"], home, script=tag_origin.work / "install.sh")
    assert r.returncode == 0 and r.stdout == "" and r.stderr == ""


def test_auto_update_names_a_valid_release(tag_origin, home):
    tag_origin.on_main("v98.0.0")
    tag_origin.off_main("v99.0.0")
    (home / ".valor").mkdir(parents=True, exist_ok=True)
    (home / ".valor" / "repo").symlink_to(tag_origin.work)
    r = sh(["--auto-update"], home, script=tag_origin.work / "install.sh")
    assert "v98.0.0" in r.stdout and "v99.0.0" not in r.stdout and r.stderr == ""


def test_the_agent_rule_defers_the_update_check_to_install_sh():
    rule = (REPO / "rules" / "valor-agent.md").read_text()
    block = rule.split("**Update check (notify-only):**", 1)[1].split("## Behavior Rules", 1)[0]
    assert "install.sh --auto-update" in block
    assert "ls-remote" not in block and "releases API" not in block


def test_an_unreachable_origin_offers_nothing_and_does_not_fail(tag_origin, home):
    tag_origin.on_main("v98.0.0")
    _git(["remote", "set-url", "origin", str(tag_origin.work.parent / "gone.git")], tag_origin.work, home)
    r = _upgrade(tag_origin, home)
    assert r.returncode == 0 and "v98.0.0" not in r.stdout
