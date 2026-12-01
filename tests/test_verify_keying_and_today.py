"""D11: what a cached verification verdict is keyed by, and the off switch.
D13: `list --today` returns today only."""

import argparse
import json
import sys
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


# --- D11: an expected state is judged per request from the raw PR state ----------
def _rows(verify):
    import sqlite3
    c = sqlite3.connect(verify.DB_PATH)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute("SELECT * FROM claim_verifications")]


def test_an_expectation_is_answered_per_request_from_the_raw_state(verify_db, monkeypatch):
    verify, _, _ = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    first = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    assert first["verdict"] == "resolved"
    second = verify.check_artifact("github_pr", "ExampleOrg/repo#7",
                                   now=T0 + timedelta(minutes=1), expect_state="merged")
    assert second["status"] == "cached" and second["verdict"] == "unresolved"
    third = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0 + timedelta(minutes=2))
    assert third["status"] == "cached" and third["verdict"] == "unresolved"  # default meaning
    assert len(calls) == 1  # one live check served all three questions


def test_the_stored_verdict_keeps_its_default_meaning_for_reconcile(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "MERGED")
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    assert r["verdict"] == "unresolved" and r["action"] == "checked"
    (row,) = _rows(verify)
    assert row["last_verdict"] == "resolved"  # merged -> resolved, whatever was asked
    monkeypatch.setattr(verify, "gh_available", lambda: False)
    out = verify.reconcile(auto=False, now=T0 + timedelta(minutes=1))
    assert out["summary"]["stale_needs_check"] == 0 and out["summary"]["fresh"] == 0  # resolved: not open


def test_an_open_pr_checked_for_open_is_not_marked_done_by_the_stored_verdict(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "OPEN")
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    assert r["verdict"] == "resolved"
    (row,) = _rows(verify)
    assert row["last_verdict"] == "unresolved"


def test_a_manual_record_clears_the_raw_state_so_the_next_expectation_rechecks(verify_db, monkeypatch):
    verify, _, _ = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    verify.record_result("github_pr", "ExampleOrg/repo#7", "unresolved", now=T0 + timedelta(minutes=1))
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0 + timedelta(minutes=2),
                              expect_state="open")
    assert r["verdict"] == "resolved" and len(calls) == 2


def test_a_user_drop_of_an_auto_dropped_pr_is_never_reopened(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    assert verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)["verdict"] == "dropped"
    verify.record_result("github_pr", "ExampleOrg/repo#9", "dropped", now=T0 + timedelta(minutes=1),
                         reason="not mine", by="user")
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(minutes=2),
                              expect_state="closed")
    assert r["verdict"] == "dropped" and r["status"] == "dropped"


def test_a_gh_drop_answers_an_expectation_from_the_raw_state(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(minutes=1),
                              expect_state="closed")
    assert r["verdict"] == "resolved"


def test_a_legacy_row_without_a_raw_state_is_rechecked_for_an_expectation(verify_db, monkeypatch):
    verify, _, _ = verify_db
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    verify.record_result("github_pr", "ExampleOrg/repo#7", "unresolved", now=T0)  # manual: no raw state
    default = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0 + timedelta(minutes=1))
    assert default["status"] == "cached" and calls == []  # default checks still use the cache
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0 + timedelta(minutes=2),
                              expect_state=" Open ")
    assert r["verdict"] == "resolved" and len(calls) == 1  # whitespace/case do not matter


def test_an_invalid_expectation_is_an_error_not_a_default_check(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "OPEN")
    with pytest.raises(ValueError, match="expect_state"):
        verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="mergd")


def test_without_gh_the_lookup_tells_the_agent_the_expected_state(verify_db, monkeypatch):
    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "gh_available", lambda: False)
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#7", now=T0, expect_state="open")
    assert r["action"] == "perform_lookup"
    assert "merged" in r["lookup"]["resolved_if"] and "OPEN" in r["lookup"]["asked"]
    plain = verify.check_artifact("github_pr", "ExampleOrg/repo#8", now=T0)
    assert "merged" in plain["lookup"]["resolved_if"]


def test_a_bare_number_is_checked_with_the_qualified_repository(verify_db, monkeypatch):
    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-a")
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    verify.check_artifact("github_pr", "#7", now=T0)
    assert "--repo" in calls[0] and "ExampleOrg/repo-a" in calls[0]
    (row,) = _rows(verify)
    assert row["identifier"] == "ExampleOrg/repo-a#7"


def test_a_row_recorded_in_one_checkout_is_not_healed_into_another(verify_db, monkeypatch):
    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-a")
    verify.record_result("github_pr", "#7", "unresolved", now=T0)
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-b")
    verify.reconcile(auto=False, now=T0 + timedelta(days=1))
    ids = sorted(r["identifier"] for r in _rows(verify))
    assert ids == ["ExampleOrg/repo-a#7"]
    verify.record_result("github_pr", "#7", "unresolved", now=T0 + timedelta(days=1))
    assert sorted(r["identifier"] for r in _rows(verify)) == ["ExampleOrg/repo-a#7", "ExampleOrg/repo-b#7"]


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
    verify.register_claim("slack", "notes blurb", confirm_only=True, now=T0)  # surfacing would write
    before = verify.get_claim("github_pr", "ExampleOrg/repo#5")
    before_slack = verify.get_claim("slack", "notes blurb")
    state = json.loads(state_path.read_text())
    state["verification"]["enabled"] = False
    state_path.write_text(json.dumps(state))
    out = verify.reconcile(auto=True, now=T0 + timedelta(days=3))
    assert out["enabled"] is False and out["summary"] == {
        "fresh": 0, "stale_needs_check": 0, "unverifiable": 0, "healed": 0}
    assert calls == []
    assert verify.get_claim("github_pr", "ExampleOrg/repo#5") == before
    assert verify.get_claim("slack", "notes blurb") == before_slack


# --- D13 -----------------------------------------------------------------------
@pytest.fixture
def evidence(tmp_path, monkeypatch):
    home = tmp_path / ".valor"
    home.mkdir()
    monkeypatch.setattr(cli, "VALOR_HOME", home)
    monkeypatch.setattr(cli, "DB_PATH", home / "evidence.sqlite")
    monkeypatch.setattr(cli, "BACKUP_DIR", home / "backups")
    return home


def _freeze_local_date(monkeypatch):
    """Pin 'today' (the local calendar day) to a fixed date."""
    import datetime as dt

    monkeypatch.setattr(cli, "_local_today", lambda: dt.date(2026, 6, 10))
    return dt.date(2026, 6, 10)


def _add(statement, day):
    cli.cmd_add(argparse.Namespace(activity="code_written", competency="subject_matter",
                                   statement=statement, agent="t", date=day, metadata=None))


def test_list_today_excludes_yesterday_but_days_one_includes_it(evidence, capsys, monkeypatch):
    today = _freeze_local_date(monkeypatch)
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


def test_export_today_and_the_wrapup_command_use_it(evidence, capsys, monkeypatch):
    today = _freeze_local_date(monkeypatch)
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


def test_an_old_automatic_drop_is_rechecked_for_an_expected_state(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)
    gh_returns(monkeypatch, verify, "OPEN")  # the PR was reopened
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(days=30),
                              expect_state="open")
    assert r["verdict"] == "resolved"


def test_reconcile_leaves_a_legacy_bare_row_to_the_agent(verify_db, monkeypatch):
    import hashlib
    import sqlite3

    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-b")
    calls = []
    gh_returns(monkeypatch, verify, "MERGED", calls)
    conn = sqlite3.connect(verify.DB_PATH)
    verify.ensure_table(conn)
    conn.execute(
        "INSERT INTO claim_verifications (claim_hash, claim_type, identifier, last_verdict, miss_count,"
        " day_count, frozen, first_seen, created_at, updated_at, metadata) VALUES (?,?,?,?,?,?,?,?,?,?, '{}')",
        (hashlib.sha1(b"github_pr|#7").hexdigest(), "github_pr", "#7", "unresolved", 2, 2, 0,
         T0.isoformat(), T0.isoformat(), T0.isoformat()))
    conn.commit()
    conn.close()
    out = verify.reconcile(auto=True, now=T0 + timedelta(days=2))
    assert calls == [] and out["summary"]["stale_needs_check"] == 1
    assert out["stale_needs_check"][0]["identifier"] == "#7"


def test_reconcile_keeps_the_raw_state_it_just_read(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "OPEN")
    verify.register_claim("github_pr", "ExampleOrg/repo#5", now=T0)
    verify.reconcile(auto=True, now=T0 + timedelta(hours=1))
    calls = []
    gh_returns(monkeypatch, verify, "OPEN", calls)
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#5", now=T0 + timedelta(hours=2), expect_state="open")
    assert r["verdict"] == "resolved" and calls == []


def test_gh_failing_on_a_stale_drop_keeps_the_drop(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)
    monkeypatch.setattr(verify, "_run_gh", lambda args: None)  # lookup fails
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(days=30),
                              expect_state="open")
    assert r["action"] == "perform_lookup" and r["verdict"] == "dropped"
    assert verify.get_claim("github_pr", "ExampleOrg/repo#9")["last_verdict"] == "dropped"


def test_a_bare_number_lookup_asks_for_the_repository_instead_of_guessing(verify_db):
    verify, _, _ = verify_db
    d = verify.lookup_directive("github_pr", "#7")
    assert d["method"] == "ask_repo" and d["query"] is None
    assert "Ask the user which repository" in d["tool_hint"]


def test_a_qualified_lookup_names_the_repository(verify_db):
    verify, _, _ = verify_db
    d = verify.lookup_directive("github_pr", "ExampleOrg/repo-a#7")
    assert d["query"] == "gh pr view 7 --repo ExampleOrg/repo-a --json state,mergedAt,closedAt"
    assert "#" not in d["query"]

# --- review round on #104: drops are never undone by a failed check -----------------
def test_following_the_documented_next_step_after_a_failed_lookup_keeps_the_drop(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)
    monkeypatch.setattr(verify, "_run_gh", lambda args: None)  # gh fails on the stale re-check
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(days=30),
                              expect_state="open")
    assert r["action"] == "perform_lookup"
    # the documented next step when the agent cannot look it up either:
    kept = verify.record_result("github_pr", "ExampleOrg/repo#9", "unverified", now=T0 + timedelta(days=30))
    assert kept["last_verdict"] == "dropped" and kept["frozen"] == 0
    out = verify.reconcile(auto=False, now=T0 + timedelta(days=31))
    assert out["summary"]["stale_needs_check"] == 0  # not back on the worklist


def test_a_user_drop_is_also_never_undone_by_unverified(verify_db):
    verify, _, _ = verify_db
    verify.record_result("github_pr", "ExampleOrg/repo#9", "dropped", now=T0, reason="not mine", by="user")
    kept = verify.record_result("github_pr", "ExampleOrg/repo#9", "unverified", now=T0 + timedelta(days=1))
    assert kept["last_verdict"] == "dropped"
    assert json.loads(kept["metadata"])["dropped_by"] == "user"


def test_a_confirmed_closure_recorded_by_gh_keeps_gh_ownership(verify_db, monkeypatch):
    verify, _, _ = verify_db
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0)
    verify.record_result("github_pr", "ExampleOrg/repo#9", "dropped", now=T0 + timedelta(days=30),
                         reason="PR closed unmerged", by="gh")
    assert json.loads(verify.get_claim("github_pr", "ExampleOrg/repo#9")["metadata"])["dropped_by"] == "gh"
    gh_returns(monkeypatch, verify, "OPEN")  # reopened later: a gh-owned drop may be re-checked
    r = verify.check_artifact("github_pr", "ExampleOrg/repo#9", now=T0 + timedelta(days=60), expect_state="open")
    assert r["verdict"] == "resolved"


def test_the_record_cli_accepts_by_gh(verify_db, monkeypatch, capsys):
    verify, _, _ = verify_db
    monkeypatch.setattr(sys, "argv", ["verify.py", "record", "--type", "github_pr", "--id",
                                      "ExampleOrg/repo#9", "--result", "dropped", "--by", "gh"])
    verify.main()
    assert json.loads(json.loads(capsys.readouterr().out)["metadata"])["dropped_by"] == "gh"


def _insert_dropped_fragment(verify, chash, identifier, by, reason, checked):
    import sqlite3

    conn = sqlite3.connect(verify.DB_PATH)
    verify.ensure_table(conn)
    meta = json.dumps({"dropped_by": by, "dropped_reason": reason, "pr_state": "CLOSED" if by == "gh" else None})
    conn.execute(
        "INSERT INTO claim_verifications (claim_hash, claim_type, identifier, last_verdict, last_checked,"
        " miss_count, day_count, frozen, first_seen, created_at, updated_at, metadata)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (chash, "github_pr", identifier, "dropped", checked.isoformat(), 0, 0, 0,
         T0.isoformat(), T0.isoformat(), T0.isoformat(), meta))
    conn.commit()
    conn.close()


def test_heal_keeps_a_users_dismissal_when_fragments_of_one_claim_merge(verify_db):
    import hashlib

    verify, _, _ = verify_db
    # the same PR under two spellings ('repo#7' gains the owner from state): a legacy
    # hash dropped by gh (checked later) and the canonical row dropped by the user
    _insert_dropped_fragment(verify, hashlib.sha1(b"github_pr|repo#7").hexdigest(), "repo#7",
                             "gh", "closed", T0 + timedelta(days=2))
    verify.record_result("github_pr", "ExampleOrg/repo#7", "dropped", now=T0, reason="not mine", by="user")
    verify.reconcile(auto=False, now=T0 + timedelta(days=3))
    rows = _rows(verify)
    assert len(rows) == 1
    meta = json.loads(rows[0]["metadata"])
    assert rows[0]["last_verdict"] == "dropped" and meta["dropped_by"] == "user"
    assert meta["dropped_reason"] == "not mine"  # the reason travels with the owner


def test_heal_never_transfers_a_dismissal_between_repositories(verify_db, monkeypatch):
    import hashlib

    verify, _, _ = verify_db
    # a legacy bare '#7' (repo unknown) dismissed by the user, and ANOTHER repository's
    # gh-closed #7: the pass-2 guess must not hand the dismissal to that PR
    _insert_dropped_fragment(verify, hashlib.sha1(b"github_pr|#7").hexdigest(), "#7",
                             "user", "not mine", T0)
    gh_returns(monkeypatch, verify, "CLOSED")
    verify.check_artifact("github_pr", "ExampleOrg/repo-b#7", now=T0 + timedelta(days=1))
    verify.reconcile(auto=False, now=T0 + timedelta(days=2))
    gh_returns(monkeypatch, verify, "OPEN")  # repo-b's PR is reopened
    r = verify.check_artifact("github_pr", "ExampleOrg/repo-b#7", now=T0 + timedelta(days=40),
                              expect_state="open")
    assert r["verdict"] == "resolved"  # re-checked: a gh-owned drop, not a user's


def test_the_unverified_fallback_after_ask_repo_leaves_the_bare_row_alone(verify_db, monkeypatch):
    import hashlib

    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-b")
    import sqlite3

    conn = sqlite3.connect(verify.DB_PATH)
    verify.ensure_table(conn)
    conn.execute(
        "INSERT INTO claim_verifications (claim_hash, claim_type, identifier, last_verdict, miss_count,"
        " day_count, frozen, first_seen, created_at, updated_at, metadata) VALUES (?,?,?,?,?,?,?,?,?,?, '{}')",
        (hashlib.sha1(b"github_pr|#7").hexdigest(), "github_pr", "#7", "unresolved", 2, 2, 0,
         T0.isoformat(), T0.isoformat(), T0.isoformat()))
    conn.commit()
    conn.close()
    out = verify.reconcile(auto=False, now=T0 + timedelta(days=2))
    assert out["stale_needs_check"][0]["lookup"]["method"] == "ask_repo"
    verify.record_result("github_pr", "#7", "unverified", now=T0 + timedelta(days=2))
    rows = _rows(verify)
    assert [r["identifier"] for r in rows] == ["#7"]  # no 'ExampleOrg/repo-b#7' invented
    gh_returns(monkeypatch, verify, "MERGED")
    verify.reconcile(auto=True, now=T0 + timedelta(days=3))
    assert [r["identifier"] for r in _rows(verify)] == ["#7"]


def test_record_result_holds_the_write_lock_from_its_read_to_its_write(verify_db, monkeypatch):
    """The drop check and the write are ONE transaction: while record_result is between
    reading the row and writing it, another session cannot commit a change."""
    import sqlite3

    verify, _, _ = verify_db
    verify.record_result("github_pr", "ExampleOrg/repo#9", "unresolved", now=T0)
    real_fetch = verify._fetch_row
    attempts = []

    def fetch_then_try_a_concurrent_write(conn, chash):
        row = real_fetch(conn, chash)
        other = sqlite3.connect(verify.DB_PATH, timeout=0.2)
        try:
            other.execute("UPDATE claim_verifications SET last_verdict='dropped'")
            other.commit()
            attempts.append("wrote")
        except sqlite3.OperationalError:
            attempts.append("blocked")
        finally:
            other.close()
        return row

    monkeypatch.setattr(verify, "_fetch_row", fetch_then_try_a_concurrent_write)
    verify.record_result("github_pr", "ExampleOrg/repo#9", "unverified", now=T0 + timedelta(days=1))
    # the reads inside the transaction are blocked; only the final re-read (after commit) may write
    assert attempts[0] == "blocked"
    monkeypatch.setattr(verify, "_fetch_row", real_fetch)


def test_the_session_summary_keeps_the_closure_rule_and_a_null_query(verify_db, monkeypatch):
    import hashlib

    verify, _, _ = verify_db
    verify.record_result("github_pr", "ExampleOrg/repo#1", "unresolved", now=T0)
    import sqlite3

    conn = sqlite3.connect(verify.DB_PATH)
    conn.execute(
        "INSERT INTO claim_verifications (claim_hash, claim_type, identifier, last_verdict, miss_count,"
        " day_count, frozen, first_seen, created_at, updated_at, metadata) VALUES (?,?,?,?,?,?,?,?,?,?, '{}')",
        (hashlib.sha1(b"github_pr|#7").hexdigest(), "github_pr", "#7", "unresolved", 1, 1, 0,
         T0.isoformat(), T0.isoformat(), T0.isoformat()))
    conn.commit()
    conn.close()
    summary = verify.context_claims_summary(now=T0 + timedelta(days=3))
    entries = {e["identifier"]: e for e in summary["stale_needs_check"]}
    assert "--by gh" in entries["ExampleOrg/repo#1"]["lookup"]["resolved_if"]
    assert entries["#7"]["lookup"]["query"] is None and "Ask the user" in entries["#7"]["lookup"]["tool_hint"]


def test_a_bare_check_cannot_undo_a_dismissed_legacy_row(verify_db, monkeypatch):
    import hashlib

    verify, _, _ = verify_db
    monkeypatch.setattr(verify, "_current_repo", lambda: "ExampleOrg/repo-b")
    _insert_dropped_fragment(verify, hashlib.sha1(b"github_pr|#7").hexdigest(), "#7", "user", "not mine", T0)
    calls = []
    gh_returns(monkeypatch, verify, "MERGED", calls)
    r = verify.check_artifact("github_pr", "#7", now=T0 + timedelta(days=1))
    assert calls == [] and r["action"] == "perform_lookup" and r["lookup"]["method"] == "ask_repo"
    assert r["verdict"] == "dropped"
    (row,) = _rows(verify)
    assert row["identifier"] == "#7" and row["last_verdict"] == "dropped"


def test_pass_two_never_moves_a_newer_dismissal_onto_a_guessed_sibling(verify_db, monkeypatch):
    import hashlib

    verify, _, _ = verify_db
    _insert_dropped_fragment(verify, hashlib.sha1(b"github_pr|exampleorg/repo-b#7").hexdigest(),
                             "ExampleOrg/repo-b#7", "gh", "closed", T0)
    _insert_dropped_fragment(verify, hashlib.sha1(b"github_pr|#7").hexdigest(), "#7", "user", "not mine",
                             T0 + timedelta(days=2))
    verify.reconcile(auto=False, now=T0 + timedelta(days=3))
    ids = sorted((r["identifier"], json.loads(r["metadata"])["dropped_by"]) for r in _rows(verify))
    assert ids == [("#7", "user"), ("ExampleOrg/repo-b#7", "gh")]  # nothing merged, nothing transferred


def test_an_exception_inside_record_result_releases_the_write_lock(verify_db):
    import sqlite3

    verify, _, _ = verify_db
    with pytest.raises(TypeError):
        verify.record_result("github_pr", "ExampleOrg/repo#9", "unresolved", now=T0, increment="x")
    other = sqlite3.connect(verify.DB_PATH, timeout=0.2)
    other.execute("CREATE TABLE IF NOT EXISTS probe (x)")  # would raise 'database is locked' if held
    other.commit()
    other.close()
