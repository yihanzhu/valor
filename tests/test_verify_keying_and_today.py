"""D11: what a cached verification verdict is keyed by, and the off switch.
D13: `list --today` returns today only."""

import argparse
import json
from datetime import datetime, timedelta, timezone

import pytest

import src.evidence_cli as cli

T0 = datetime(2026, 6, 2, 9, 0, tzinfo=timezone.utc)


def gh_returns(monkeypatch, verify, state, calls=None):
    monkeypatch.setattr(verify, "gh_available", lambda: True)

    def fake(args):
        if calls is not None:
            calls.append(args)
        return {"state": state, "title": "t", "url": "u"}

    monkeypatch.setattr(verify, "_run_gh", fake)


# --- D11: the expected state is part of the question ---------------------------
def test_a_verdict_for_expect_open_is_not_reused_for_expect_merged(verify_db, monkeypatch):
    verify, _, _ = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    first = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    assert first["verdict"] == "resolved"
    second = verify.check_artifact("github_pr", "ExampleOrg/repo#7",
                                   now=T0 + timedelta(minutes=1), expect_state="merged")
    assert second["status"] != "cached"
    assert second["verdict"] == "unresolved"  # the PR is open, not merged
    assert len(calls) == 2


def test_the_same_question_is_still_served_from_the_cache(verify_db, monkeypatch):
    verify, _, _ = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "MERGED", calls)
    verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0)
    again = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0 + timedelta(minutes=1))
    assert again["status"] == "cached" and len(calls) == 1
    verify.check_artifact("github_pr", "ExampleOrg/repo#8", now=T0, expect_state="merged")
    again = verify.check_artifact("github_pr", "ExampleOrg/repo#8", now=T0 + timedelta(minutes=1),
                                  expect_state="MERGED")  # case does not make a new question
    assert again["status"] == "cached"


def test_a_pr_dropped_while_judging_another_state_is_rechecked(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    assert verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)["verdict"] == "dropped"
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(minutes=1),
                              expect_state="closed")
    assert r["verdict"] == "resolved"  # not the stale "dropped"


# --- D11: a bare number means "this repository" --------------------------------
def test_a_bare_number_is_keyed_by_the_current_repository(verify_db, monkeypatch):
    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-a")
    a = verify.claim_hash("github_pr", "#7")
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-b")
    b = verify.claim_hash("github_pr", "#7")
    assert a != b
    assert verify.claim_hash("github_pr", "#7") == verify.claim_hash("github_pr", "ExampleOrg/repo-b#7")
    assert verify.claim_hash("github_pr", "7") == verify.claim_hash("github_pr", "#7")


def test_without_a_resolvable_repository_a_bare_number_stays_bare(verify_db):
    verify, _, _ = verify_db  # fixture: no repository
    assert verify.canonical_identifier("github_pr", "#7") == "#7"


def test_registering_a_bare_number_is_still_refused_in_a_checkout(verify_db, monkeypatch):
    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-a")
    with pytest.raises(ValueError, match="owner/repo#N"):
        verify.register_claim("github_pr", "123", now=T0)


def test_repo_is_read_from_the_origin_remote(tmp_path):
    import subprocess

    import src.verify as verify

    for url, want in [("git@github.com:ExampleOrg/repo-z.git", "ExampleOrg/repo-z"),
                      ("https://github.com/ExampleOrg/repo-y", "ExampleOrg/repo-y"),
                      ("https://example.com/x/y.git", "")]:
        d = tmp_path / want.replace("/", "_") or tmp_path / "none"
        d.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q"], cwd=d, check=True)
        subprocess.run(["git", "remote", "add", "origin", url], cwd=d, check=True)
        verify._repo_of.cache_clear()
        assert verify._repo_of(str(d)) == want


# --- D11: reconcile honours the off switch -------------------------------------
def test_reconcile_does_nothing_when_verification_is_off(verify_db, monkeypatch):
    verify, _, state_path = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "MERGED", calls)
    verify.register_claim("github_pr", "ExampleOrg/repo#5", now=T0)
    before = verify.get_claim("github_pr", "ExampleOrg/repo#5")
    state = json.loads(state_path.read_text())
    state["verification"]["enabled"] = False
    state_path.write_text(json.dumps(state))
    out = verify.reconcile(auto=True, now=T0 + timedelta(days=3))
    assert out["enabled"] is False and out["summary"] == {
        "fresh": 0, "stale_needs_check": 0, "unverifiable": 0, "healed": 0}
    assert calls == []
    assert verify.get_claim("github_pr", "ExampleOrg/repo#5") == before


# --- D13 -----------------------------------------------------------------------
@pytest.fixture
def evidence(tmp_path, monkeypatch):
    home = tmp_path / ".valor"
    home.mkdir()
    monkeypatch.setattr(cli, "VALOR_HOME", home)
    monkeypatch.setattr(cli, "DB_PATH", home / "evidence.sqlite")
    monkeypatch.setattr(cli, "BACKUP_DIR", home / "backups")
    return home


def _add(statement, day):
    cli.cmd_add(argparse.Namespace(activity="code_written", competency="subject_matter",
                                   statement=statement, agent="t", date=day, metadata=None))


def test_list_today_excludes_yesterday_but_days_one_includes_it(evidence, capsys):
    today = datetime.now().astimezone().date()
    _add("today work", today.isoformat())
    _add("yesterday work", (today - timedelta(days=1)).isoformat())
    capsys.readouterr()

    def run(**kw):
        ns = argparse.Namespace(days=None, from_date=None, to_date=None, competency=None,
                                activity=None, limit=50, today=False)
        for k, v in kw.items():
            setattr(ns, k, v)
        cli.cmd_list(ns)
        return [e["evidence_statement"] for e in json.loads(capsys.readouterr().out)]

    assert run(today=True) == ["today work"]
    assert sorted(run(days=1)) == ["today work", "yesterday work"]


def test_export_today_and_the_wrapup_command_use_it(evidence, capsys):
    today = datetime.now().astimezone().date()
    _add("today work", today.isoformat())
    _add("old work", (today - timedelta(days=3)).isoformat())
    capsys.readouterr()
    cli.cmd_export(argparse.Namespace(format="json", days=None, from_date=None, to_date=None,
                                      competency=None, exclude_process=False, today=True))
    out = json.loads(capsys.readouterr().out)
    assert [e["evidence_statement"] for e in out] == ["today work"]
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "commands" / "wrapup.md").read_text()
    block = text.split("### 1.3 Evidence Store", 1)[1].split("###", 1)[0]
    assert "evidence_cli.py list --today" in block and "--days" not in block
