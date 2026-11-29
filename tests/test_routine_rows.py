"""Routine rows are typed by command (`routine-done --slot`), and every activity
string the shipped docs write is a known one (D2)."""

import argparse
import json
import re
import sqlite3
from pathlib import Path

import pytest

import src.evidence_cli as cli

REPO = Path(__file__).resolve().parent.parent
DOCS = [*REPO.glob("commands/*.md"), *REPO.glob("skills/**/*.md"), *REPO.glob("src/*.md"),
        *REPO.glob("rules/*.md"), *REPO.glob("docs/*.md"), REPO / "README.md"]


@pytest.fixture
def db(tmp_path, monkeypatch):
    home = tmp_path / ".valor"
    home.mkdir()
    monkeypatch.setattr(cli, "VALOR_HOME", home)
    monkeypatch.setattr(cli, "DB_PATH", home / "evidence.sqlite")
    monkeypatch.setattr(cli, "BACKUP_DIR", home / "backups")
    return home / "evidence.sqlite"


def rows(db):
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute("SELECT * FROM evidence")]


def test_routine_activities_are_exactly_the_process_activities():
    assert set(cli.PROCESS_ACTIVITIES) == set(cli.ROUTINE_ACTIVITIES.values())
    assert not set(cli.AMBIENT_ACTIVITIES) & set(cli.PROCESS_ACTIVITIES)


@pytest.mark.parametrize("slot", list(cli.ROUTINE_ACTIVITIES))
def test_routine_done_writes_a_process_row_for_every_slot(db, slot):
    cli.cmd_routine_done(argparse.Namespace(
        slot=slot, competency="collaboration", statement=f"{slot} ran", agent=None,
        date="2026-06-01", metadata=None))
    (row,) = rows(db)
    assert row["activity"] == cli.ROUTINE_ACTIVITIES[slot]
    assert row["source_agent"] == f"valor-{slot}"


def test_routine_rows_never_reach_the_competency_counts(db, capsys):
    ns = argparse.Namespace
    for slot in cli.ROUTINE_ACTIVITIES:
        cli.cmd_routine_done(ns(slot=slot, competency="collaboration", statement="x", agent=None,
                                date=None, metadata=None))
    cli.cmd_add(ns(activity="code_written", competency="subject_matter", statement="real work",
                   agent="t", date=None, metadata=None))
    capsys.readouterr()
    cli.cmd_stats(ns())
    out = json.loads(capsys.readouterr().out)
    assert out["total_entries"] == 6 and out["process_count"] == 5
    assert out["by_competency"] == {"subject_matter": 1}


def test_unknown_slot_is_rejected(db):
    with pytest.raises(ValueError):
        cli.cmd_routine_done(argparse.Namespace(
            slot="sync_prep", competency="collaboration", statement="x", agent=None, date=None, metadata=None))


def test_add_warns_when_a_routine_string_or_an_unknown_one_is_used(db, capsys):
    ns = argparse.Namespace
    cli.cmd_add(ns(activity="wrapup_completed", competency="collaboration", statement="a",
                   agent="t", date=None, metadata=None))
    assert "routine-done" in capsys.readouterr().err
    cli.cmd_add(ns(activity="sync_prep_completed", competency="collaboration", statement="b",
                   agent="t", date=None, metadata=None))
    assert "not a known activity" in capsys.readouterr().err
    cli.cmd_add(ns(activity="code_written", competency="collaboration", statement="c",
                   agent="t", date=None, metadata=None))
    assert capsys.readouterr().err == ""


def _doc_text():
    out = []
    for p in DOCS:
        out.append(p.read_text().replace("\\\n", " "))
    return "\n".join(out)


def test_every_documented_activity_literal_is_ambient():
    """`--activity <literal>` in the shipped docs must be an ambient type. A routine
    run is written with `routine-done`, so no routine string may appear here."""
    literals = set(re.findall(r"--activity(?: +|=)[\"']?([A-Za-z][A-Za-z0-9_-]*)[\"']?", _doc_text()))
    assert literals, "found no --activity examples; the pattern drifted"
    unknown = literals - set(cli.AMBIENT_ACTIVITIES)
    assert unknown == set(), f"unknown --activity values in the docs: {sorted(unknown)}"


def test_the_ambient_rule_lists_only_ambient_types():
    rule = (REPO / "rules" / "valor-agent.md").read_text()
    m = re.search(r"--activity \{([^}]+)\}", rule)
    assert m
    assert set(m.group(1).split("|")) <= set(cli.AMBIENT_ACTIVITIES)


def test_every_documented_routine_slot_is_real_and_every_slot_is_used():
    text = _doc_text()
    used = set(re.findall(r"routine-done(?: --slot +| .*?--slot +)([a-z]+)", text))
    assert used and used <= set(cli.ROUTINE_ACTIVITIES)
    assert set(cli.ROUTINE_ACTIVITIES) <= used, "a routine slot no command writes"


@pytest.mark.parametrize("command,slot", [
    ("briefing", "briefing"), ("wrapup", "wrapup"), ("weekly", "weekly"),
    ("prep", "prep"), ("reflection", "reflection"),
])
def test_each_command_records_its_own_slot(command, slot):
    text = (REPO / "commands" / f"{command}.md").read_text()
    assert re.findall(r"routine-done --slot +([a-z]+)", text) == [slot]
