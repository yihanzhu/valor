"""End-to-end tests for install.sh: the real script, run with HOME set to a
temp dir, per target. Covers the generated wrappers (D6), missing-marker safety
(D15), customised-framework drift (V9) and the printed update command (D12).
`--clone` is deliberately not exercised (it needs the network)."""

import json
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


def sh(args, home, script=INSTALL, cwd=None):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    return subprocess.run(
        ["bash", str(script), *args], env=env, cwd=cwd, capture_output=True, text=True
    )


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
    assert sh(["--target", target], home).returncode == 0  # re-install is idempotent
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
    (["--target", "codex"], 'install.sh" --target codex'),
    ([], 'install.sh"'),
])
def test_upgrade_notice_keeps_the_chosen_target(upgrade_checkout, home, flags, expected):
    r = sh([*flags, "--upgrade"], home, script=upgrade_checkout / "install.sh")
    assert r.returncode == 0, r.stderr
    assert "v99.0.0" in r.stdout
    update_line = next(ln for ln in r.stdout.splitlines() if ln.strip().startswith("Update:"))
    assert expected in update_line
    if flags:
        assert update_line.count("--target") == 1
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
