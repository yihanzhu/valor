#!/usr/bin/env python3
"""Valor evidence store and state CLI.

Provides a clean interface for agents and users to interact with the evidence
SQLite database, session context, and state management.

Subcommands:
    context               Session-start context blob (JSON)
    routine-done          Record that a routine ran (typed process row)
    state-set             Patch state.json key-value pairs (+N for increments)
    state-migrate         Persist pending state.json schema migrations
    framework-slice       Extract career framework for configured levels + values
    setup-status          Check what setup steps are complete (JSON)
    framework-validate    Validate career_framework.md structure (JSON)
    add                   Record an evidence entry
    list                  List evidence entries with filters
    search                Full-text search on evidence statements
    export                Export evidence (markdown or JSON)
    stats                 Evidence totals, by-competency, this-week, by-agent
    status                Valor home, version, levels, coaching mode, integrations
    backup                Snapshot DB + state.json to ~/.valor/backups/ (keeps last 10;
                          also automatic before a migration and when >7 days old)
    schema-version        Show schema migration history
    feedback-add          Record feedback for a coaching annotation
    feedback-stats        Show feedback statistics
    weekly-summary-save   Persist a weekly reflection summary
    weekly-summary-list   List saved weekly summaries
    weekly-summary-get    Get a specific weekly summary by week-start date
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path.home() / ".valor" / "evidence.sqlite"
BACKUP_DIR = Path.home() / ".valor" / "backups"

# Backups kept per kind (evidence_*.sqlite, state_*.json); older ones are pruned.
BACKUP_KEEP = 10
# A write (add / weekly-summary-save) refreshes the backup once the newest one
# is older than this, so the store never goes long without a safety copy.
AUTO_BACKUP_MAX_AGE_DAYS = 7

STATE_SCHEMA_VERSION = 22

ROUTINE_SLOTS = ("briefing", "wrapup", "weekly", "prep")

# Activities that log a Valor routine having run, not work done. They're kept in
# the store (and in default list/export output) but excluded from competency
# counts, where they would otherwise swamp the real signal. Listed explicitly:
# a `*_completed` wildcard would also drop real work like investigation_completed.
# Routine rows are typed by COMMAND, not by a free string: `routine-done --slot X`
# writes the row with the activity below, so a new or misspelled completion string
# can never be counted as competency evidence. A new routine adds a slot here.
ROUTINE_ACTIVITIES = {
    "briefing": "morning_briefing_completed",
    "wrapup": "wrapup_completed",
    "weekly": "weekly_reflection_completed",
    "prep": "one_on_one_prep",
    "reflection": "performance_reflection_completed",
}
PROCESS_ACTIVITIES = tuple(ROUTINE_ACTIVITIES.values())
# Every other activity string the shipped commands and rules write with `add`.
# Substantive work: counted in competency stats. The docs test pins every literal
# `--activity` value in commands/ and rules/ to this set or to a routine slot.
AMBIENT_ACTIVITIES = (
    "code_written", "code_debugged", "investigation_completed",
    "documentation_updated", "cross_team_communication", "design_decision_made",
    "production_issue_resolved", "knowledge_shared", "process_improvement",
    "task_identified", "pr_review_own_scope", "pr_review_cross_team",
    "pr_review_console", "design_doc_written", "meeting_notes",
)
_PROCESS_PLACEHOLDERS = ",".join("?" * len(PROCESS_ACTIVITIES))

# How valor-prep may write this week's 1:1 entry. "off" = paste-ready text in
# chat only; "staging" = write it into the user's private staging doc (never the
# shared 1:1 doc); "approve" = write into the shared 1:1 doc only after the user
# approves the exact text in a live session. Doc history keeps every revision,
# so nothing unreviewed may ever reach the shared doc.
ONE_ON_ONE_WRITE_MODES = ("off", "staging", "approve")

VALID_COMPETENCIES = (
    "subject_matter",
    "industry_knowledge",
    "collaboration",
    "autonomy_scope",
    "leadership",
)

# Optional end-state for a deliverable evidence entry. Kept small on purpose:
# treating anything below live/validated as not-yet-shipped keeps optimistic
# wrap-up/briefing prose from being read as "in production" when evidence is
# later assembled into a review.
VALID_STATUSES = (
    "in_progress",
    "merged",
    "deployed",
    "live",
    "validated",
)

# Optional attribution: the author's role in the work, so a review draft can phrase
# ownership precisely instead of crediting the author with others' work or vice
# versa.
VALID_ROLES = (
    "led",
    "built",
    "co-built",
    "contributed",
    "advised",
    "decided-by-other",
)

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    activity TEXT NOT NULL,
    competency TEXT NOT NULL,
    evidence_statement TEXT NOT NULL,
    source_agent TEXT NOT NULL,
    created_at TEXT NOT NULL,
    metadata TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    evidence_id TEXT DEFAULT '',
    agent TEXT NOT NULL,
    feedback_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS weekly_summary (
    id TEXT PRIMARY KEY,
    week_start TEXT NOT NULL UNIQUE,
    week_end TEXT NOT NULL,
    summary TEXT NOT NULL,
    gaps TEXT DEFAULT '[]',
    narrative TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evidence_date ON evidence(date);
CREATE INDEX IF NOT EXISTS idx_evidence_competency ON evidence(competency);
CREATE INDEX IF NOT EXISTS idx_evidence_agent ON evidence(source_agent);
CREATE INDEX IF NOT EXISTS idx_weekly_start ON weekly_summary(week_start);
"""

MIGRATIONS: dict[int, str] = {
    2: """
-- Deduplicate weekly_summary rows, keeping the latest per week_start
DELETE FROM weekly_summary WHERE id NOT IN (
    SELECT id FROM (
        SELECT id, ROW_NUMBER() OVER (PARTITION BY week_start ORDER BY created_at DESC) AS rn
        FROM weekly_summary
    ) WHERE rn = 1
);
-- Recreate with UNIQUE constraint on week_start
CREATE TABLE IF NOT EXISTS weekly_summary_new (
    id TEXT PRIMARY KEY,
    week_start TEXT NOT NULL UNIQUE,
    week_end TEXT NOT NULL,
    summary TEXT NOT NULL,
    gaps TEXT DEFAULT '[]',
    narrative TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
INSERT OR IGNORE INTO weekly_summary_new SELECT * FROM weekly_summary;
DROP TABLE weekly_summary;
ALTER TABLE weekly_summary_new RENAME TO weekly_summary;
CREATE INDEX IF NOT EXISTS idx_weekly_start ON weekly_summary(week_start);
""",
    # v3: artifact-verification cache backing verify.py (the phantom-propagation
    # gate). DDL is mirrored in verify.py CLAIM_TABLE_DDL; both use CREATE TABLE
    # IF NOT EXISTS so whichever runs first wins. Keep the two in sync.
    3: """
CREATE TABLE IF NOT EXISTS claim_verifications (
    claim_hash        TEXT PRIMARY KEY,
    claim_type        TEXT NOT NULL,
    identifier        TEXT NOT NULL,
    verified          INTEGER,
    last_verdict      TEXT,
    last_checked      TEXT,
    last_counted_date TEXT,
    miss_count        INTEGER NOT NULL DEFAULT 0,
    day_count         INTEGER NOT NULL DEFAULT 0,
    frozen            INTEGER NOT NULL DEFAULT 0,
    resolved_at       TEXT,
    first_seen        TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    metadata          TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_claim_verif_type ON claim_verifications(claim_type);
CREATE INDEX IF NOT EXISTS idx_claim_verif_frozen ON claim_verifications(frozen);
CREATE INDEX IF NOT EXISTS idx_claim_verif_verdict ON claim_verifications(last_verdict);
""",
    # v4: optional status + role on evidence entries. status curbs end-state
    # overclaim; role curbs misattribution when evidence is assembled into a review.
    # Additive and forward-only — a fresh DB reaches these by applying v1->v4 in
    # order, so (like claim_verifications in v3) the columns arrive via migration,
    # not SCHEMA_V1. Existing rows backfill to ''.
    4: """
ALTER TABLE evidence ADD COLUMN status TEXT NOT NULL DEFAULT '';
ALTER TABLE evidence ADD COLUMN role TEXT NOT NULL DEFAULT '';
""",
    # v5: optional company-value + AI-adoption-tier tags on evidence entries, so a
    # review draft maps evidence -> value / tier from a stored signal instead of
    # re-inferring it every time. Unlike status/role these are NOT a fixed enum —
    # company values and AI tiers are defined in the user's own career_framework.md
    # and vary per user, so they're stored as free text. Additive, forward-only;
    # existing rows backfill to ''.
    5: """
ALTER TABLE evidence ADD COLUMN value TEXT NOT NULL DEFAULT '';
ALTER TABLE evidence ADD COLUMN ai_tier TEXT NOT NULL DEFAULT '';
""",
}


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_V1)

    current = conn.execute(
        "SELECT MAX(version) as v FROM schema_version"
    ).fetchone()["v"]
    if current is None:
        conn.execute(
            "INSERT INTO schema_version VALUES (?, ?)",
            (1, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
        current = 1
    elif any(version > current for version in MIGRATIONS):
        # An existing store is about to migrate: snapshot it first so a bad
        # migration is recoverable. A brand-new DB has nothing to save.
        _auto_backup(conn, reason=f"before migrating from v{current}")

    for version in sorted(MIGRATIONS.keys()):
        if version > current:
            conn.executescript(MIGRATIONS[version])
            conn.execute(
                "INSERT INTO schema_version VALUES (?, ?)",
                (version, datetime.now(timezone.utc).isoformat()),
            )
            conn.commit()
            print(f"Applied migration v{version}", file=sys.stderr)


def parse_competency(value: str) -> str:
    if value not in VALID_COMPETENCIES:
        valid = ", ".join(VALID_COMPETENCIES)
        raise argparse.ArgumentTypeError(
            f"invalid competency '{value}' (choose from: {valid})"
        )
    return value


def parse_ymd_date(value: str) -> str:
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise argparse.ArgumentTypeError("date must be in YYYY-MM-DD format") from exc


def iso_week_bounds(day: date | None = None) -> tuple[str, str]:
    current_day = day or datetime.now().date()
    week_start = current_day - timedelta(days=current_day.weekday())
    week_end = week_start + timedelta(days=7)
    return week_start.isoformat(), week_end.isoformat()


def _local_today() -> date:
    """Today on the user's LOCAL calendar (what cmd_add/cmd_stats/cmd_context use)."""
    return datetime.now().astimezone().date()


def validate_add_args(args: argparse.Namespace) -> None:
    if args.competency not in VALID_COMPETENCIES:
        valid = ", ".join(VALID_COMPETENCIES)
        raise ValueError(f"invalid competency '{args.competency}' (choose from: {valid})")
    if args.date is not None:
        parse_ymd_date(args.date)
    # status/role are optional (None/'' allowed). Validate only when supplied, and
    # do it here too — not just via argparse `choices` — so direct
    # cmd_add(Namespace(...)) callers (agents, tests) are checked, mirroring how
    # competency is validated in both places.
    status = getattr(args, "status", None)
    if status not in (None, "") and status not in VALID_STATUSES:
        valid = ", ".join(VALID_STATUSES)
        raise ValueError(f"invalid status '{status}' (choose from: {valid})")
    role = getattr(args, "role", None)
    if role not in (None, "") and role not in VALID_ROLES:
        valid = ", ".join(VALID_ROLES)
        raise ValueError(f"invalid role '{role}' (choose from: {valid})")


def cmd_routine_done(args: argparse.Namespace) -> None:
    """Record that a Valor routine ran (briefing, wrap-up, ...). The row is typed
    by the slot, so it is always a process row and never competency evidence."""
    if args.slot not in ROUTINE_ACTIVITIES:
        raise ValueError(f"invalid slot '{args.slot}' (choose from: {', '.join(ROUTINE_ACTIVITIES)})")
    cmd_add(argparse.Namespace(
        activity=ROUTINE_ACTIVITIES[args.slot],
        competency=args.competency,
        statement=args.statement,
        agent=args.agent or f"valor-{args.slot}",
        date=args.date,
        metadata=args.metadata,
        status=None, role=None, value=None, ai_tier=None,
        _from_routine_done=True,
    ))


def cmd_add(args: argparse.Namespace) -> None:
    validate_add_args(args)
    if not getattr(args, "_from_routine_done", False):
        if args.activity in PROCESS_ACTIVITIES:
            print(f"[valor] '{args.activity}' logs a routine run: use "
                  f"`routine-done --slot <slot>` instead of `add --activity`.", file=sys.stderr)
        elif args.activity not in AMBIENT_ACTIVITIES:
            print(f"[valor] note: '{args.activity}' is not a known activity. It counts as "
                  f"work done; if it logs a routine run, use `routine-done --slot`.", file=sys.stderr)
    conn = get_conn()
    ensure_schema(conn)
    now = datetime.now(timezone.utc)
    # Default to the user's LOCAL calendar day so evidence lands in the same
    # "today"/"this week" window used by cmd_stats and cmd_context (both local).
    target_date = (
        parse_ymd_date(args.date)
        if args.date
        else now.astimezone().strftime("%Y-%m-%d")
    )

    existing = conn.execute(
        "SELECT id FROM evidence WHERE date = ? AND activity = ? "
        "AND source_agent = ? AND evidence_statement = ?",
        (target_date, args.activity, args.agent, args.statement),
    ).fetchone()
    if existing:
        conn.close()
        print(json.dumps({
            "status": "skipped",
            "reason": "duplicate",
            "existing_id": existing["id"],
            "activity": args.activity,
        }))
        return

    entry_id = str(uuid.uuid4())
    # Explicit column list (not positional VALUES) so the v4 status/role and v5
    # value/ai_tier columns append cleanly. getattr(...) or "" keeps existing
    # callers that never set the fields (older Namespaces) working, storing '' to
    # match the column default.
    conn.execute(
        "INSERT INTO evidence "
        "(id, date, activity, competency, evidence_statement, source_agent, "
        "created_at, metadata, status, role, value, ai_tier) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            entry_id,
            target_date,
            args.activity,
            args.competency,
            args.statement,
            args.agent,
            now.isoformat(),
            json.dumps(args.metadata or {}),
            getattr(args, "status", None) or "",
            getattr(args, "role", None) or "",
            getattr(args, "value", None) or "",
            getattr(args, "ai_tier", None) or "",
        ),
    )
    conn.commit()
    conn.close()
    _maybe_auto_backup()
    print(json.dumps({"status": "ok", "id": entry_id, "activity": args.activity}))


def cmd_list(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)

    conditions: list[str] = []
    params: list = []

    if getattr(args, "today", False):
        # Exactly today (local calendar day). `--days 1` also returns yesterday.
        conditions.append("date = ?")
        params.append(_local_today().isoformat())
    if args.days:
        # Cut off in the user's LOCAL calendar, matching cmd_add/cmd_stats/
        # cmd_context (all local). SQLite's date('now',...) is UTC, which near
        # local midnight would drop a local "today"/"yesterday" entry.
        cutoff = (_local_today() - timedelta(days=args.days)).isoformat()
        conditions.append("date >= ?")
        params.append(cutoff)
    if getattr(args, "from_date", None):
        conditions.append("date >= ?")
        params.append(args.from_date)
    if getattr(args, "to_date", None):
        conditions.append("date <= ?")
        params.append(args.to_date)
    if args.competency:
        conditions.append("competency = ?")
        params.append(args.competency)
    if getattr(args, "activity", None):
        conditions.append("activity = ?")
        params.append(args.activity)

    query = "SELECT * FROM evidence"
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY date DESC, created_at DESC"
    if args.limit:
        query += " LIMIT ?"
        params.append(args.limit)

    rows = conn.execute(query, params).fetchall()
    conn.close()
    if args.limit and len(rows) == args.limit:
        # Hitting the cap usually means rows were cut off; say so instead of
        # letting a caller treat a partial window as complete.
        print(f"[valor] warning: list truncated at {args.limit} rows; "
              "pass --limit 0 for all", file=sys.stderr)
    entries = [dict(r) for r in rows]
    print(json.dumps(entries, indent=2))


def _competency_counts(conn: sqlite3.Connection, start: str, end_exclusive: str) -> dict[str, int]:
    """Substantive (non-process) entries per competency for start <= date < end."""
    rows = conn.execute(
        "SELECT competency, COUNT(*) as cnt FROM evidence "
        "WHERE date >= ? AND date < ? "
        f"AND activity NOT IN ({_PROCESS_PLACEHOLDERS}) "
        "GROUP BY competency ORDER BY cnt DESC",
        (start, end_exclusive, *PROCESS_ACTIVITIES),
    ).fetchall()
    return {r["competency"]: r["cnt"] for r in rows}


def cmd_stats(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    week_start, week_end = iso_week_bounds()

    total = conn.execute("SELECT COUNT(*) as c FROM evidence").fetchone()["c"]
    process_count = conn.execute(
        f"SELECT COUNT(*) as c FROM evidence WHERE activity IN ({_PROCESS_PLACEHOLDERS})",
        PROCESS_ACTIVITIES,
    ).fetchone()["c"]

    # Competency breakdowns count substantive rows only (see PROCESS_ACTIVITIES).
    by_competency = conn.execute(
        "SELECT competency, COUNT(*) as cnt FROM evidence "
        f"WHERE activity NOT IN ({_PROCESS_PLACEHOLDERS}) "
        "GROUP BY competency ORDER BY cnt DESC",
        PROCESS_ACTIVITIES,
    ).fetchall()

    this_week = _competency_counts(conn, week_start, week_end)

    by_agent = conn.execute(
        "SELECT source_agent, COUNT(*) as cnt FROM evidence "
        "GROUP BY source_agent ORDER BY cnt DESC"
    ).fetchall()

    recent = conn.execute(
        "SELECT date, activity, competency, evidence_statement "
        "FROM evidence ORDER BY created_at DESC LIMIT 5"
    ).fetchall()

    conn.close()

    result = {
        "total_entries": total,
        "process_count": process_count,
        "by_competency": {r["competency"]: r["cnt"] for r in by_competency},
        "this_week": this_week,
        "by_agent": {r["source_agent"]: r["cnt"] for r in by_agent},
        "recent": [dict(r) for r in recent],
    }
    print(json.dumps(result, indent=2))


def _backup_now(conn: sqlite3.Connection | None = None) -> tuple[Path, list[Path]]:
    """Snapshot the evidence DB (and state.json) into BACKUP_DIR.

    Uses SQLite's online backup API rather than a file copy, so the snapshot is
    consistent even if another process is writing. `conn` backs up that open
    connection's DB (ensure_schema passes the one it is about to migrate);
    otherwise DB_PATH is opened. Keeps the newest BACKUP_KEEP of each kind.
    Returns (db_backup_path, removed_paths).
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = BACKUP_DIR / f"evidence_{ts}.sqlite"
    src = conn if conn is not None else sqlite3.connect(str(DB_PATH))
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close()
        if conn is None:
            src.close()

    state_path = VALOR_HOME / "state.json"
    if state_path.exists():
        shutil.copy2(str(state_path), str(BACKUP_DIR / f"state_{ts}.json"))

    removed: list[Path] = []
    for pattern in ("evidence_*.sqlite", "state_*.json"):
        backups = sorted(BACKUP_DIR.glob(pattern))
        for old in backups[:-BACKUP_KEEP]:
            old.unlink()
            removed.append(old)
    return dest, removed


def _newest_backup_age_days() -> float | None:
    """Age in days of the newest evidence backup (by its filename stamp), or
    None when there is none."""
    newest: datetime | None = None
    for path in BACKUP_DIR.glob("evidence_*.sqlite"):
        try:
            stamp = datetime.strptime(path.stem[len("evidence_"):], "%Y%m%d_%H%M%S")
        except ValueError:
            continue
        if newest is None or stamp > newest:
            newest = stamp
    if newest is None:
        return None
    return (datetime.now() - newest).total_seconds() / 86400


def _auto_backup(conn: sqlite3.Connection | None = None, reason: str = "") -> None:
    """Best-effort automatic backup: a failure is reported on stderr and never
    breaks the command that triggered it (stdout stays the command's JSON)."""
    try:
        dest, _ = _backup_now(conn)
        print(f"[valor] backed up evidence to {dest.name} ({reason})", file=sys.stderr)
    except Exception as exc:
        print(f"[valor] warning: automatic backup failed ({reason}): {exc}",
              file=sys.stderr)


def _maybe_auto_backup() -> None:
    """Back up when the newest backup is older than AUTO_BACKUP_MAX_AGE_DAYS
    (or missing). Called after writes; never raises."""
    try:
        if not DB_PATH.exists():
            return
        age = _newest_backup_age_days()
        if age is not None and age < AUTO_BACKUP_MAX_AGE_DAYS:
            return
    except Exception:
        return
    _auto_backup(reason="no backup yet" if age is None
                 else f"newest backup is {age:.0f} days old")


def cmd_backup(args: argparse.Namespace) -> None:
    if not DB_PATH.exists():
        print("No database to back up.")
        return
    dest, removed = _backup_now()
    print(f"Backed up to {dest}")
    for old in removed:
        print(f"Removed old backup: {old.name}")


def cmd_search(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    pattern = f"%{args.query}%"
    query = (
        "SELECT * FROM evidence "
        "WHERE evidence_statement LIKE ? "
        "ORDER BY date DESC, created_at DESC"
    )
    params: list = [pattern]
    if args.limit:
        query += " LIMIT ?"
        params.append(args.limit)
    rows = conn.execute(query, params).fetchall()
    conn.close()
    entries = [dict(r) for r in rows]
    print(json.dumps(entries, indent=2))


def cmd_export(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)

    conditions: list[str] = []
    params: list = []

    if getattr(args, "today", False):
        conditions.append("date = ?")
        params.append(_local_today().isoformat())
    if getattr(args, "days", None):
        # Local-calendar cutoff (see cmd_list): keep --days consistent with the
        # local day used by cmd_add, not SQLite's UTC date('now', ...).
        cutoff = (_local_today() - timedelta(days=args.days)).isoformat()
        conditions.append("date >= ?")
        params.append(cutoff)
    if getattr(args, "from_date", None):
        conditions.append("date >= ?")
        params.append(args.from_date)
    if getattr(args, "to_date", None):
        conditions.append("date <= ?")
        params.append(args.to_date)
    if getattr(args, "competency", None):
        conditions.append("competency = ?")
        params.append(args.competency)
    if getattr(args, "exclude_process", False):
        conditions.append(f"activity NOT IN ({_PROCESS_PLACEHOLDERS})")
        params.extend(PROCESS_ACTIVITIES)

    query = "SELECT * FROM evidence"
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY date DESC, created_at DESC"

    rows = conn.execute(query, params).fetchall()
    conn.close()
    entries = [dict(r) for r in rows]

    if args.format == "json":
        print(json.dumps(entries, indent=2))
    elif args.format == "markdown":
        if not entries:
            print("_No evidence entries._")
            return
        by_date: dict[str, list[dict]] = {}
        for e in entries:
            by_date.setdefault(e["date"], []).append(e)
        for day, group in by_date.items():
            print(f"## {day}\n")
            for e in group:
                line = f"- **{e['competency']}** ({e['activity']}): {e['evidence_statement']}"
                # v4/v5: show attribution/end-state and value/AI-tier inline, only
                # when set, so old entries (blank fields) render exactly as before.
                tags = []
                if e.get("role"):
                    tags.append(f"role: {e['role']}")
                if e.get("status"):
                    tags.append(f"status: {e['status']}")
                if e.get("value"):
                    tags.append(f"value: {e['value']}")
                if e.get("ai_tier"):
                    tags.append(f"ai_tier: {e['ai_tier']}")
                if tags:
                    line += " — " + " · ".join(tags)
                print(line)
            print()


def _resolve_version() -> str:
    """Determine Valor version from VERSION file or state.json."""
    for candidate in [
        Path(__file__).resolve().parent / "VERSION",
        Path(__file__).resolve().parent.parent / "VERSION",
    ]:
        if candidate.exists():
            return candidate.read_text().strip()
    state_path = Path.home() / ".valor" / "state.json"
    if state_path.exists():
        state = json.loads(state_path.read_text())
        v = state.get("installed_version", "")
        if v:
            return v
    return "unknown"


def cmd_status(args: argparse.Namespace) -> None:
    valor_home = Path.home() / ".valor"
    state_path = valor_home / "state.json"

    status: dict = {"valor_home": str(valor_home)}
    status["version"] = _resolve_version()

    if state_path.exists():
        state = json.loads(state_path.read_text())
        status["current_level"] = state.get("current_level", "")
        status["target_level"] = state.get("target_level", "")
        status["ceiling_level"] = state.get("ceiling_level", "")
        status["coaching_mode"] = state.get("coaching_mode", "ambient")
        status["installed_version"] = state.get("installed_version", "")
        status["installed_at"] = state.get("installed_at", "")
        status["integrations"] = state.get("integrations", {})
    else:
        status["state"] = "not initialized (run install.sh)"

    if DB_PATH.exists():
        conn = get_conn()
        ensure_schema(conn)
        total = conn.execute("SELECT COUNT(*) as c FROM evidence").fetchone()["c"]
        week_start, week_end = iso_week_bounds()
        this_week = conn.execute(
            "SELECT COUNT(*) as c FROM evidence WHERE date >= ? AND date < ?",
            (week_start, week_end),
        ).fetchone()["c"]
        conn.close()
        status["evidence"] = {"total": total, "this_week": this_week}
    else:
        status["evidence"] = {"total": 0, "this_week": 0}

    print(json.dumps(status, indent=2))


def cmd_feedback_add(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    entry_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    conn.execute(
        "INSERT INTO feedback (id, evidence_id, agent, feedback_type, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (entry_id, args.evidence_id or "", args.agent, args.type, now),
    )
    conn.commit()
    conn.close()
    print(json.dumps({"status": "ok", "id": entry_id, "type": args.type}))


def cmd_feedback_stats(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    where = "WHERE agent = ?" if args.agent else ""
    params = (args.agent,) if args.agent else ()
    rows = conn.execute(
        f"SELECT feedback_type, COUNT(*) as cnt FROM feedback {where} "
        "GROUP BY feedback_type",
        params,
    ).fetchall()
    conn.close()
    print(json.dumps({r["feedback_type"]: r["cnt"] for r in rows}, indent=2))


def cmd_weekly_summary_save(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    entry_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    # Competency counts come from the evidence table, not the caller, so they use
    # the same substantive-only rule as `stats`. The window is the given week,
    # capped at 7 days so an exclusive (Monday) --week-end can't leak a day in.
    start = datetime.strptime(args.week_start, "%Y-%m-%d").date()
    end = datetime.strptime(args.week_end, "%Y-%m-%d").date()
    end_exclusive = min(end + timedelta(days=1), start + timedelta(days=7))
    counts = {c: 0 for c in VALID_COMPETENCIES}
    counts.update(_competency_counts(conn, start.isoformat(), end_exclusive.isoformat()))
    summary = args.summary if args.summary is not None else {}
    if isinstance(summary, dict):
        # Caller-supplied counts are overridden; any other keys (notes) are kept.
        summary = {**summary, **counts}
    # A free-text (non-object) summary from an older caller is stored as given.
    # Always JSON-encode on write to mirror the json.loads on read (get/list);
    # a passthrough for str inputs stored raw text that then crashed the reader.
    summary_data = json.dumps(summary)
    gaps_data = json.dumps(args.gaps)
    conn.execute(
        "INSERT INTO weekly_summary "
        "(id, week_start, week_end, summary, gaps, narrative, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(week_start) DO UPDATE SET "
        "week_end=excluded.week_end, summary=excluded.summary, "
        "gaps=excluded.gaps, narrative=excluded.narrative, "
        "created_at=excluded.created_at",
        (entry_id, args.week_start, args.week_end, summary_data, gaps_data,
         args.narrative or "", now),
    )
    conn.commit()
    conn.close()
    _maybe_auto_backup()
    print(json.dumps({"status": "ok", "id": entry_id, "week_start": args.week_start}))


def cmd_weekly_summary_list(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT * FROM weekly_summary ORDER BY week_start DESC LIMIT ?",
        (args.limit,),
    ).fetchall()
    conn.close()
    entries = []
    for r in rows:
        entry = dict(r)
        entry["summary"] = json.loads(entry["summary"])
        entry["gaps"] = json.loads(entry["gaps"])
        entries.append(entry)
    print(json.dumps(entries, indent=2))


def cmd_weekly_summary_get(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    row = conn.execute(
        "SELECT * FROM weekly_summary WHERE week_start = ?",
        (args.week_start,),
    ).fetchone()
    conn.close()
    if not row:
        print(json.dumps({"status": "not_found", "week_start": args.week_start}))
        return
    entry = dict(row)
    entry["summary"] = json.loads(entry["summary"])
    entry["gaps"] = json.loads(entry["gaps"])
    print(json.dumps(entry, indent=2))


VALOR_HOME = Path.home() / ".valor"


# --- state.json: ONE source of defaults ------------------------------------
# Every key a fresh state.json holds, with its default. The installers
# (install.sh, /valor-setup) do not carry a copy: they call `state-migrate`,
# which fills this in. Add a base key here and nowhere else.
#
# Per-key history lives in docs/ and git blame; the shape is what matters:
#   planning        day-planning config read by plan.py (calendar_auto_write is
#                   the write kill switch; reads are gated by integrations.calendar)
#   one_on_one      the user's 1:1 doc config (write_mode is normalised to a safe
#                   value; an unknown value never widens write access)
#   project_focus   opt-in project customisation read by focus.py
#   prioritization  this week's goals; standing_rules is a SEPARATE top-level key
#                   so the weekly goal refresh can never drop it
DEFAULT_STATE: dict = {
    "state_schema_version": 0,  # stamped to STATE_SCHEMA_VERSION on migrate
    "current_level": "",
    "target_level": "",
    "ceiling_level": "",
    "last_briefing_date": "",
    "last_briefing_timestamp": "",
    "briefing_count": 0,
    "coaching_mode": "ambient",
    "user_work_areas": [],
    "user_work_areas_pinned": [],
    "github_owner": "",
    "jira_projects": [],
    # Nothing is assumed connected: github is detected by the installer, and
    # /valor-setup confirms jira and calendar before turning them on.
    "integrations": {"github": False, "jira": False, "calendar": False, "news": True},
    "last_update_check": "",
    "update_check_interval_hours": 24,
    "verification": {"enabled": True, "escalation_threshold": 3, "ttl_overrides": {}},
    "escalate_in_one_on_one": [],
    "planning": {
        "calendar_auto_write": True,
        "workday_start": "09:00",
        "workday_end": "18:00",
        "deep_min_hours": 2.0,
        "post_meeting_break_minutes": 15,
        "block_granularity_minutes": 15,
        "morning_buffer_minutes": 0,
        "pre_meeting_prep_minutes": 30,
    },
    "one_on_one": {
        "doc": "", "format_notes": "", "write_mode": "off", "staging_doc": "",
        "edit_lessons": [],
    },
    "project_focus": {
        "enabled": False,
        "mode": "meeting_derived",
        "current": "",
        "flip": "after_sync",
        "syncs": [],
        "auto_sync_prep": False,
        "parked_projects": [],
        "meeting_catalog": [],
    },
    "prioritization": {
        "week_goals": [],
        "week_start": "",
        "goals_source": "",
        "completed_goals": [],
    },
    "standing_rules": [],
    "routines": {},
    "manager": None,
    "host": None,
    "ooo_dates": [],
    "muted_ids": [],
}

# Dicts filled as a whole (never key by key): a partial user value is kept.
_ATOMIC_DICTS = ("integrations",)
# Safety switches: a non-boolean value (e.g. the string "false", which is truthy)
# falls back to the safe side. path -> value used when the stored one is not a bool.
_BOOLEAN_SWITCHES = {
    ("planning", "calendar_auto_write"): False,
    ("verification", "enabled"): True,
    ("project_focus", "enabled"): False,
    ("project_focus", "auto_sync_prep"): False,
}
_INTEGRATION_NAMES = ("github", "jira", "calendar", "news")
# Keys retired in later schema versions, pruned by the migrator.
_RETIRED_KEYS = {"project_focus": ("sync_scan_interval_days", "last_sync_scan", "meeting_baseline")}


def _fill_defaults(state: dict, defaults: dict, atomic: tuple = ()) -> None:
    """Add missing keys from `defaults`, replacing a wrong-typed dict or list with
    the default. Never overwrites a user's valid value."""
    for key, default in defaults.items():
        if key not in state:
            state[key] = copy.deepcopy(default)
        elif isinstance(default, dict) and not isinstance(state[key], dict):
            state[key] = copy.deepcopy(default)
        elif isinstance(default, list) and not isinstance(state[key], list):
            state[key] = copy.deepcopy(default)
        elif isinstance(default, dict) and key not in atomic and default:
            _fill_defaults(state[key], default)


def _migrate_state_in_memory(state: dict) -> dict:
    """Return state with current-schema keys ensured.

    Fills every key of DEFAULT_STATE, prunes keys retired in later schema
    versions, and normalises the safety switches. Never overwrites a valid
    user-set value. Idempotent -- safe to call on already-migrated state.
    """
    # A section that is present but not an object (e.g. "planning": false) is
    # being replaced by the defaults; its safety switches must then take the SAFE
    # value, not the fresh-install default.
    broken = {sec for (sec, _k) in _BOOLEAN_SWITCHES
              if sec in state and not isinstance(state[sec], dict)}
    _fill_defaults(state, DEFAULT_STATE, atomic=_ATOMIC_DICTS)
    for (section, key), safe in _BOOLEAN_SWITCHES.items():
        if section in broken:
            state[section][key] = safe
    for section, keys in _RETIRED_KEYS.items():
        for k in keys:
            state[section].pop(k, None)
    if state["one_on_one"].get("write_mode") not in ONE_ON_ONE_WRITE_MODES:
        state["one_on_one"]["write_mode"] = "off"
    for (section, key), safe in _BOOLEAN_SWITCHES.items():
        if not isinstance(state[section].get(key), bool):
            state[section][key] = safe
    intg = state["integrations"]
    for name in _INTEGRATION_NAMES:
        if name in intg and not isinstance(intg[name], bool):
            intg[name] = False  # fail closed: "false" must not switch a tool on
    state["state_schema_version"] = STATE_SCHEMA_VERSION
    return state


def _quarantine_corrupt_state(state_path: Path) -> bool:
    """Move a corrupt state.json aside (timestamped) instead of overwriting it.

    A subsequent write would otherwise persist all-defaults over the user's
    profile. Renaming preserves the data for hand-recovery AND removes the file
    from the read path, so it is never re-quarantined. Best-effort: a failed
    move must not crash the caller, which still needs a usable state. Returns
    True when it moved the file; False when the file was repaired (or vanished)
    in the meantime, so the caller must read it again.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = state_path.with_name(f"{state_path.name}.corrupt-{stamp}")
    try:
        # Under the lock, and only if the file is STILL corrupt: a writer may have
        # repaired it since this reader saw the bad bytes.
        with _state_lock():
            try:
                json.loads(state_path.read_text())
                return False
            except OSError:
                return False
            except ValueError:
                pass
            state_path.replace(backup)
        print(
            f"[valor] state.json was unreadable (corrupt JSON); quarantined to "
            f"{backup.name} and starting from a fresh default.",
            file=sys.stderr,
        )
        return True
    except OSError:
        return False


def _read_state() -> dict:
    state_path = VALOR_HOME / "state.json"
    for attempt in range(3):
        try:
            raw = state_path.read_text(errors="replace")  # bad bytes -> corrupt-JSON path
        except OSError:
            # Genuinely missing/unreadable -> start clean. cmd_context runs at every
            # session start, so a hard crash here would brick the whole agent rule.
            return _migrate_state_in_memory({})
        try:
            state = json.loads(raw)
            if not isinstance(state, dict):
                state = {}
            break
        except json.JSONDecodeError:
            # The file exists but is corrupt. Atomic writes (_write_state) make a
            # torn read impossible, so this is real on-disk damage. Returning {} and
            # letting the next write persist all-defaults would SILENTLY destroy the
            # user's profile -- quarantine the file first so nothing is lost.
            if _quarantine_corrupt_state(state_path):
                state = {}
                break
            # Not moved: a writer repaired (or removed) it since we read it. Read again.
    else:
        state = {}
    return _migrate_state_in_memory(state)


def _on_disk_state_version(state_path: Path) -> int | None:
    """state_schema_version of the state.json on disk (0 when the file predates
    the key), or None when there is no readable file to migrate."""
    try:
        on_disk = json.loads(state_path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(on_disk, dict):
        return None
    version = on_disk.get("state_schema_version", 0)
    return version if isinstance(version, int) else 0


_lock_depth = threading.local()


@contextlib.contextmanager
def _state_lock():
    """Exclusive lock around a state.json read-modify-write, so two sessions
    cannot lose each other's changes. Re-entrant within a thread. Where fcntl is
    unavailable (native Windows) it is a no-op: concurrent writers there can
    still lose an update, though each write itself stays atomic."""
    depth = getattr(_lock_depth, "n", 0)
    if depth:
        _lock_depth.n = depth + 1
        try:
            yield
        finally:
            _lock_depth.n -= 1
        return
    try:
        import fcntl
    except ImportError:
        yield
        return
    VALOR_HOME.mkdir(parents=True, exist_ok=True)
    with open(VALOR_HOME / ".state.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _lock_depth.n = 1
        try:
            yield
        finally:
            _lock_depth.n = 0
            fcntl.flock(lock, fcntl.LOCK_UN)


def _write_state(state: dict) -> None:
    """THE writer of state.json (focus.py and the installers go through it too).

    Atomic: a unique temp file in the same folder, then one rename, so a killed
    process never leaves a half-written file and two writers never share a temp
    name. Callers that read-modify-write do it inside update_state()."""
    state_path = VALOR_HOME / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # _read_state migrates in memory; this write is what persists a pending
    # migration over the user's standing rules, goals and meeting catalog.
    # Snapshot the old file first, as ensure_schema does for the DB.
    on_disk_version = _on_disk_state_version(state_path)
    if on_disk_version is not None and on_disk_version < STATE_SCHEMA_VERSION:
        _auto_backup(reason=f"before migrating state from v{on_disk_version}")
    fd, tmp = tempfile.mkstemp(dir=state_path.parent, prefix="state.json.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(state, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, state_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def update_state(mutate) -> dict:
    """Read (migrated) state, let `mutate(state)` change it, write it back, all
    under the state lock. Returns the new state."""
    with _state_lock():
        state = _read_state()
        mutate(state)
        _migrate_state_in_memory(state)  # a replaced object is completed before it is stored
        _write_state(state)
        return state


def _raw_state_on_disk() -> dict:
    """state.json exactly as stored (no migration); {} when missing or unreadable."""
    try:
        raw = json.loads((VALOR_HOME / "state.json").read_text())
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def cmd_state_migrate(args: argparse.Namespace) -> None:
    """Persist any pending state.json schema migrations (idempotent).

    Reads state (which auto-migrates in memory), then writes it back so the
    on-disk file matches the current schema. This is also how a fresh install
    gets its state.json: every default lives in DEFAULT_STATE.

    --integrations JSON  seed the detected integrations (e.g. {"github": true}),
                         but only when the file has none stored yet.
    --installed-version V  stamp installed_version / installed_at.
    """
    detected = None
    if getattr(args, "integrations", None):
        try:
            detected = json.loads(args.integrations)
        except ValueError:
            print("Error: --integrations must be a JSON object", file=sys.stderr)
            sys.exit(1)
        if not isinstance(detected, dict) or not all(
            k in _INTEGRATION_NAMES and isinstance(v, bool) for k, v in detected.items()
        ):
            print("Error: --integrations takes booleans for github/jira/calendar/news",
                  file=sys.stderr)
            sys.exit(1)

    def mutate(state: dict) -> None:
        if detected is not None and not _raw_integrations_present:
            state["integrations"] = {**DEFAULT_STATE["integrations"], **detected}
        if getattr(args, "installed_version", None):
            state["installed_version"] = args.installed_version
            state["installed_at"] = datetime.now().isoformat(timespec="seconds")

    with _state_lock():
        raw_intg = _raw_state_on_disk().get("integrations")
        _raw_integrations_present = isinstance(raw_intg, dict) and bool(raw_intg)
        state = _read_state()
        mutate(state)
        _write_state(state)
    print(json.dumps({
        "status": "ok",
        "state_schema_version": state.get("state_schema_version"),
    }))


def _import_verify():
    """Locate the co-located verify module in either layout.

    Installed: both files sit flat in ~/.valor (script dir on sys.path).
    Repo/tests: importable as src.verify (shares the test's module object so
    monkeypatched paths apply).
    """
    try:
        import verify
        return verify
    except ImportError:
        pass
    try:
        import src.verify as verify
        return verify
    except ImportError:
        return None


def _claims_summary_for_context() -> dict:
    """Open-claims worklist for session start. Read-only and failure-isolated:
    a broken/missing verify module must never brick `context`."""
    try:
        verify = _import_verify()
        if verify is None:
            return {"open_count": 0, "unavailable": True}
        return verify.context_claims_summary()
    except Exception:
        return {"open_count": 0, "unavailable": True}


def _backup_age_for_context() -> float | None:
    """Failure-isolated like the claims summary: never brick `context`."""
    try:
        age = _newest_backup_age_days()
        return None if age is None else round(age, 1)
    except Exception:
        return None


def cmd_context(args: argparse.Namespace) -> None:
    state = _read_state()
    now = datetime.now().astimezone()
    weekday = now.weekday()  # 0=Monday ... 6=Sunday
    hour = now.hour
    today_str = now.strftime("%Y-%m-%d")
    is_weekday = weekday < 5

    # --- Levels ---
    levels = {
        "current": state.get("current_level", ""),
        "target": state.get("target_level", ""),
        "ceiling": state.get("ceiling_level", ""),
    }

    # --- Out-of-office suppression ---
    # The briefing records the full-day OOO dates it sees on the calendar (this
    # command is offline, so it can't read the calendar itself). On a recorded OOO
    # day we don't offer the briefing/wrapup/weekly at all, and the briefing/wrapup
    # short-circuit. Weekends are already excluded via is_weekday.
    ooo_dates = sorted({d for d in (state.get("ooo_dates") or []) if isinstance(d, str)})
    ooo_today = today_str in ooo_dates
    available_today = is_weekday and not ooo_today

    # --- Briefing auto-trigger ---
    suggest_before = state.get("briefing_suggest_before", 11)
    last_briefing = state.get("last_briefing_date", "") or ""
    suggest_briefing = available_today and hour < suggest_before and last_briefing != today_str

    # --- Wrapup auto-trigger ---
    suggest_after = state.get("wrapup_suggest_after", 16)
    last_wrapup = state.get("last_wrapup_date", "") or ""
    suggest_wrapup = available_today and hour >= suggest_after and last_wrapup != today_str

    # --- Weekly auto-trigger ---
    iso_year, iso_week_num, _ = now.date().isocalendar()
    current_iso_week = f"{iso_year}-W{iso_week_num:02d}"
    last_reflection_week = state.get("last_reflection_week", "") or ""
    suggest_weekly = weekday == 4 and not ooo_today and last_reflection_week != current_iso_week

    # --- Update check ---
    update_interval = state.get("update_check_interval_hours", 24)
    last_update = state.get("last_update_check", "") or ""
    update_check_due = False
    if update_interval > 0:
        if not last_update:
            update_check_due = True
        else:
            try:
                last_ts = datetime.fromisoformat(last_update)
                if last_ts.tzinfo is None:  # tolerate a tz-naive stored stamp
                    last_ts = last_ts.replace(tzinfo=now.tzinfo)
                elapsed_hours = (now - last_ts).total_seconds() / 3600
                update_check_due = elapsed_hours >= update_interval
            except (ValueError, TypeError):
                update_check_due = True

    # --- Briefing metadata ---
    briefing_count = state.get("briefing_count", 0)
    if briefing_count <= 10:
        tone_tier = "onboarding"
    elif briefing_count <= 40:
        tone_tier = "developing"
    else:
        tone_tier = "established"

    news_window_start = state.get("last_briefing_timestamp", "") or ""

    work_area_refresh_interval = state.get("work_area_refresh_interval", 5)
    work_areas = state.get("user_work_areas", [])
    work_area_refresh_due = (
        not work_areas
        or (briefing_count > 0
            and work_area_refresh_interval > 0
            and briefing_count % work_area_refresh_interval == 0)
    )

    is_monday_or_catchup = weekday == 0
    if not is_monday_or_catchup and last_briefing:
        try:
            last_date = datetime.strptime(last_briefing, "%Y-%m-%d").date()
            is_monday_or_catchup = (now.date() - last_date).days > 1
        except ValueError:
            pass

    routines_state = state.get("routines", {}) or {}
    routines_enabled = sorted(
        slot for slot in ROUTINE_SLOTS
        if routines_state.get(slot, {}).get("enabled")
    )

    result = {
        "coaching_mode": state.get("coaching_mode", "ambient"),
        "levels": levels,
        # A slot already scheduled as a routine runs on its own; offering it in
        # chat as well would only duplicate it.
        "suggest": {
            "briefing": suggest_briefing and "briefing" not in routines_enabled,
            "wrapup": suggest_wrapup and "wrapup" not in routines_enabled,
            "weekly": suggest_weekly and "weekly" not in routines_enabled,
        },
        # OOO awareness for the suggest-gate. `today` true -> the briefing/wrapup
        # short-circuit and nothing is auto-suggested. `dates` is the recorded
        # today+future OOO days (the briefing maintains it from the calendar).
        "ooo": {
            "today": ooo_today,
            "dates": [d for d in ooo_dates if d >= today_str],
        },
        "update_check_due": update_check_due,
        "integrations": state.get("integrations", {}),
        "briefing_meta": {
            "count": briefing_count,
            "tone_tier": tone_tier,
            "news_window_start": news_window_start,
            "work_area_refresh_due": work_area_refresh_due,
            "is_monday_or_catchup": is_monday_or_catchup,
        },
        "installed_version": state.get("installed_version", ""),
        "github_owner": state.get("github_owner", ""),
        "jira_projects": state.get("jira_projects", []),
        "user_work_areas": work_areas,
        "host": state.get("host") or "",
        "manager_set": bool(
            (state.get("manager") or {}).get("email")
            or (state.get("manager") or {}).get("name")
        ),
        "routines_enabled": routines_enabled,
        "verification": {
            "enabled": bool((state.get("verification") or {}).get("enabled", True)),
            "escalation_threshold": (state.get("verification") or {}).get("escalation_threshold", 3),
        },
        "escalate_in_one_on_one_count": len(state.get("escalate_in_one_on_one", []) or []),
        "one_on_one_doc_set": bool((state.get("one_on_one") or {}).get("doc")),
        # v20: a write mode only when explicitly opted in; anything else reads "off".
        "one_on_one_write_mode": (
            (state.get("one_on_one") or {}).get("write_mode")
            if (state.get("one_on_one") or {}).get("write_mode") in ONE_ON_ONE_WRITE_MODES
            else "off"
        ),
        "one_on_one_staging_doc_set": bool((state.get("one_on_one") or {}).get("staging_doc")),
        "planning": {
            "calendar_auto_write": bool((state.get("planning") or {}).get("calendar_auto_write", True)),
            "workday_start": (state.get("planning") or {}).get("workday_start", "09:00"),
            "workday_end": (state.get("planning") or {}).get("workday_end", "18:00"),
            "deep_min_hours": (state.get("planning") or {}).get("deep_min_hours", 2.0),
            "post_meeting_break_minutes": (state.get("planning") or {}).get("post_meeting_break_minutes", 15),
            "block_granularity_minutes": (state.get("planning") or {}).get("block_granularity_minutes", 15),
            "morning_buffer_minutes": (state.get("planning") or {}).get("morning_buffer_minutes", 0),
            "pre_meeting_prep_minutes": (state.get("planning") or {}).get("pre_meeting_prep_minutes", 30),
        },
        "project_focus": {
            "enabled": bool((state.get("project_focus") or {}).get("enabled", False)),
            "mode": (state.get("project_focus") or {}).get("mode", "meeting_derived"),
            "syncs_configured": len((state.get("project_focus") or {}).get("syncs", []) or []),
            "auto_sync_prep": bool((state.get("project_focus") or {}).get("auto_sync_prep", False)),
            "parked_projects": (state.get("project_focus") or {}).get("parked_projects", []) or [],
        },
        "prioritization": {
            "week_goals": (state.get("prioritization") or {}).get("week_goals", []) or [],
            "week_start": (state.get("prioritization") or {}).get("week_start", "") or "",
            "goals_source": (state.get("prioritization") or {}).get("goals_source", "") or "",
            # v18: week_goals the wrap-up has confirmed done. The briefing retires
            # these by reading status (shown "✓ done", generating no tasks) — so a
            # goal finished in a meeting/demo stops re-spawning deep blocks.
            "completed_goals": (state.get("prioritization") or {}).get("completed_goals", []) or [],
            # The authoritative current ISO-Monday. Writers must copy this into
            # `week_start` VERBATIM (not hand-compute it) so the stale check below
            # always matches — otherwise a mis-computed Monday keeps goals "stale"
            # forever and re-reads the doc every run.
            "week_start_current": (now.date() - timedelta(days=weekday)).isoformat(),
            # Stale (or unset) -> the briefing re-reads the 1:1 doc for this week's
            # goals. True when the stored week doesn't match the current ISO Monday.
            "week_goals_stale": (
                ((state.get("prioritization") or {}).get("week_start", "") or "")
                != (now.date() - timedelta(days=weekday)).isoformat()
            ),
        },
        # Durable sequencing/priority corrections (separate top-level key so the
        # goal-refresh can't clobber them). Surfaced for the briefing to apply.
        "standing_rules": state.get("standing_rules", []) or [],
        # v21: ids the user muted; the briefing drops matching items before ranking.
        "muted_ids": list(dict.fromkeys(
            m.strip() for m in (state.get("muted_ids") or [])
            if isinstance(m, str) and m.strip()
        )),
        # Open verification claims (verify.py). Delivered here — the one channel
        # loaded at EVERY session start — so the briefing receives its
        # verification worklist instead of having to remember to derive one.
        # {"open_count": 0} in the common empty case.
        "claims": _claims_summary_for_context(),
        # Days since the newest evidence backup (None = never backed up). Writes
        # refresh it automatically past AUTO_BACKUP_MAX_AGE_DAYS.
        "last_backup_age_days": _backup_age_for_context(),
        "state_schema_version": state.get("state_schema_version", STATE_SCHEMA_VERSION),
    }
    print(json.dumps(result, indent=2))


def _type_name(v) -> str:
    return {bool: "boolean", str: "string", list: "list", dict: "object",
            int: "number", float: "number", type(None): "null"}.get(type(v), type(v).__name__)


def _check_type(default, value, path: str) -> None:
    """Reject a value whose JSON type differs from the default's, recursively for
    objects. A default of None (manager, host) accepts anything. A bool is never a
    number and a number is never a bool: calendar_auto_write "false" must not pass."""
    if default is None:
        return
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, (int, float)):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    else:
        ok = isinstance(value, type(default))
    if not ok:
        raise ValueError(f"{path} must be a {_type_name(default)}, got {_type_name(value)} "
                         f"{json.dumps(value)[:40]}")
    if isinstance(default, dict) and default:
        for k, v in value.items():
            if k in default:
                _check_type(default[k], v, f"{path}.{k}")


def _default_at(path: list[str]):
    """The DEFAULT_STATE value at a dotted path; (found, value)."""
    node = DEFAULT_STATE
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _deep_merge(dst: dict, src: dict) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _deep_merge(dst[k], v)
        else:
            dst[k] = v


def cmd_state_set(args: argparse.Namespace) -> None:
    """Patch state.json. Keys may be dotted (planning.workday_start). Values are
    type-checked against DEFAULT_STATE. With --merge an object value is merged into
    the stored object instead of replacing it, so setting one planning field never
    resets the others."""
    pairs = args.pairs
    if len(pairs) % 2 != 0:
        print("Error: state-set requires key value pairs", file=sys.stderr)
        sys.exit(1)
    merge = getattr(args, "merge", False)

    def apply(state: dict) -> None:
        for i in range(0, len(pairs), 2):
            key, val = pairs[i], pairs[i + 1]
            path = key.split(".")
            parent = state
            for part in path[:-1]:
                if part not in parent:
                    parent[part] = {}
                elif not isinstance(parent[part], dict):
                    print(f"Error: state-set {key}: '{part}' is a "
                          f"{_type_name(parent[part])}, not an object", file=sys.stderr)
                    sys.exit(1)
                parent = parent[part]
            leaf = path[-1]
            found, default = _default_at(path)
            if val.startswith("+") or (val.startswith("-") and len(val) > 1):
                try:
                    delta = int(val)
                    if found and (default is None or isinstance(default, bool)
                                  or not isinstance(default, (int, float))):
                        print(f"Error: state-set {key} is a {_type_name(default)}; "
                              f"{val} only increments numbers", file=sys.stderr)
                        sys.exit(1)
                    existing = parent.get(leaf, 0)
                    if isinstance(existing, (bool, list, dict)):
                        # Never turn a list/object/switch into a counter: that would
                        # silently destroy user data (priorities, rules, an opt-out).
                        print(f"Error: state-set {key} is a {_type_name(existing)}, not a number; "
                              f"{val} only increments numbers (nothing was changed).", file=sys.stderr)
                        sys.exit(1)
                    if not isinstance(existing, (int, float)):
                        print(f"Warning: '{key}' is {type(existing).__name__}, not numeric. "
                              f"Resetting to {delta}.", file=sys.stderr)
                        existing = 0
                    parent[leaf] = existing + delta
                    continue
                except ValueError:
                    pass
            try:
                value = json.loads(val)
            except (json.JSONDecodeError, ValueError):
                value = val
            if found and isinstance(default, str) and not isinstance(value, str):
                value = val  # a text field keeps what was typed ("4" stays "4", not 4)
            if found:
                try:
                    _check_type(default, value, key)
                except ValueError as exc:
                    print(f"Error: state-set {exc}", file=sys.stderr)
                    sys.exit(1)
            if merge and isinstance(value, dict) and isinstance(parent.get(leaf), dict):
                _deep_merge(parent[leaf], value)
            else:
                parent[leaf] = value

    update_state(apply)


def cmd_framework_slice(args: argparse.Namespace) -> None:
    state = _read_state()
    levels_to_find = [
        state.get("current_level", ""),
        state.get("target_level", ""),
        state.get("ceiling_level", ""),
    ]
    levels_to_find = [lv for lv in levels_to_find if lv]
    if not levels_to_find:
        print("No levels configured in state.json.", file=sys.stderr)
        sys.exit(1)

    fw_path = VALOR_HOME / "career_framework.md"
    if not fw_path.exists():
        print(f"Career framework not found: {fw_path}", file=sys.stderr)
        sys.exit(1)

    content = fw_path.read_text()
    lines = content.split("\n")
    level_sections: dict[str, str] = {}
    values_lines: list[str] = []
    current_heading = ""
    current_lines: list[str] = []
    in_values = False

    for line in lines:
        if line.startswith("## "):
            if current_heading:
                if in_values:
                    values_lines.extend(current_lines)
                else:
                    level_sections[current_heading] = "\n".join(current_lines)
                current_heading = ""
                current_lines = []
            section_name = line[3:].strip().lower()
            in_values = "value" in section_name
            if in_values:
                values_lines.append(line)
        elif line.startswith("### "):
            if current_heading:
                if in_values:
                    values_lines.extend(current_lines)
                else:
                    level_sections[current_heading] = "\n".join(current_lines)
            current_heading = line[4:].strip()
            current_lines = [line]
        elif current_heading:
            current_lines.append(line)
        elif in_values:
            values_lines.append(line)

    if current_heading:
        if in_values:
            values_lines.extend(current_lines)
        else:
            level_sections[current_heading] = "\n".join(current_lines)

    output_parts: list[str] = []
    for level in levels_to_find:
        matched = None
        for heading, body in level_sections.items():
            if heading == level or heading.startswith(f"{level} ") or heading.startswith(f"{level} -"):
                matched = body
                break
        if matched:
            output_parts.append(matched)
        else:
            output_parts.append(f"### {level}\n\n(Not found in career framework)")

    if values_lines:
        values_text = "\n".join(values_lines).strip()
        if values_text:
            output_parts.append(values_text)

    print("\n\n".join(output_parts))


TEMPLATE_MARKER = "[Level 1] - [Title]"


def cmd_setup_status(args: argparse.Namespace) -> None:
    state = _read_state()
    fw_path = VALOR_HOME / "career_framework.md"

    fw_exists = fw_path.exists()
    fw_is_template = False
    fw_levels: list[str] = []

    if fw_exists:
        content = fw_path.read_text()
        fw_is_template = TEMPLATE_MARKER in content
        in_levels_section = False
        for line in content.split("\n"):
            if line.startswith("## "):
                section = line[3:].strip().lower()
                in_levels_section = section == "levels"
            elif line.startswith("### ") and in_levels_section:
                heading = line[4:].strip()
                if not heading.startswith("["):
                    fw_levels.append(heading)

    current = state.get("current_level", "")
    target = state.get("target_level", "")
    ceiling = state.get("ceiling_level", "")

    routines = state.get("routines", {}) or {}
    routines_summary = {
        slot: {
            "enabled": bool(routines.get(slot, {}).get("enabled")),
            "task_id": routines.get(slot, {}).get("task_id", ""),
            "cron": routines.get(slot, {}).get("cron", ""),
            "host": routines.get(slot, {}).get("host", ""),
            "last_provisioned_at": routines.get(slot, {}).get("last_provisioned_at", ""),
        }
        for slot in ROUTINE_SLOTS
    }

    manager = state.get("manager") or {}

    result = {
        "framework_exists": fw_exists,
        "framework_is_template": fw_is_template,
        "framework_levels": fw_levels,
        "levels_configured": bool(current and target and ceiling),
        "current_level": current,
        "target_level": target,
        "ceiling_level": ceiling,
        "github_owner": state.get("github_owner", ""),
        "jira_projects": state.get("jira_projects", []),
        "integrations": state.get("integrations", {}),
        "manager_set": bool(manager and (manager.get("email") or manager.get("name"))),
        "host": state.get("host") or "",
        "routines": routines_summary,
    }
    print(json.dumps(result, indent=2))


REQUIRED_COMPETENCIES = [
    "Subject Matter Expertise",
    "Industry Knowledge",
    "Internal Collaboration",
    "Autonomy & Scope",
    "Leadership",
]


def cmd_framework_validate(args: argparse.Namespace) -> None:
    fw_path = VALOR_HOME / "career_framework.md"
    errors: list[str] = []
    warnings: list[str] = []

    if not fw_path.exists():
        print(json.dumps({"valid": False, "errors": ["File not found: " + str(fw_path)], "warnings": []}, indent=2))
        return

    content = fw_path.read_text()
    lines = content.split("\n")

    if TEMPLATE_MARKER in content:
        errors.append("File is still the unedited template (contains placeholder brackets)")
        print(json.dumps({"valid": False, "errors": errors, "warnings": warnings}, indent=2))
        return

    has_h1 = any(ln.startswith("# ") and not ln.startswith("## ") for ln in lines)
    if not has_h1:
        warnings.append("Missing top-level '# Career Framework' heading")

    has_levels_section = False
    has_values_section = False
    level_headings: list[str] = []
    level_competencies: dict[str, list[str]] = {}
    current_level: str | None = None
    in_levels = False

    for line in lines:
        if line.startswith("## "):
            section = line[3:].strip().lower()
            if section == "levels":
                has_levels_section = True
                in_levels = True
            elif "value" in section:
                has_values_section = True
                in_levels = False
            else:
                in_levels = False
        elif line.startswith("### ") and in_levels:
            heading = line[4:].strip()
            level_headings.append(heading)
            current_level = heading
            level_competencies[current_level] = []
        elif current_level and line.strip().startswith("- **"):
            comp_name = line.strip().lstrip("- ").split(":**")[0].strip("*")
            level_competencies[current_level].append(comp_name)

    if not has_levels_section:
        h3_count = sum(1 for ln in lines if ln.startswith("### "))
        if h3_count > 0:
            errors.append("Level headings (###) found but no '## Levels' section marker. "
                          "Add '## Levels' before the first level heading.")
        else:
            errors.append("No '## Levels' section and no level headings (###) found")

    if not level_headings:
        errors.append("No level headings found under '## Levels'")
    elif len(level_headings) < 3:
        warnings.append(f"Only {len(level_headings)} levels found; recommend at least 3 "
                        "(current, target, ceiling)")

    for heading, comps in level_competencies.items():
        missing = [c for c in REQUIRED_COMPETENCIES if c not in comps]
        if missing:
            errors.append(f"Level '{heading}' is missing competencies: {', '.join(missing)}")

    if not has_values_section:
        errors.append("No '## Company Values' section found. Coaching references both "
                      "competencies and company values. Add a '## Company Values' section "
                      "with '### [Value Name]' subsections.")

    state = _read_state()
    configured_levels = [
        state.get("current_level", ""),
        state.get("target_level", ""),
        state.get("ceiling_level", ""),
    ]
    configured_levels = [lv for lv in configured_levels if lv]

    for lv in configured_levels:
        matched = any(
            h == lv or h.startswith(f"{lv} ") or h.startswith(f"{lv} -")
            for h in level_headings
        )
        if not matched:
            errors.append(f"Configured level '{lv}' not found in framework headings. "
                          f"Available: {', '.join(level_headings)}")

    result = {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "levels_found": level_headings,
    }
    print(json.dumps(result, indent=2))


def cmd_schema_version(args: argparse.Namespace) -> None:
    conn = get_conn()
    ensure_schema(conn)
    rows = conn.execute(
        "SELECT version, applied_at FROM schema_version ORDER BY version"
    ).fetchall()
    conn.close()
    for r in rows:
        print(f"v{r['version']} applied at {r['applied_at']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Valor evidence store CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="Record an evidence entry")
    p_add.add_argument("--activity", required=True)
    p_add.add_argument("--competency", required=True, type=parse_competency)
    p_add.add_argument("--statement", required=True)
    p_add.add_argument("--agent", default="manual")
    p_add.add_argument("--date", default=None, type=parse_ymd_date,
                       help="Override date (YYYY-MM-DD) for backdating entries")
    p_add.add_argument("--metadata", type=json.loads, default=None)
    p_add.add_argument("--status", default=None, choices=VALID_STATUSES,
                       help="Optional deliverable end-state")
    p_add.add_argument("--role", default=None, choices=VALID_ROLES,
                       help="Optional attribution (your role in the work)")
    p_add.add_argument("--value", default=None,
                       help="Optional company value this evidences (free text; "
                            "from your career_framework.md)")
    p_add.add_argument("--ai-tier", dest="ai_tier", default=None,
                       help="Optional AI-adoption tier signal (free text; "
                            "from your career_framework.md, if it defines tiers)")

    p_routine = sub.add_parser("routine-done", help="Record that a Valor routine ran (process row)")
    p_routine.add_argument("--slot", required=True, choices=tuple(ROUTINE_ACTIVITIES))
    p_routine.add_argument("--competency", required=True, type=parse_competency)
    p_routine.add_argument("--statement", required=True)
    p_routine.add_argument("--agent", default=None)
    p_routine.add_argument("--date", default=None, type=parse_ymd_date)
    p_routine.add_argument("--metadata", type=json.loads, default=None)

    p_list = sub.add_parser("list", help="List evidence entries")
    p_list.add_argument("--days", type=int, default=None,
                        help="Show entries from the last N days (N=1 includes yesterday)")
    p_list.add_argument("--today", action="store_true",
                        help="Only today's entries (local calendar day)")
    p_list.add_argument("--from", dest="from_date", type=parse_ymd_date, default=None,
                        help="Start date (YYYY-MM-DD, inclusive)")
    p_list.add_argument("--to", dest="to_date", type=parse_ymd_date, default=None,
                        help="End date (YYYY-MM-DD, inclusive)")
    p_list.add_argument("--competency", default=None, type=parse_competency)
    p_list.add_argument("--activity", default=None, help="Filter by activity type")
    p_list.add_argument("--limit", type=int, default=50,
                        help="Max rows (default 50; 0 = no limit)")

    p_search = sub.add_parser("search", help="Full-text search on evidence statements")
    p_search.add_argument("query", help="Text to search for (case-insensitive LIKE)")
    p_search.add_argument("--limit", type=int, default=50)

    p_export = sub.add_parser("export", help="Export evidence (JSON or markdown)")
    p_export.add_argument("--format", choices=["json", "markdown"], default="json")
    p_export.add_argument("--days", type=int, default=None,
                          help="Export entries from the last N days")
    p_export.add_argument("--today", action="store_true",
                          help="Only today's entries (local calendar day)")
    p_export.add_argument("--from", dest="from_date", type=parse_ymd_date, default=None,
                          help="Start date (YYYY-MM-DD, inclusive)")
    p_export.add_argument("--to", dest="to_date", type=parse_ymd_date, default=None,
                          help="End date (YYYY-MM-DD, inclusive)")
    p_export.add_argument("--competency", default=None, type=parse_competency,
                          help="Filter by competency")
    p_export.add_argument("--exclude-process", dest="exclude_process", action="store_true",
                          help="Drop routine process rows (briefing/wrap-up/weekly/"
                               "prep/reflection completion logs)")

    sub.add_parser("stats", help="Show evidence statistics")
    sub.add_parser("status", help="Unified Valor status view")
    sub.add_parser("backup", help="Backup the database")
    sub.add_parser("schema-version", help="Show schema version history")

    p_fb_add = sub.add_parser("feedback-add", help="Record feedback on an evidence entry")
    p_fb_add.add_argument("--evidence-id", default="",
                          help="ID of the evidence entry (optional)")
    p_fb_add.add_argument("--agent", required=True, help="Agent providing feedback")
    p_fb_add.add_argument("--type", required=True, help="Feedback type (e.g., helpful, not_relevant)")

    p_fb_stats = sub.add_parser("feedback-stats", help="Show feedback statistics")
    p_fb_stats.add_argument("--agent", default="", help="Filter by agent")

    p_ws_save = sub.add_parser("weekly-summary-save",
                               help="Save a weekly reflection summary")
    p_ws_save.add_argument("--week-start", required=True, type=parse_ymd_date,
                           help="Monday of the reflection week (YYYY-MM-DD)")
    p_ws_save.add_argument("--week-end", required=True, type=parse_ymd_date,
                           help="Sunday of the reflection week (YYYY-MM-DD)")
    p_ws_save.add_argument("--summary", type=json.loads, default=None,
                           help="Optional JSON object of notes. Competency counts "
                                "are computed from the evidence for the week "
                                "(process rows excluded) and override any given")
    p_ws_save.add_argument("--gaps", type=json.loads, default=[],
                           help="JSON array of gap descriptions")
    p_ws_save.add_argument("--narrative", default="",
                           help="Free-text reflection narrative")

    p_ws_list = sub.add_parser("weekly-summary-list",
                               help="List recent weekly summaries")
    p_ws_list.add_argument("--limit", type=int, default=8)

    p_ws_get = sub.add_parser("weekly-summary-get",
                              help="Get a single weekly summary by week start date")
    p_ws_get.add_argument("--week-start", required=True, type=parse_ymd_date,
                          help="Monday of the week (YYYY-MM-DD)")

    sub.add_parser("context", help="Session-start context blob (JSON)")
    p_state_set = sub.add_parser("state-set",
                                 help="Patch state.json fields (key value pairs)")
    p_state_set.add_argument("pairs", nargs="+",
                             help="Key-value pairs (e.g. last_briefing_date 2026-04-13 briefing_count +1). "
                                  "Dotted keys set one nested field (planning.workday_start 10:00).")
    p_state_set.add_argument("--merge", action="store_true",
                             help="Merge an object value into the stored object instead of replacing it")
    sub.add_parser("framework-slice",
                   help="Extract career framework sections for configured levels")
    sub.add_parser("setup-status",
                   help="Check what setup steps are complete (JSON)")
    sub.add_parser("framework-validate",
                   help="Validate career_framework.md structure (JSON)")
    p_state_migrate = sub.add_parser("state-migrate",
                                     help="Create/migrate state.json from DEFAULT_STATE (idempotent)")
    p_state_migrate.add_argument("--integrations", default=None,
                                 help='Detected integrations to seed when none are stored, e.g. \'{"github": true}\'')
    p_state_migrate.add_argument("--installed-version", default=None,
                                 help="Stamp installed_version / installed_at")

    args = parser.parse_args()
    commands = {
        "add": cmd_add,
        "routine-done": cmd_routine_done,
        "list": cmd_list,
        "search": cmd_search,
        "export": cmd_export,
        "stats": cmd_stats,
        "status": cmd_status,
        "backup": cmd_backup,
        "schema-version": cmd_schema_version,
        "feedback-add": cmd_feedback_add,
        "feedback-stats": cmd_feedback_stats,
        "weekly-summary-save": cmd_weekly_summary_save,
        "weekly-summary-list": cmd_weekly_summary_list,
        "weekly-summary-get": cmd_weekly_summary_get,
        "context": cmd_context,
        "state-set": cmd_state_set,
        "state-migrate": cmd_state_migrate,
        "framework-slice": cmd_framework_slice,
        "setup-status": cmd_setup_status,
        "framework-validate": cmd_framework_validate,
    }
    commands[args.command](args)


if __name__ == "__main__":
    main()
