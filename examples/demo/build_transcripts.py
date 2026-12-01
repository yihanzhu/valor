#!/usr/bin/env python3
"""Build the website's replay transcripts from the committed capture files.

The captures in `captures/` are the editable source of truth: one file per
workflow, each a short front-matter block plus the output that command produced
against the seeded demo profile. This script folds them into the single JSON the
demo page fetches, so the page never carries hand-written "example output".

    python3 examples/demo/build_transcripts.py

Re-capturing: replace a file in `captures/`, bump CAPTURED_ON if the run date
changed, re-run this, and commit both. CI asserts the JSON matches the captures.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
CAPTURES = HERE / "captures"
OUT = REPO / "website" / "demo" / "transcripts.json"
INDEX = REPO / "website" / "index.html"

# The demo day these captures were recorded against. The profile's fixtures are
# seeded relative to the run date, so the transcripts are internally consistent
# with this one date.
CAPTURED_ON = "2026-08-13"

REQUIRED = ("id", "command", "phrase", "label", "act", "blurb")
# Act order on the page — a narrative, not the file order.
ACT_ORDER = ("A day", "A week", "A review cycle", "Setup")

# How the demo page threads the transcripts into something that behaves like a
# session: which inputs it offers at the start, and what it offers next after
# each one. Flow config rather than capture content, so it lives here instead of
# being smeared across eighteen front-matter blocks.
#
# `tools` are the steps that genuinely ran during the capture. A `fixture:` entry
# is the demo profile standing in for an integration — shown rather than hidden,
# because the page's whole claim is that it isn't pretending to be live.
SESSION = {
    "briefing": {
        "start": True,
        "tools": [
            "python3 ~/.valor/evidence_cli.py context",
            "python3 ~/.valor/verify.py reconcile",
            "python3 ~/.valor/focus.py resolve",
            "python3 ~/.valor/plan.py fit",
            "fixture: jira.json · github.json · calendar.json · news.json",
        ],
        "suggests": ["why-first", "ambient", "pr-review", "wrapup"],
    },
    "why-first": {
        "tools": [],
        "suggests": ["ambient", "pr-review", "evidence-stats"],
    },
    "ambient": {
        "tools": ["python3 ~/.valor/evidence_cli.py add --activity code_written"],
        "suggests": ["pr-review", "evidence-stats", "quiet"],
    },
    "pr-review": {
        "tools": [
            "python3 ~/.valor/evidence_cli.py add --activity pr_review_own_scope",
            "fixture: pr_meta.json · pr_diff.diff",
        ],
        "suggests": ["pr-console", "design-doc", "wrapup"],
    },
    "pr-console": {
        "tools": [
            "Workflow: generate.js — analyze → graph → quiz → verify",
            "python3 ~/.valor/pr-console/assemble.py",
            "Artifact: publish",
            "fixture: pr_meta.json · pr_diff.diff",
        ],
        "suggests": ["console-gate", "design-doc", "sync-prep"],
    },
    "console-gate": {
        "tools": [],
        "suggests": ["sync-prep", "wrapup"],
    },
    "design-doc": {
        "tools": ["python3 ~/.valor/evidence_cli.py add --activity design_doc_written"],
        "suggests": ["wrapup", "sync-prep"],
    },
    "wrapup": {
        "start": True,
        "tools": [
            "git log --since=midnight",
            "python3 ~/.valor/evidence_cli.py list --days 1",
            "python3 ~/.valor/verify.py reconcile",
            "python3 ~/.valor/verify.py carry-write",
            "fixture: calendar.json · meeting_notes.md · git_activity.txt",
        ],
        "suggests": ["carry-file", "prep", "weekly"],
    },
    "carry-file": {
        "tools": ["cat ~/.valor/carry-forward/carry-forward-2026-08-13.md"],
        "suggests": ["prep", "weekly", "reflection"],
    },
    "sync-prep": {
        "tools": [
            "python3 ~/.valor/focus.py resolve",
            "python3 ~/.valor/evidence_cli.py list --days 7",
            "fixture: jira.json · github.json · meeting_notes.md",
        ],
        "suggests": ["prep", "weekly"],
    },
    "prep": {
        "tools": [
            "python3 ~/.valor/evidence_cli.py list --days 7",
            "python3 ~/.valor/evidence_cli.py weekly-summary-list --limit 4",
            "python3 ~/.valor/evidence_cli.py framework-slice",
            "fixture: one_on_one_doc.md · calendar.json",
        ],
        "suggests": ["weekly", "reflection"],
    },
    "weekly": {
        "tools": [
            "python3 ~/.valor/evidence_cli.py list --from 2026-08-10 --to 2026-08-14",
            "python3 ~/.valor/evidence_cli.py weekly-summary-save",
            "fixture: jira.json · github.json",
        ],
        "suggests": ["reflection", "prep"],
    },
    "reflection": {
        "start": True,
        "tools": [
            "python3 ~/.valor/evidence_cli.py export --from 2026-02-12 --to 2026-08-13",
            "python3 ~/.valor/collect_transcripts.py",
            "git log --author=alex",
            "fixture: github.json · jira.json",
        ],
        "suggests": ["upward-feedback", "evidence-stats"],
    },
    "upward-feedback": {
        "tools": [
            'python3 ~/.valor/evidence_cli.py search "meeting_notes"',
            "fixture: meeting_notes.md · one_on_one_doc.md",
        ],
        "suggests": ["setup", "evidence-stats"],
    },
    "evidence-stats": {
        "tools": ["python3 ~/.valor/evidence_cli.py stats"],
        "suggests": ["reflection", "briefing", "quiet"],
    },
    "setup": {
        "start": True,
        "tools": [
            "python3 ~/.valor/evidence_cli.py framework-validate",
            "python3 ~/.valor/evidence_cli.py state-set current_level M2",
        ],
        "suggests": ["no-integrations", "briefing"],
    },
    "no-integrations": {
        "tools": [],
        "suggests": ["briefing", "quiet"],
    },
    "quiet": {
        "tools": [],
        "suggests": ["briefing", "reflection"],
    },
}


# --------------------------------------------------------------------------
# provenance: what a capture was recorded with

def content_hash(command: str) -> str:
    """Short hash of what produced a capture's output: the command file (if the
    capture is of a command) and the always-on rule."""
    m = re.fullmatch(r"/valor-([a-z-]+)", command)
    parts = []
    if m and (REPO / "commands" / f"{m.group(1)}.md").exists():
        parts.append((REPO / "commands" / f"{m.group(1)}.md").read_bytes())
    parts.append((REPO / "rules" / "valor-agent.md").read_bytes())
    # LF only: git may check files out with CRLF, and the stamps were made from LF blobs.
    return hashlib.sha1(b"".join(p.replace(b"\r\n", b"\n") for p in parts)).hexdigest()[:8]


def stale_captures(entries: list[dict]) -> list[str]:
    """Captures whose recorded hash differs from the current command + rule: the
    product text changed after they were recorded. A report, never a failure."""
    out = []
    for e in entries:
        recorded = e.get("captured_with", {}).get("hash")
        if recorded and recorded != content_hash(e["command"]):
            out.append(f"{e['id']} (recorded with {e['captured_with']['version']} {recorded}, "
                       f"now {content_hash(e['command'])})")
    return out


# --------------------------------------------------------------------------
# the landing page's "real output" excerpt, taken VERBATIM from a capture

# Each block is a heading and capture lines. A line must appear in the capture
# exactly (list markers and emphasis marks aside), or the build fails: the page
# cannot show text the product did not produce.
EXCERPTS = {
    "hero-briefing": {
        "capture": "briefing",
        "blocks": [
            ("Priorities", "list", [
                "Finish the refund idempotency key (PROJ-231 / #419 draft) -- week goal 1, \"the one that matters\"",
            ]),
            # No heading: the capture's own line, label and sentence together.
            ("", "line", [
                "**Needs confirmation:** the #checkout rate-limit message is carried as \"not sent\" but can't be verified from here — confirm or drop?",
            ]),
            ("Schedule", "list", [
                "10:30–13:30 #1 Refund idempotency key *(deep — today's only deep block)*",
            ]),
        ],
        "footnote": "Recorded output from the demo profile.",
    },
}

_CODE_RE = re.compile(r"(#\d+|PROJ-\d+|\d\d:\d\d–\d\d:\d\d|docs/[\w./-]+)")
_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+")


def _source(line: str) -> str:
    """A capture line as written, minus its list marker. A line shown on the page
    must equal one of these EXACTLY (emphasis marks and underscores included)."""
    return _LIST_MARKER_RE.sub("", line.strip()).strip()


def _heading_text(line: str) -> str | None:
    m = re.match(r"^#{1,6}\s+(.*?)\s*$", line.strip())
    return m.group(1) if m else None


_CODE_SPAN_RE = re.compile(r"(`[^`]*`)")


def _unemph(text: str) -> str:
    """Drop markdown emphasis pairs (*x*, **x**) for display. Literal * or _ stay,
    and a `code span` is left alone (so `src/*.py` and `tests/*.py` keep their stars)."""
    parts = _CODE_SPAN_RE.split(text)
    return "".join(
        p if i % 2 else re.sub(r"(\*{1,2})(\S(?:.*?\S)?)\1", r"\2", p) for i, p in enumerate(parts))


def _inline(text: str) -> str:
    """Escape, and wrap ids/times/paths and `code spans` in <code>."""
    out = []
    for i, seg in enumerate(_CODE_SPAN_RE.split(text)):
        if i % 2:  # `code span`: shown as code, backticks dropped, content untouched
            out.append(f"<code>{html.escape(seg[1:-1], quote=False)}</code>")
            continue
        parts = _CODE_RE.split(html.escape(seg, quote=False))
        out.append("".join(f"<code>{p}</code>" if j % 2 else p for j, p in enumerate(parts)))
    return "".join(out)


def _inline_bold(text: str) -> str:
    """A capture line shown whole: **label** becomes <strong>; the rest as usual."""
    out, last = [], 0
    for m in re.finditer(r"\*\*(.+?)\*\*", text):
        out.append(_inline(_unemph(text[last:m.start()])))
        out.append(f"<strong>{_inline(m.group(1))}</strong>")
        last = m.end()
    out.append(_inline(_unemph(text[last:])))
    return "".join(out)


def render_excerpt(name: str, spec: dict, entries: list[dict]) -> str:
    entry = next((e for e in entries if e["id"] == spec["capture"]), None)
    if entry is None:
        sys.exit(f"excerpt {name}: no capture {spec['capture']!r}")
    lines = entry["output"].splitlines()
    available = {_source(ln) for ln in lines}
    headings = {h for h in (_heading_text(ln) for ln in lines) if h}
    out = []
    for heading, kind, picked in spec["blocks"]:
        if heading and heading not in headings:
            sys.exit(f"excerpt {name}: capture {spec['capture']!r} has no heading {heading!r}")
        for ln in picked:
            if "`" in ln:
                # Inline code is not rendered here: showing it would mean guessing how
                # markdown pairs backticks and stars. Pick a line without it.
                sys.exit(f"excerpt {name}: this line has a code span, which the excerpt does not "
                         f"render; pick another line: {ln!r}")
            if _source(ln) not in available:
                sys.exit(f"excerpt {name}: this line is not in capture {spec['capture']!r}: {ln!r}")
        if heading:
            out.append(f"                    <h4>{html.escape(heading)}</h4>")
        if kind == "line":
            out += [f"                    <p>{_inline_bold(_source(ln))}</p>" for ln in picked]
        elif kind == "list":
            out.append("                    <ul>")
            out += [f"                      <li>{_inline(_unemph(_source(ln)))}</li>" for ln in picked]
            out.append("                    </ul>")
        else:
            sys.exit(f"excerpt {name}: unknown block kind {kind!r}")
        out.append("")
    out.append(f'                    <p class="footnote">{html.escape(spec["footnote"])}</p>')
    return "\n".join(out) + "\n"


def apply_excerpts(index_text: str, entries: list[dict]) -> str:
    """Rewrite each `<!-- excerpt:NAME:start --> ... <!-- excerpt:NAME:end -->` block."""
    for name, spec in EXCERPTS.items():
        starts = len(re.findall(rf"<!-- excerpt:{re.escape(name)}:start(?=[\s>-])[^>]*-->", index_text))
        ends = index_text.count(f"<!-- excerpt:{name}:end -->")
        if starts != 1 or ends != 1:
            sys.exit(f"website/index.html must have exactly one start and one end marker for "
                     f"{name!r} (found {starts} and {ends})")
        pattern = re.compile(
            rf"(<!-- excerpt:{re.escape(name)}:start(?=[\s>-])[^>]*-->\n)(.*?)(?:\s*)(<!-- excerpt:{re.escape(name)}:end -->)", re.S)
        if not pattern.search(index_text):
            sys.exit(f"website/index.html: the {name!r} end marker comes before its start marker")
        body = render_excerpt(name, spec, entries)
        index_text = pattern.sub(lambda m: m.group(1) + body.rstrip("\n") + "\n                    " + m.group(3), index_text, count=1)
    return index_text


def parse(path: Path) -> dict:
    """Parse a capture: `key: value` lines, a lone `---`, then the output."""
    raw = path.read_text()
    if "\n---\n" not in raw:
        sys.exit(f"{path.name}: missing the '---' separator between front matter and output")
    head, _, body = raw.partition("\n---\n")

    entry = {}
    for line in head.splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            sys.exit(f"{path.name}: front-matter line is not 'key: value': {line!r}")
        entry[key.strip()] = value.strip()

    missing = [k for k in REQUIRED if not entry.get(k)]
    if missing:
        sys.exit(f"{path.name}: front matter missing {missing}")
    if entry["act"] not in ACT_ORDER:
        sys.exit(f"{path.name}: act {entry['act']!r} is not one of {list(ACT_ORDER)}")

    cw = entry.pop("captured_with", "")
    parts = cw.split()
    if len(parts) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", parts[0]) or not re.fullmatch(r"[0-9a-f]{8}", parts[1]):
        sys.exit(f"{path.name}: front matter needs 'captured_with: <X.Y.Z> <8-hex hash>' "
                 f"(the version and content hash the capture was recorded with), got {cw!r}")
    entry["captured_with"] = {"version": parts[0], "hash": parts[1]}
    entry["output"] = body.rstrip("\n")
    if not entry["output"].strip():
        sys.exit(f"{path.name}: no output captured")
    return entry


def build() -> dict:
    files = sorted(CAPTURES.glob("*.md"))
    if not files:
        sys.exit(f"no captures found in {CAPTURES}")
    entries = [parse(p) for p in files]

    ids = [e["id"] for e in entries]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        sys.exit(f"duplicate capture ids: {sorted(duplicates)}")

    known = set(ids)
    unknown = set(SESSION) - known
    if unknown:
        sys.exit(f"SESSION references ids with no capture file: {sorted(unknown)}")
    missing = known - set(SESSION)
    if missing:
        sys.exit(f"captures with no SESSION entry (unreachable on the page): {sorted(missing)}")

    starts = []
    for entry in entries:
        flow = SESSION[entry["id"]]
        bad = [s for s in flow.get("suggests", []) if s not in known]
        if bad:
            sys.exit(f"{entry['id']}: suggests unknown ids {bad}")
        entry["tools"] = list(flow.get("tools", []))
        entry["suggests"] = list(flow.get("suggests", []))
        if flow.get("start"):
            starts.append(entry["id"])

    if not starts:
        sys.exit("no capture is marked as a session start")

    reachable = set(starts)
    frontier = list(starts)
    while frontier:
        for nxt in SESSION[frontier.pop()].get("suggests", []):
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    orphans = known - reachable
    if orphans:
        sys.exit(f"unreachable from any start — nothing offers these: {sorted(orphans)}")

    return {
        "generated_by": "examples/demo/build_transcripts.py",
        "captured_from": "examples/demo — a seeded profile with fictional data",
        "captured_on": CAPTURED_ON,
        "acts": list(ACT_ORDER),
        "start": starts,
        "entries": entries,
    }


def render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT, help="where to write the JSON")
    parser.add_argument(
        "--check", action="store_true",
        help="don't write; exit 1 if the existing file is out of date (used by CI)",
    )
    args = parser.parse_args()

    data = build()
    payload = render(data)
    index_old = INDEX.read_text()
    index_new = apply_excerpts(index_old, data["entries"])
    stale = stale_captures(data["entries"])
    if stale:
        # A report, not a failure: the product text changed after these were recorded.
        print(f"stale captures ({len(stale)} of {len(data['entries'])}): the command or rule they "
              "were recorded with has changed since:")
        for line in stale:
            print(f"  - {line}")
    if args.check:
        existing = args.out.read_text() if args.out.exists() else ""
        bad = []
        if existing != payload:
            bad.append(f"{args.out}")
        if index_old != index_new:
            bad.append(f"{INDEX} (the 'real output' excerpt)")
        if bad:
            print(f"out of date: {', '.join(bad)} — run: python3 examples/demo/build_transcripts.py")
            return 1
        print(f"transcripts: OK (in sync with {CAPTURES.name}/)")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(payload)
    INDEX.write_text(index_new)
    print(f"wrote {args.out} and the index excerpt — {len(data['entries'])} transcripts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
