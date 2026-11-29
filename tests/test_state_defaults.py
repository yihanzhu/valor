"""state.json: one source of defaults (D3), typed merge writes (D9), one atomic
locked writer (D10)."""

import argparse
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import src.evidence_cli as cli
from src.evidence_cli import DEFAULT_STATE, _migrate_state_in_memory

REPO = Path(__file__).resolve().parent.parent

# Every top-level key the pre-refactor installers / migrator wrote.
BASE_KEYS_BEFORE_REFACTOR = {
    "state_schema_version", "current_level", "target_level", "ceiling_level",
    "last_briefing_date", "last_briefing_timestamp", "briefing_count",
    "coaching_mode", "user_work_areas", "user_work_areas_pinned", "github_owner",
    "jira_projects", "integrations", "last_update_check",
    "update_check_interval_hours", "verification", "escalate_in_one_on_one",
    "planning", "one_on_one", "project_focus", "prioritization", "standing_rules",
    "routines", "manager", "host", "ooo_dates", "muted_ids",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / ".valor"
    h.mkdir()
    monkeypatch.setattr(cli, "VALOR_HOME", h)
    monkeypatch.setattr(cli, "DB_PATH", h / "evidence.sqlite")
    monkeypatch.setattr(cli, "BACKUP_DIR", h / "backups")
    return h


def state_of(h):
    return json.loads((h / "state.json").read_text())


def run_set(*pairs, merge=False):
    cli.cmd_state_set(argparse.Namespace(pairs=list(pairs), merge=merge))


# --- D3 ---------------------------------------------------------------------
def test_a_fresh_migrate_yields_every_base_key():
    fresh = _migrate_state_in_memory({})
    assert BASE_KEYS_BEFORE_REFACTOR <= set(fresh)
    assert set(DEFAULT_STATE) <= set(fresh)


def test_jira_and_calendar_default_to_off_and_news_on():
    intg = _migrate_state_in_memory({})["integrations"]
    assert intg == {"github": False, "jira": False, "calendar": False, "news": True}


def test_every_command_state_set_key_is_a_known_default():
    """A key the commands write through `state-set` must exist in DEFAULT_STATE
    (or be a runtime-only key listed here), so a fresh install has it."""
    runtime_only = {"today_priorities", "requires", "fails"}
    keys = set()
    for path in [*REPO.glob("commands/*.md"), *REPO.glob("skills/**/*.md"), *REPO.glob("src/*.md")]:
        keys |= set(re.findall(r"state-set(?: --merge)? +([a-z_]+)", path.read_text()))
    assert keys, "found no state-set calls; the pattern drifted"
    assert keys - set(DEFAULT_STATE) - runtime_only == set()


def test_migrate_keeps_user_values_and_partial_integrations():
    state = {"integrations": {"github": True}, "planning": {"workday_start": "08:00"},
             "current_level": "L4"}
    out = _migrate_state_in_memory(state)
    assert out["integrations"] == {"github": True}  # taken as a whole, not padded
    assert out["planning"]["workday_start"] == "08:00"
    assert out["planning"]["workday_end"] == "18:00"  # missing key filled
    assert out["current_level"] == "L4"


def test_migrate_is_idempotent():
    once = _migrate_state_in_memory({})
    assert _migrate_state_in_memory(json.loads(json.dumps(once))) == once


def test_wrong_typed_sections_fall_back_to_defaults():
    out = _migrate_state_in_memory({"planning": "x", "standing_rules": "x", "routines": []})
    assert out["planning"] == {**DEFAULT_STATE["planning"], "calendar_auto_write": False}  # fail closed
    assert out["standing_rules"] == [] and out["routines"] == {}


def test_state_migrate_creates_the_file_seeds_integrations_and_stamps_version(home):
    cli.cmd_state_migrate(argparse.Namespace(integrations='{"github": true}', installed_version="9.9.9"))
    s = state_of(home)
    assert s["integrations"] == {"github": True, "jira": False, "calendar": False, "news": True}
    assert s["installed_version"] == "9.9.9" and s["installed_at"]
    assert set(DEFAULT_STATE) <= set(s)


def test_state_migrate_never_overwrites_stored_integrations(home):
    (home / "state.json").write_text(json.dumps({"integrations": {"github": False, "jira": True}}))
    cli.cmd_state_migrate(argparse.Namespace(integrations='{"github": true}', installed_version=None))
    assert state_of(home)["integrations"] == {"github": False, "jira": True}


def test_state_migrate_rejects_bad_integrations(home):
    for bad in ('{"jira": "yes"}', '{"slack": true}', "[1]", "nope"):
        with pytest.raises(SystemExit):
            cli.cmd_state_migrate(argparse.Namespace(integrations=bad, installed_version=None))


# --- D9 ---------------------------------------------------------------------
def test_a_string_cannot_switch_calendar_writes_on(home):
    (home / "state.json").write_text(json.dumps({"planning": {"calendar_auto_write": "false"}}))
    assert cli._read_state()["planning"]["calendar_auto_write"] is False  # fail closed
    with pytest.raises(SystemExit):
        run_set("planning.calendar_auto_write", '"false"')
    with pytest.raises(SystemExit):
        run_set("planning", '{"calendar_auto_write": "false"}', merge=True)


def test_other_safety_switches_fail_closed(home):
    (home / "state.json").write_text(json.dumps({
        "verification": {"enabled": "no"},
        "project_focus": {"enabled": "false", "auto_sync_prep": 1},
        "integrations": {"github": "false", "jira": 0, "calendar": "x", "news": True},
    }))
    s = cli._read_state()
    assert s["verification"]["enabled"] is True      # the gate stays on
    assert s["project_focus"]["enabled"] is False and s["project_focus"]["auto_sync_prep"] is False
    assert s["integrations"] == {"github": False, "jira": False, "calendar": False, "news": True}


def test_merge_changes_only_the_passed_fields(home):
    (home / "state.json").write_text(json.dumps({"planning": {"pre_meeting_prep_minutes": 45, "workday_end": "17:00"}}))
    run_set("planning", '{"workday_start": "10:00"}', merge=True)
    p = state_of(home)["planning"]
    assert p["workday_start"] == "10:00"
    assert p["pre_meeting_prep_minutes"] == 45 and p["workday_end"] == "17:00"


def test_without_merge_an_object_is_replaced_but_still_migrated(home):
    (home / "state.json").write_text(json.dumps({"planning": {"workday_end": "17:00"}}))
    run_set("planning", '{"workday_start": "10:00"}')
    p = state_of(home)["planning"]
    assert p["workday_start"] == "10:00" and p["workday_end"] == "18:00"


def test_dotted_key_sets_one_nested_field(home):
    run_set("planning.workday_start", "07:30")
    p = state_of(home)["planning"]
    assert p["workday_start"] == "07:30" and p["workday_end"] == "18:00"


@pytest.mark.parametrize("key,value", [
    ("briefing_count", '"three"'), ("standing_rules", '"a rule"'),
    ("planning.deep_min_hours", "true"), ("planning", '"x"'),
    ("integrations", '{"jira": "true"}'),
])
def test_a_wrongly_typed_value_is_rejected_and_nothing_is_written(home, key, value):
    run_set("my_note", "before")
    before = (home / "state.json").read_text()
    with pytest.raises(SystemExit):
        run_set(key, value)
    assert (home / "state.json").read_text() == before


def test_unknown_keys_and_numbers_still_work(home):
    run_set("my_note", "hello", "briefing_count", "+2", "planning.deep_min_hours", "3")
    s = state_of(home)
    assert s["my_note"] == "hello" and s["briefing_count"] == 2
    assert s["planning"]["deep_min_hours"] == 3


def test_write_mode_is_still_normalised(home):
    (home / "state.json").write_text(json.dumps({"one_on_one": {"write_mode": "everything"}}))
    assert cli._read_state()["one_on_one"]["write_mode"] == "off"


# --- D10 --------------------------------------------------------------------
def test_writer_uses_a_unique_temp_file_and_leaves_none_behind(home):
    cli._write_state(cli._read_state())
    assert not list(home.glob("state.json.*.tmp"))
    assert (home / "state.json").exists() and not (home / "state.json.tmp").exists()


def test_a_failed_write_leaves_the_old_file_intact(home, monkeypatch):
    run_set("my_note", "keep-me")
    monkeypatch.setattr(cli.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        run_set("my_note", "lost")
    monkeypatch.undo()
    assert state_of(home)["my_note"] == "keep-me"
    assert not list(home.glob("state.json.*.tmp"))


def test_concurrent_writers_do_not_lose_updates(home):
    run_set("briefing_count", "0")
    errors = []

    def bump():
        try:
            for _ in range(20):
                run_set("briefing_count", "+1")
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=bump) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert state_of(home)["briefing_count"] == 80


def test_two_processes_do_not_lose_updates(home):
    code = (
        "import sys, argparse; sys.path.insert(0, %r)\n"
        "import src.evidence_cli as c; from pathlib import Path\n"
        "c.VALOR_HOME = Path(%r); c.DB_PATH = c.VALOR_HOME/'e.sqlite'; c.BACKUP_DIR = c.VALOR_HOME/'b'\n"
        "for _ in range(25): c.cmd_state_set(argparse.Namespace(pairs=['briefing_count','+1'], merge=False))\n"
    ) % (str(REPO), str(home))
    run_set("briefing_count", "0")
    procs = [subprocess.Popen([sys.executable, "-c", code]) for _ in range(3)]
    assert all(p.wait() == 0 for p in procs)
    assert state_of(home)["briefing_count"] == 75


def test_focus_catalog_sync_goes_through_the_shared_writer(home):
    import importlib.util

    spec = importlib.util.spec_from_file_location("focus_under_test", REPO / "src" / "focus.py")
    focus = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(focus)
    focus.VALOR_HOME = home
    run_set("my_note", "kept")
    n = focus.catalog_sync([{"title": "Sync A", "category": "project_sync", "project": "a"}])
    assert n == 1
    s = state_of(home)
    assert s["my_note"] == "kept" and s["project_focus"]["meeting_catalog"][0]["title"] == "sync a"
    assert "write_text" not in (REPO / "src" / "focus.py").read_text()


def test_a_real_install_creates_state_from_the_defaults(tmp_path):
    h = tmp_path / "home"
    h.mkdir()
    env = {"HOME": str(h), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    r = subprocess.run(["bash", str(REPO / "install.sh"), "--target", "codex"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    s = json.loads((h / ".valor" / "state.json").read_text())
    assert set(DEFAULT_STATE) <= set(s)
    assert s["integrations"]["jira"] is False and s["integrations"]["calendar"] is False
    assert s["installed_version"] == (REPO / "VERSION").read_text().strip()
    # a user's choice survives a re-install
    s["integrations"]["jira"] = True
    (h / ".valor" / "state.json").write_text(json.dumps(s))
    assert subprocess.run(["bash", str(REPO / "install.sh"), "--target", "codex"],
                          env=env, capture_output=True, text=True).returncode == 0
    assert json.loads((h / ".valor" / "state.json").read_text())["integrations"]["jira"] is True


# --- review round 1 ----------------------------------------------------------
def test_dotted_key_through_a_list_is_refused_and_the_list_survives(home):
    run_set("standing_rules", '["keep me"]')
    with pytest.raises(SystemExit):
        run_set("standing_rules.0", "replacement")
    assert state_of(home)["standing_rules"] == ["keep me"]


@pytest.mark.parametrize("key", ["planning.calendar_auto_write", "standing_rules", "integrations.jira"])
def test_increment_is_refused_on_non_numbers(home, key):
    run_set("standing_rules", '["keep me"]', "planning.calendar_auto_write", "true")
    with pytest.raises(SystemExit):
        run_set(key, "+1")
    s = state_of(home)
    assert s["planning"]["calendar_auto_write"] is True and s["standing_rules"] == ["keep me"]


def test_a_malformed_planning_section_fails_closed():
    out = _migrate_state_in_memory({"planning": False, "verification": 0, "project_focus": []})
    assert out["planning"]["calendar_auto_write"] is False
    assert out["verification"]["enabled"] is True
    assert out["project_focus"]["enabled"] is False and out["project_focus"]["auto_sync_prep"] is False


def test_a_numeric_career_level_stays_text(home):
    run_set("current_level", "4", "target_level", "5")
    s = state_of(home)
    assert s["current_level"] == "4" and s["target_level"] == "5"


def test_an_empty_stored_integrations_object_is_seeded_completely(home):
    (home / "state.json").write_text(json.dumps({"integrations": {}}))
    cli.cmd_state_migrate(argparse.Namespace(integrations='{"github": true}', installed_version=None))
    assert state_of(home)["integrations"] == {"github": True, "jira": False, "calendar": False, "news": True}


def test_integration_flags_can_be_changed_one_at_a_time(home):
    run_set("integrations.github", "true")
    assert state_of(home)["integrations"] == {"github": True, "jira": False, "calendar": False, "news": True}


def test_each_write_uses_a_different_temp_file(home, monkeypatch):
    names = []
    real = cli.os.replace
    monkeypatch.setattr(cli.os, "replace", lambda src, dst: (names.append(src), real(src, dst)))
    run_set("my_note", "a")
    run_set("my_note", "b")
    assert len(names) == 2 and names[0] != names[1]


def test_quarantine_leaves_a_file_a_writer_has_already_repaired(home):
    path = home / "state.json"
    path.write_text("{ not json")
    run_set("my_note", "repaired")            # reads (quarantines) then writes a good file
    good = path.read_text()
    cli._quarantine_corrupt_state(path)       # a late reader that saw the old bad bytes
    assert path.read_text() == good and state_of(home)["my_note"] == "repaired"


def test_quarantine_inside_a_locked_writer_does_not_deadlock(home):
    (home / "state.json").write_text("{ not json")
    done = []
    t = threading.Thread(target=lambda: (cli.update_state(lambda s: s.update(x=1)), done.append(1)), daemon=True)
    t.start()
    t.join(10)
    assert done, "update_state deadlocked on a corrupt file"
    assert list(home.glob("state.json.corrupt-*"))


def test_every_documented_state_set_call_passes_its_type_check():
    """Run each `state-set` example found in the docs against DEFAULT_STATE types."""
    text = ""
    for path in [*REPO.glob("commands/*.md"), *REPO.glob("skills/**/*.md"), *REPO.glob("src/*.md")]:
        text += path.read_text().replace("\\\n", " ") + "\n"
    calls = re.findall(r"state-set(?: --merge)?((?: +(?:'[^']*'|\"[^\"]*\"|[^\s'\"<>\\`]+))+)", text)
    assert len(calls) >= 10
    import shlex

    checked = 0
    for call in calls:
        try:
            tokens = shlex.split(call)
        except ValueError:
            continue
        tokens = [t for t in tokens if t != "--merge"]
        for i in range(0, len(tokens) - 1, 2):
            key, raw = tokens[i], tokens[i + 1]
            if "<" in key or "<" in raw or "..." in raw or raw[:1] in "+-":
                continue
            found, default = cli._default_at(key.split("."))
            if not found:
                continue
            try:
                value = json.loads(raw)
            except ValueError:
                value = raw
            if isinstance(default, str) and not isinstance(value, str):
                value = raw
            cli._check_type(default, value, key)
            checked += 1
    assert checked >= 5


def test_increment_never_turns_unknown_data_into_a_counter(home):
    run_set("today_priorities", '["a", "b"]')
    with pytest.raises(SystemExit):
        run_set("today_priorities", "+1")
    assert state_of(home)["today_priorities"] == ["a", "b"]


def test_a_reader_that_loses_the_quarantine_race_reads_the_repaired_file(home, monkeypatch):
    path = home / "state.json"
    path.write_text("{ not json")
    real_read = Path.read_text
    calls = {"n": 0}

    def flaky(self, *a, **k):
        if self == path and calls["n"] == 0:
            calls["n"] += 1
            return "{ not json"  # the stale bytes this reader saw
        return real_read(self, *a, **k)

    # a writer repaired the file before the reader's quarantine ran
    path.write_text(json.dumps({"my_note": "repaired", "planning": {"calendar_auto_write": False}}))
    monkeypatch.setattr(Path, "read_text", flaky)
    s = cli._read_state()
    assert s["my_note"] == "repaired" and s["planning"]["calendar_auto_write"] is False
    assert not list(home.glob("state.json.corrupt-*"))


def test_documented_partial_writes_use_merge():
    """Replacing planning / one_on_one / project_focus drops fields the caller did
    not list (e.g. edit_lessons, meeting_catalog): every documented write merges."""
    for path in [*REPO.glob("commands/*.md"), REPO / "README.md"]:
        text = path.read_text().replace("\\\n", " ")
        for m in re.finditer(r"state-set( --merge)? (planning|one_on_one|project_focus) '", text):
            assert m.group(1), f"{path.name}: state-set {m.group(2)} without --merge"


def test_a_state_file_with_invalid_utf8_is_quarantined_not_a_crash(home):
    (home / "state.json").write_bytes(b'{"a": "\xff\xfe"')
    s = cli._read_state()
    assert set(DEFAULT_STATE) <= set(s)
    assert list(home.glob("state.json.corrupt-*"))
