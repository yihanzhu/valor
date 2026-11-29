#!/usr/bin/env python3
"""Valor project-focus resolver.

Some users rotate which project they focus on week to week — often driven by a
recurring per-project sync meeting (you work on whichever project's sync is
coming up next, so you walk in prepared). When that's the case the briefing
should plan around the *current* project and hide the others, so the day-plan
doesn't mix in work the user has deliberately deferred to a later cycle.

This is opt-in customization: it does nothing unless `project_focus.enabled` is
set in state.json (a one-project user never sees it). Like plan.py / verify.py
it is pure logic + a CLI — the AGENT reads the calendar (matching event titles
to the configured syncs) and passes the dated upcoming syncs here; this module
only derives the current focus and the next transition. It never touches the
network.

Two modes:
  * meeting_derived (default): focus = the project whose sync is the next one
    at or after today. After a sync passes, the next sync's project takes over,
    so the focus "flips" the day after each sync. `transition_today` is true on
    the first working day after a sync (weekends roll forward to Monday, so a
    Friday sync surfaces on Monday) and drives the briefing's one-time "focus now
    shifts to X" hand-off; `days_since_last_sync` is how far back that sync was.
  * manual: focus = `project_focus.current`, unchanged until the user edits it.

Ticket -> project classification is NOT done here (it needs to read the ticket).
The agent does that semantically against the resolved current project. If the
focus can't be determined (enabled but no syncs configured), `current_project`
is "" and the briefing should fail OPEN (no filtering) rather than hide
everything.

CLI:
    focus.py resolve --syncs <json|-> [--today YYYY-MM-DD]
        # syncs: [{"project": "platform", "date": "2026-06-08"}, ...]
    focus.py config            # print the project_focus block (or {enabled:false})

All output is JSON on stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

VALOR_HOME = Path.home() / ".valor"

DEFAULTS = {
    "enabled": False,
    "mode": "meeting_derived",  # or "manual"
    "current": "",              # used by manual mode
    "flip": "after_sync",       # when focus changes relative to a sync
    "syncs": [],                # [{"project","match"}] — agent matches titles
    # Auto-schedule /valor-sync-prep before each project_sync (opt-in, default
    # off; interactive briefings only). The briefing drift-checks the catalog
    # DAILY (no periodic re-scan throttle).
    "auto_sync_prep": False,
    # Projects the user saw flagged as "new" and chose NOT to add to the rotation
    # (a parked project). A project_sync for one of these is never re-prompted.
    "parked_projects": [],
    # Catalog of known recurring meetings, each categorized (project_sync, 1:1,
    # standup, social, ...). A meeting NOT in the catalog is a "new — research
    # it" signal. Entries: {"title", "category", "project"}.
    "meeting_catalog": [],
}


def _read_state() -> dict:
    try:
        return json.loads((VALOR_HOME / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def focus_config() -> dict:
    cfg = dict(DEFAULTS)
    state_cfg = _read_state().get("project_focus", {})
    if isinstance(state_cfg, dict):
        for k in DEFAULTS:
            if k in state_cfg:
                cfg[k] = state_cfg[k]
    return cfg


def _parse_day(value) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value)
    if "T" in text:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    return date.fromisoformat(text)


def _next_workday(d: date) -> date:
    """First Mon-Fri date strictly after d (weekends roll forward to Monday)."""
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:  # 5=Sat, 6=Sun
        nxt += timedelta(days=1)
    return nxt


def meeting_focus(syncs, today=None, flip="after_sync") -> dict:
    """syncs: list of {"project","date"}. Derive the focus from sync dates.

    current = the next sync at or after today (you work toward the upcoming
    sync). The day after a sync passes, the following sync becomes the next one,
    so the focus flips. Fails OPEN (current_project="") when no syncs are known.
    """
    today = _parse_day(today) if today else date.today()

    dated = []
    for s in syncs or []:
        try:
            dated.append({"project": s["project"], "date": _parse_day(s["date"])})
        except (KeyError, ValueError, TypeError):
            continue
    dated.sort(key=lambda s: s["date"])

    upcoming = [s for s in dated if s["date"] >= today]
    past = [s for s in dated if s["date"] < today]

    current = upcoming[0] if upcoming else (past[-1] if past else None)
    nxt = upcoming[1] if len(upcoming) > 1 else None

    most_recent_past = past[-1]["date"] if past else None
    days_since = (today - most_recent_past).days if most_recent_past else None
    days_until = (current["date"] - today).days if current and current["date"] >= today else None
    # Fire the one-time hand-off on the first WORKING day after a sync, not only
    # the literal next calendar day -- otherwise a Fri sync (next workday Mon,
    # days_since==3) is silently skipped over the weekend.
    transition_today = (
        flip == "after_sync"
        and most_recent_past is not None
        and today == _next_workday(most_recent_past)
    )

    return {
        "enabled": True,
        "mode": "meeting_derived",
        "today": today.isoformat(),
        "current_project": current["project"] if current else "",
        "basis_sync": (
            {"project": current["project"], "date": current["date"].isoformat()}
            if current else None
        ),
        "next_project": nxt["project"] if nxt else None,
        "next_sync_date": nxt["date"].isoformat() if nxt else None,
        "transition_today": transition_today,
        "days_since_last_sync": days_since,
        "days_until_next_sync": days_until,
    }


def decide(config, syncs, today=None) -> dict:
    """Top-level: dispatch on mode. Returns {enabled:false} when off."""
    if not config.get("enabled"):
        return {"enabled": False}
    if str(config.get("mode") or "").strip().lower() == "manual":
        return {
            "enabled": True,
            "mode": "manual",
            "current_project": config.get("current", ""),
            "transition_today": False,
            "next_project": None,
            "next_sync_date": None,
        }
    return meeting_focus(syncs, today, flip=config.get("flip", "after_sync"))


def diff_syncs(configured, observed_titles) -> dict:
    """Compare the configured syncs to recurring sync-like meeting titles the
    agent observed on the calendar. Returns:
      * new     — observed titles matching no configured pattern (a project may
                  have been added; the agent should pre-filter to plausible
                  rotation syncs, then the user confirms before anything changes)
      * missing — configured syncs with no upcoming occurrence (a project may
                  have ended)
    Pure set logic; never mutates state."""
    pairs = [(c.get("project", ""), (c.get("match") or "")) for c in (configured or [])]
    obs = [t for t in (observed_titles or []) if t]
    new = [t for t in obs if not any(m and m.lower() in t.lower() for _, m in pairs)]
    missing = [
        {"project": p, "match": m}
        for p, m in pairs
        if m and not any(m.lower() in t.lower() for t in obs)
    ]
    return {"new": new, "missing": missing}


# --- recurring-meeting catalog (categorized; proactive drift detection) --
def _norm(title: str) -> str:
    return " ".join(str(title or "").lower().split())


def catalog_diff(catalog, current_titles) -> dict:
    """Compare the categorized meeting catalog to the recurring-meeting titles the
    agent observed now. Returns:
      * seed — True when the catalog is empty (cold start): categorize all current
               meetings and surface project-syncs not in the focus mapping, but
               don't alert on every meeting as "new."
      * new  — current titles not in the catalog (research + categorize these).
      * gone — catalog entries (with category/project) that no longer occur.
    Pure logic; never mutates state."""
    entries = [e for e in (catalog or []) if isinstance(e, dict) and e.get("title")]
    cat_norm = {_norm(e["title"]) for e in entries}
    cur = [t for t in (current_titles or []) if t]
    cur_norm = {_norm(t) for t in cur}
    return {
        "seed": not entries,
        "new": [t for t in cur if _norm(t) not in cat_norm],
        "gone": [e for e in entries if _norm(e["title"]) not in cur_norm],
    }


def catalog_sync(entries, *, replace=False, remove=None) -> int:
    """Upsert categorized entries into project_focus.meeting_catalog, keyed by
    normalized title. By DEFAULT this MERGES with the existing catalog (adds new
    entries, updates changed ones) so a caller can pass only the entries that
    changed without wiping the rest — the daily drift-check passes just the
    `new` meetings. Pass replace=True to set the catalog to exactly `entries`
    (full reset); pass remove=[titles] to drop entries (e.g. `gone` meetings).
    Each entry is {"title","category","project"} plus an optional "source" —
    "signals" if the agent categorized it from the free calendar payload,
    "fetch" if it had to open a doc/page/chat. Best-effort write preserving the
    rest of state. Returns the catalog count, or -1 on failure."""
    state_path = VALOR_HOME / "state.json"
    try:
        json.loads(state_path.read_text())
    except (OSError, json.JSONDecodeError):
        return -1

    def _entry(e):
        out = {"title": _norm(e.get("title")),
               "category": e.get("category") or "unknown",
               "project": e.get("project")}
        if e.get("source") in ("signals", "fetch"):
            out["source"] = e["source"]
        return out

    count = []

    def mutate(state):
        pf = state.get("project_focus")
        if not isinstance(pf, dict):
            pf = {}
            state["project_focus"] = pf
        by_title = {}
        if not replace:
            for e in (pf.get("meeting_catalog") or []):
                if isinstance(e, dict) and _norm(e.get("title")):
                    by_title[_norm(e["title"])] = _entry(e)
        for e in (entries or []):
            if isinstance(e, dict) and _norm(e.get("title")):
                by_title[_norm(e["title"])] = _entry(e)
        for t in (remove or []):
            by_title.pop(_norm(t), None)
        out = sorted(by_title.values(), key=lambda x: x["title"])
        pf["meeting_catalog"] = out
        count.append(len(out))

    # The ONE state.json writer lives in evidence_cli (atomic, locked); it is
    # installed next to this file.
    here = str(Path(__file__).resolve().parent)
    added = here not in sys.path
    if added:
        sys.path.insert(0, here)
    try:
        import evidence_cli
        evidence_cli.VALOR_HOME = VALOR_HOME  # one home for both modules
        evidence_cli.update_state(mutate)
    except (OSError, ImportError):
        return -1
    finally:
        if added and here in sys.path:
            sys.path.remove(here)
    return count[0]


# --- CLI -----------------------------------------------------------------
def _load_json_arg(value: str):
    if value == "-":
        return json.loads(sys.stdin.read() or "[]")
    if value.startswith("@"):
        return json.loads(Path(value[1:]).read_text())
    return json.loads(value)


def _empty_syncs_warning(config, syncs):
    """Warn when focus is on (meeting-derived) but no syncs were supplied.
    decide() then fails open (current_project="") and the briefing shows
    everything — the focus boundary silently disappears. Safe direction, but
    worth a heads-up; stderr-only, the resolve still runs."""
    if (config.get("enabled") and config.get("mode") != "manual"
            and not [s for s in (syncs or []) if s]):
        return ("focus.py: focus is on (meeting-derived) but 0 syncs supplied — "
                "resolving to no focus and showing everything unfiltered. If you "
                "rotate projects, pass the dated per-project syncs (did you "
                "compute them?).")
    return None


def cmd_resolve(args: argparse.Namespace) -> None:
    syncs = _load_json_arg(args.syncs) if args.syncs else []
    cfg = focus_config()
    warning = _empty_syncs_warning(cfg, syncs)
    if warning:
        print(f"⚠️  {warning}", file=sys.stderr)
    print(json.dumps(decide(cfg, syncs, today=args.today), indent=2))


def cmd_config(args: argparse.Namespace) -> None:
    print(json.dumps(focus_config(), indent=2))


def cmd_diff(args: argparse.Namespace) -> None:
    observed = _load_json_arg(args.observed) if args.observed else []
    print(json.dumps(diff_syncs(focus_config().get("syncs", []), observed), indent=2))


def _empty_current_warning(catalog, current_titles):
    """Warn when diffing a non-empty catalog against zero observed meetings.
    If the agent didn't supply the current recurring-meeting titles (fetch
    skipped/failed), every catalog entry looks 'gone' and the briefing would
    prompt to drop every project. Same dropped-input failure as plan.py's
    empty-calendar guard; high precision, stderr-only."""
    entries = [e for e in (catalog or []) if isinstance(e, dict) and e.get("title")]
    current = [t for t in (current_titles or []) if t]
    if entries and not current:
        return (f"focus.py: diffing {len(entries)} catalogued meeting(s) against "
                "0 current titles — every one will look 'gone'. If your calendar "
                "isn't truly empty, pass the current recurring-meeting titles "
                "(did the fetch run?).")
    return None


def cmd_catalog_diff(args: argparse.Namespace) -> None:
    current = _load_json_arg(args.current) if args.current else []
    catalog = focus_config().get("meeting_catalog", [])
    warning = _empty_current_warning(catalog, current)
    if warning:
        print(f"⚠️  {warning}", file=sys.stderr)
    print(json.dumps(catalog_diff(catalog, current), indent=2))


def cmd_catalog_sync(args: argparse.Namespace) -> None:
    entries = _load_json_arg(args.entries) if args.entries else []
    remove = _load_json_arg(args.remove) if args.remove else []
    print(json.dumps({"catalog_size": catalog_sync(
        entries, replace=args.replace, remove=remove)}))


def main() -> None:
    ap = argparse.ArgumentParser(description="Valor project-focus resolver")
    sub = ap.add_subparsers(dest="command", required=True)

    p_res = sub.add_parser("resolve", help="Resolve the current project focus")
    p_res.add_argument(
        "--syncs", default="[]",
        help='Dated syncs JSON: [{"project","date"}] (or @file or -)',
    )
    p_res.add_argument("--today", default=None, help="YYYY-MM-DD override (testing)")

    sub.add_parser("config", help="Print the project_focus config block")

    p_diff = sub.add_parser("diff", help="Compare configured syncs to observed meeting titles")
    p_diff.add_argument("--observed", default="[]",
                        help='Observed sync-like titles JSON: ["title", ...] (or @file or -)')

    p_cdiff = sub.add_parser("catalog-diff", help="New/gone recurring meetings vs the catalog")
    p_cdiff.add_argument("--current", default="[]",
                         help='Current recurring-meeting titles JSON: ["title", ...] (or @file or -)')

    p_csync = sub.add_parser("catalog-sync", help="Merge categorized entries into the meeting catalog (upsert by title)")
    p_csync.add_argument("--entries", default="[]",
                         help='Entries JSON: [{"title","category","project"}, ...] (or @file or -)')
    p_csync.add_argument("--remove", default="[]",
                         help='Titles to drop JSON: ["title", ...] (e.g. gone meetings) (or @file or -)')
    p_csync.add_argument("--replace", action="store_true",
                         help="Replace the whole catalog with --entries (full reset) instead of merging")

    args = ap.parse_args()
    {"resolve": cmd_resolve, "config": cmd_config, "diff": cmd_diff,
     "catalog-diff": cmd_catalog_diff, "catalog-sync": cmd_catalog_sync}[args.command](args)


if __name__ == "__main__":
    main()
