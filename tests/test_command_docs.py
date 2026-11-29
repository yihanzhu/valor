import re
import subprocess
from pathlib import Path

import pytest

COMMANDS_DIR = Path("commands")


def test_wrapup_carry_forward_stays_under_valor_home():
    text = Path("commands/wrapup.md").read_text()
    assert "~/.valor/carry-forward/" in text
    assert ".claude/memories" not in text
    assert "MEMORY.md" not in text


def test_weekly_reflection_uses_explicit_week_window():
    text = Path("commands/weekly.md").read_text()
    assert "reflection_week_start" in text
    assert "reflection_week_end_exclusive" in text
    assert "previous ISO week" in text


# --- Integration check tests ---

COMMANDS_NEEDING_INTEGRATION_CHECK = [
    "briefing",
    "weekly",
    "design-doc",
    "pr-review",
    "prep",
]


@pytest.mark.parametrize("cmd", COMMANDS_NEEDING_INTEGRATION_CHECK)
def test_commands_reference_integrations(cmd):
    """Commands that use external tools must reference integrations from state.json."""
    text = (COMMANDS_DIR / f"{cmd}.md").read_text()
    assert "integrations" in text, f"{cmd} does not reference integrations"


@pytest.mark.parametrize("cmd", ["briefing", "weekly"])
def test_commands_with_jira_reference_integrations_jira(cmd):
    text = (COMMANDS_DIR / f"{cmd}.md").read_text()
    assert "integrations.jira" in text, f"{cmd} uses Jira but does not check integrations.jira"


@pytest.mark.parametrize("cmd", ["briefing", "weekly"])
def test_commands_with_github_reference_integrations_github(cmd):
    text = (COMMANDS_DIR / f"{cmd}.md").read_text()
    assert "integrations.github" in text, f"{cmd} uses GitHub but does not check integrations.github"


def test_prep_command_exists_and_references_evidence():
    text = Path("commands/prep.md").read_text()
    assert "evidence_cli.py" in text
    assert "weekly-summary-list" in text
    assert "career_framework.md" in text
    assert "routine-done --slot prep" in text


def test_reflection_command_is_evidence_driven_and_flags_uncertainty():
    """The performance-reflection command builds from the evidence store + career
    framework, honors the v4 status/role fields, and emits a confirm-before-submit
    flag list rather than asserting unknowns."""
    text = Path("commands/reflection.md").read_text()
    assert "evidence_cli.py export" in text                 # pulls the cycle's evidence
    assert "career_framework.md" in text or "framework-slice" in text
    assert "status" in text and "role" in text              # honors the v4 fields
    assert "Confirm before you submit" in text              # the flag list (headline)
    assert "do NOT auto-write" in text or "Generate-only" in text  # generate-only


def test_upward_feedback_command_is_evidence_driven_and_no_fabrication():
    """Upward feedback assembles manager behaviors from meeting_notes + 1:1 evidence,
    is generate-only, and never fabricates a manager behaviour when evidence is thin."""
    text = Path("commands/upward-feedback.md").read_text()
    assert "meeting_notes" in text                       # the mined signal
    assert "evidence_cli.py export" in text              # reads the evidence log
    assert "manager" in text.lower()                     # feedback is about the manager
    assert "do NOT auto-write" in text or "Generate-only" in text  # generate-only
    assert "fabricate" in text.lower() or "invent" in text.lower()  # anti-fabrication
    assert "/valor-prep" in text  # explicitly distinguished from the 1:1-prep command


def test_reflection_has_coverage_check_for_uncaptured_work():
    """Before drafting, the command cross-checks the window against local signals
    (git history + agent transcripts) to surface uncaptured work, without inventing
    any. Integrations are optional enrichment only."""
    text = Path("commands/reflection.md").read_text()
    assert "Coverage check" in text
    assert "git log" in text                       # local git signal
    assert "collect_transcripts.py" in text        # local transcript signal
    assert "uncaptured" in text.lower()
    assert "invent work" in text  # anti-fabrication guard ("do not invent work")


def test_wrapup_integrations_are_optional():
    """Wrap-up reads integrations but treats them as optional."""
    text = Path("commands/wrapup.md").read_text()
    assert "Integration Check" in text
    assert "primarily local" in text


# --- Verification gate wiring (Phase 1) ---

@pytest.mark.parametrize("cmd", ["briefing", "wrapup"])
def test_commands_invoke_verification_gate(cmd):
    """Briefing and wrap-up must run carried artifact claims through verify.py
    before re-asserting them (the anti-phantom gate)."""
    text = (COMMANDS_DIR / f"{cmd}.md").read_text()
    assert "verify.py" in text, f"{cmd} does not invoke the verification gate"
    assert "verification.enabled" in text, f"{cmd} ignores the gate kill switch"
    assert "confirm or drop" in text, f"{cmd} omits the demote-to-unverified behavior"


def test_briefing_backstops_missed_wrapup_notes():
    """If the wrap-up never captured the previous working day's meeting notes,
    the briefing must read them itself and let their decisions override the
    cached goals/carry-forward, without double-recording what the wrap-up has."""
    text = (COMMANDS_DIR / "briefing.md").read_text()
    assert "Previous-Day Meeting Notes" in text
    assert "meeting_notes" in text
    assert "--agent valor-morning-briefing --date" in text
    assert "wins" in text and "week_goals" in text


def test_utilities_documents_verification_gate():
    text = Path("src/utilities.md").read_text()
    assert "Verification Gate" in text
    assert "verify.py check" in text
    assert "perform_lookup" in text


def test_installer_syncs_verify_script():
    """verify.py must be copied into ~/.valor by the installer, or the gate
    never deploys."""
    text = Path("install.sh").read_text()
    assert 'src/verify.py" "$VALOR_HOME/verify.py' in text


def _fresh_state():
    """What a fresh install holds: every default comes from evidence_cli."""
    import src.evidence_cli as cli

    return cli._migrate_state_in_memory({})


def test_installer_seeds_verification_state():
    state = _fresh_state()
    assert state["verification"]["enabled"] is True
    assert state["escalate_in_one_on_one"] == []


# --- Day-planning wiring (Phase 2) ---

def test_briefing_invokes_day_planning():
    """Briefing must run the gap-fit pass and gate calendar writes."""
    text = Path("commands/briefing.md").read_text()
    assert "plan.py" in text, "briefing does not invoke the day-planning pass"
    assert "Day Plan" in text
    assert "calendar_auto_write" in text, "briefing ignores the write kill switch"
    assert "integrations.calendar" in text


def test_utilities_documents_day_planning():
    text = Path("src/utilities.md").read_text()
    assert "Day Planning & Calendar Write" in text
    assert "plan.py fit" in text
    assert "valor:task:" in text   # idempotency token
    assert "calendar_auto_write" in text


def test_installer_syncs_plan_script():
    """plan.py must be copied into ~/.valor by the installer."""
    text = Path("install.sh").read_text()
    assert 'src/plan.py" "$VALOR_HOME/plan.py' in text


def test_installer_seeds_planning_state():
    assert "calendar_auto_write" in _fresh_state()["planning"]


def test_day_plan_write_is_private():
    """Day-plan items must be written private (Google Task, or private event)."""
    text = Path("src/utilities.md").read_text()
    assert "Google Task" in text          # preferred private target
    assert "visibility: private" in text  # private-event fallback
    btext = Path("commands/briefing.md").read_text()
    assert "private" in btext


def test_routine_times_derive_from_working_hours():
    """Setup derives briefing/wrap-up routine times from the working hours."""
    text = Path("commands/setup.md").read_text()
    assert "workday_start" in text and "workday_end" in text


# --- 1:1 prep: format-aware + chronic (lighter Phase 3) ---

def test_prep_drafts_in_doc_format_and_surfaces_chronic():
    text = Path("commands/prep.md").read_text()
    assert "one_on_one" in text            # reads the configured 1:1 doc
    assert "format" in text.lower()        # mirrors the doc's format
    assert "verify.py list" in text        # chronic-item source (lighter Phase 3)
    assert "escalation_threshold" in text  # chronic threshold
    assert "Chronic" in text               # surfaced as a section


def test_wrapup_captures_meeting_notes():
    """Wrap-up captures meeting notes (e.g. Gemini) into evidence so a sync whose
    notes live only on the calendar still informs later 1:1 prep / weekly, and it
    skips short recurring standups."""
    text = Path("commands/wrapup.md").read_text()
    assert "Capture Meeting Notes" in text
    assert "meeting_notes" in text                       # the evidence activity
    assert "attach" in text.lower()                      # reads event attachments
    assert "standup" in text.lower()                     # the skip-standups rule
    assert "integrations.calendar" in text               # gated on calendar


def test_prep_uses_captured_meeting_notes():
    """1:1 prep stays a pure evidence reader -- it uses the wrap-up-captured
    meeting_notes entries rather than re-reading the calendar itself."""
    text = Path("commands/prep.md").read_text()
    assert "meeting_notes" in text


@pytest.mark.parametrize("cmd", ["prep", "sync-prep", "reflection", "upward-feedback"])
def test_paste_ready_output_is_plain_text(cmd):
    """Paste-ready deliverables must be plain text -- markdown asterisks paste
    literally into the user's doc and break their formatting."""
    text = (COMMANDS_DIR / f"{cmd}.md").read_text()
    assert "plain text" in text.lower()
    assert "no `*`" in text  # the explicit no-asterisks rule


def test_installer_seeds_one_on_one_state():
    assert _fresh_state()["one_on_one"]["write_mode"] == "off"


def test_installer_seeds_prioritization_state():
    state = _fresh_state()
    assert state["prioritization"]["week_goals"] == []
    assert state["standing_rules"] == []


def test_tasks_command_retired():
    """/valor-tasks was folded into the briefing's spare-capacity pickups and the
    standalone command removed — assert no trace remains anywhere."""
    assert not Path("commands/tasks.md").exists()
    install = Path("install.sh").read_text()
    assert "valor-tasks" not in install and "task-identifier" not in install
    assert "Task Identifier" not in install          # the agent-summary list too
    for f in ("rules/valor-agent.md", "README.md", "docs/architecture.md",
              "commands/setup.md", "docs/getting-started.md", "docs/integrations.md"):
        assert "/valor-tasks" not in Path(f).read_text(), f
        assert "Task Identifier" not in Path(f).read_text(), f


def _extract_prune_orphans():
    install = Path("install.sh").read_text()
    start = install.index("prune_orphans() {")
    end = install.index("\n}\n", start) + len("\n}\n")
    return install[start:end]


def test_install_prune_orphans_removes_only_retired_valor_artifacts(tmp_path):
    """install.sh prunes orphaned valor-* commands/skills from a retired command,
    but NEVER touches a current command or a user's own (non-valor) files."""
    fn = _extract_prune_orphans()
    cmds = tmp_path / "commands"
    cmds.mkdir()
    skills = tmp_path / "skills"
    skills.mkdir()
    (cmds / "valor-briefing.md").write_text("x")   # in COMMAND_MAP -> keep
    (cmds / "valor-tasks.md").write_text("x")       # retired -> prune
    (cmds / "my-custom.md").write_text("x")         # user's own (non-valor) -> keep
    (skills / "valor-morning-briefing").mkdir()      # in COMMAND_MAP -> keep
    (skills / "valor-task-identifier").mkdir()       # retired -> prune
    (skills / "my-custom-skill").mkdir()             # user's own -> keep
    harness = (
        'set -euo pipefail\n'
        'COMMAND_MAP=("briefing:valor-briefing:valor-morning-briefing:d")\n'
        + fn +
        f'\nprune_orphans command "{cmds}"\nprune_orphans skill "{skills}"\n'
    )
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert {p.name for p in cmds.iterdir()} == {"valor-briefing.md", "my-custom.md"}
    assert {p.name for p in skills.iterdir()} == {"valor-morning-briefing", "my-custom-skill"}


def test_install_prune_orphans_noop_when_all_current(tmp_path):
    """When every deployed valor-* artifact is still in COMMAND_MAP, prune removes nothing."""
    fn = _extract_prune_orphans()
    cmds = tmp_path / "commands"
    cmds.mkdir()
    (cmds / "valor-briefing.md").write_text("x")
    harness = (
        'set -euo pipefail\n'
        'COMMAND_MAP=("briefing:valor-briefing:valor-morning-briefing:d")\n'
        + fn + f'\nprune_orphans command "{cmds}"\n'
    )
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert {p.name for p in cmds.iterdir()} == {"valor-briefing.md"}


def test_install_prune_orphans_does_not_follow_symlinks(tmp_path):
    """A retired valor-* skill that is a SYMLINK must be unlinked, never followed —
    rm must not delete the link target's contents (which may live outside the dir)."""
    fn = _extract_prune_orphans()
    skills = tmp_path / "skills"
    skills.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("keep me")
    (skills / "valor-task-identifier").symlink_to(outside, target_is_directory=True)  # retired + symlinked
    harness = (
        'set -euo pipefail\n'
        'COMMAND_MAP=("briefing:valor-briefing:valor-morning-briefing:d")\n'
        + fn + f'\nprune_orphans skill "{skills}"\n'
    )
    r = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert not (skills / "valor-task-identifier").is_symlink()      # orphan symlink unlinked
    assert (outside / "precious.txt").read_text() == "keep me"      # target NOT followed/deleted


def test_install_calls_prune_orphans_for_each_target():
    """Each install target prunes after deploying (commands for Claude Code, skills
    for Codex/Cursor)."""
    text = Path("install.sh").read_text()
    assert text.count("prune_orphans ") >= 3  # the helper def uses "prune_orphans()", calls use "prune_orphans <kind>"
    assert "prune_orphans command " in text
    assert "prune_orphans skill " in text


def test_briefing_folds_in_spare_capacity_backlog():
    """The backlog-discovery /valor-tasks did is preserved as an optional
    spare-capacity pickup in the briefing (surfaced only when the day is light)."""
    text = Path("commands/briefing.md").read_text()
    assert "Spare capacity" in text
    assert "backlog" in text.lower()
    assert "task_identified" in text  # proactivity still recorded as evidence


def test_briefing_prioritizes_against_week_goals_and_dependencies():
    """The briefing ranks todos against the week's goals + standing-rule
    dependencies before planning, instead of by Jira status/recency alone."""
    text = Path("commands/briefing.md").read_text()
    assert "week_goals" in text
    assert "standing_rules" in text
    assert "Held (blocked)" in text                 # dependency-held items surfaced, not planned
    assert "Prioritize against the week" in text    # the §6.5 ranking pass exists


def test_prep_doc_write_back_is_opt_in_and_non_destructive():
    """1:1 write-back is opt-in, positional and idempotent; unattended runs write
    only a private staging doc, and the shared doc needs live approval."""
    text = Path("commands/prep.md").read_text()
    assert "context.one_on_one_write_mode" in text      # gated on the opt-in
    assert "Never use a whole-file replace" in text      # no update_file overwrite
    assert "Positional insert only" in text
    assert "[Draft by Valor, trim before copying]" in text  # staging marker
    assert "history keeps every revision" in text        # why no unreviewed shared write
    assert "nothing unreviewed ever goes into the shared" in text
    assert "verify the staging doc is private" in text
    assert "never writes the shared doc" in text         # unattended runs
    assert "[confirm]" in text                           # unevidenced claims flagged
    assert "fill only" in text and "empty" in text       # idempotent re-runs
    assert "actual 1:1 date" in text                     # dated from the calendar
    assert "stay **in chat**" in text                    # chronic/analysis not in doc
    assert "standing authorization for unattended runs" in text  # staging only
    assert "no manager set" in text                      # date fallback without state.manager
    assert "moved single instance" in text               # holiday reschedule dated correctly
    setup = Path("commands/setup.md").read_text()
    assert '"write_mode"' in setup and '"staging_doc"' in setup
    assert "shared with your manager" in setup


def test_prep_captures_week_goals():
    """1:1 prep extracts this week's goals from the doc into prioritization state
    (silently) so the briefing can rank against them."""
    text = Path("commands/prep.md").read_text()
    assert "week_goals" in text
    assert "prioritization" in text


def test_prep_learns_from_what_the_user_kept():
    """Before drafting, prep diffs its last draft against the entry the user
    kept, stores content-free shape rules, and lets them override defaults."""
    text = Path("commands/prep.md").read_text()
    assert "2.6.1 Learn from what the user kept" in text
    assert "edit_lessons" in text
    assert "rules are about shape" in text  # never store entry text or ids
    assert "override the generic" in text
    # A cut is a quality signal: never infer "leave it empty" or "user writes it".
    assert "quality signal, not a structural one" in text
    assert "ask the user once in chat" in text
    assert "not *whether*" in text
    # Learn from the whole doc and every draft pair, not just the latest entry.
    assert "Read the **whole doc**" in text
    assert "Pair every staging-doc entry" in text
    setup = Path("commands/setup.md").read_text()
    assert '"edit_lessons":[]' in setup  # state-set carries the field over


# --- Install script tests ---

def test_install_script_syntax():
    result = subprocess.run(
        ["bash", "-n", "install.sh"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"install.sh syntax error: {result.stderr}"


def test_install_script_contains_integrations():
    text = Path("install.sh").read_text()
    assert "detect_integrations" in text
    assert "--integrations" in text  # detected integrations are passed to the migrator


def test_installers_carry_no_state_defaults_and_call_the_migrator():
    """state.json defaults live in evidence_cli.DEFAULT_STATE only. Neither
    installer may carry its own copy; both call `state-migrate`."""
    install = Path("install.sh").read_text()
    assert "STATEJSON" not in install and "<<STATEJSON" not in install
    assert "state-migrate" in install
    skill = Path("skills/setup/SKILL.md").read_text()
    assert "cat > ~/.valor/state.json" not in skill
    assert '"coaching_mode"' not in skill and '"briefing_count"' not in skill
    assert "state-migrate" in skill


# --- Integration matrix <-> command declaration contract -----------------
#
# Each workflow command declares its integration surface in a machine-readable
# comment near its title, e.g.:
#     <!-- valor:integrations github=optional jira=optional calendar=optional news=none -->
# (values: required | optional | none). The docs/integrations.md Integration
# Matrix must agree with those declarations cell-for-cell. This enforces the
# doc/behavior contract mechanically: change a command's integration surface and
# the matrix is forced to follow (and vice versa), instead of being re-audited
# by hand each release.

INTEGRATIONS = ("github", "jira", "calendar", "news")
_DECL_VALUES = ("required", "optional", "none")

# docs/integrations.md matrix display-name -> command file stem.
# setup.md is intentionally excluded: it *configures* integrations, it does not
# consume them as a data source, so it has no matrix row and no declaration.
MATRIX_NAME_TO_CMD = {
    "Morning Briefing": "briefing",
    "PR Review Coach": "pr-review",
    "PR Review Console": "pr-console",
    "Design Doc Coach": "design-doc",
    "Weekly Reflection": "weekly",
    "Evening Wrap-up": "wrapup",
    "1:1 Prep": "prep",
    "Project Sync Prep": "sync-prep",
    "Performance Reflection": "reflection",
    "Upward Feedback": "upward-feedback",
}
NON_WORKFLOW_COMMANDS = {"setup"}

_DECL_RE = re.compile(r"<!--\s*valor:integrations\s+(.*?)\s*-->")


def _parse_command_declaration(stem):
    """Return {integration: required|optional|none} from a command's
    `<!-- valor:integrations ... -->` declaration."""
    text = (COMMANDS_DIR / f"{stem}.md").read_text()
    match = _DECL_RE.search(text)
    assert match, (
        f"commands/{stem}.md is missing its "
        "<!-- valor:integrations github=... jira=... calendar=... news=... --> declaration"
    )
    decl = {}
    for token in match.group(1).split():
        key, sep, val = token.partition("=")
        assert sep and key in INTEGRATIONS, f"{stem}: bad integration token '{token}'"
        assert val in _DECL_VALUES, (
            f"{stem}: bad value '{val}' for {key} (want one of {_DECL_VALUES})"
        )
        decl[key] = val
    missing = set(INTEGRATIONS) - set(decl)
    assert not missing, f"{stem}: declaration missing {sorted(missing)}"
    return decl


def _classify_matrix_cell(cell):
    """Map a matrix cell to required | optional | none."""
    text = cell.strip()
    if text in ("", "--", "—", "-"):
        return "none"
    if "required" in text.lower():
        return "required"
    return "optional"


def _parse_integration_matrix():
    """Parse the Integration Matrix table in docs/integrations.md into
    {display_name: {integration: required|optional|none}}."""
    doc = Path("docs/integrations.md").read_text()
    assert "## Integration Matrix" in doc, "docs/integrations.md lost its Integration Matrix"
    section = doc.split("## Integration Matrix", 1)[1].split("\n## ", 1)[0]
    rows = [ln for ln in section.splitlines() if ln.strip().startswith("|")]
    assert len(rows) >= 3, "Integration Matrix table not found / malformed"
    header = [c.strip() for c in rows[0].strip().strip("|").split("|")]
    col = {}
    for integ in INTEGRATIONS:
        matches = [i for i, h in enumerate(header) if h.lower() == integ]
        assert matches, f"matrix header has no '{integ}' column: {header}"
        col[integ] = matches[0]
    matrix = {}
    for row in rows[2:]:  # rows[0]=header, rows[1]=separator
        cells = [c.strip() for c in row.strip().strip("|").split("|")]
        if len(cells) != len(header):
            continue
        name = cells[0].replace("*", "").strip()
        matrix[name] = {integ: _classify_matrix_cell(cells[col[integ]]) for integ in INTEGRATIONS}
    return matrix


def test_integration_matrix_matches_command_declarations():
    """The docs/integrations.md matrix must agree, cell for cell, with each
    command's valor:integrations declaration."""
    matrix = _parse_integration_matrix()
    assert set(matrix) == set(MATRIX_NAME_TO_CMD), (
        f"matrix commands {sorted(matrix)} != expected {sorted(MATRIX_NAME_TO_CMD)}; "
        "update MATRIX_NAME_TO_CMD and the matrix together"
    )
    mismatches = []
    for name, stem in MATRIX_NAME_TO_CMD.items():
        decl = _parse_command_declaration(stem)
        for integ in INTEGRATIONS:
            if matrix[name][integ] != decl[integ]:
                mismatches.append(
                    f"{name} ({stem}.md) / {integ}: matrix='{matrix[name][integ]}' "
                    f"vs command declares '{decl[integ]}'"
                )
    assert not mismatches, (
        "Integration matrix <-> command declaration drift:\n  " + "\n  ".join(mismatches)
    )


def test_every_workflow_command_is_declared_and_in_the_matrix():
    """Every command except setup must declare its integrations and have a
    matrix row, so a new command can't silently skip the contract."""
    stems = {p.stem for p in COMMANDS_DIR.glob("*.md")}
    expected = set(MATRIX_NAME_TO_CMD.values()) | NON_WORKFLOW_COMMANDS
    assert stems == expected, (
        f"command set changed: {sorted(stems)} != {sorted(expected)}. A new workflow "
        "command needs a valor:integrations declaration + a matrix row (or, if it does "
        "not consume integrations like setup, add it to NON_WORKFLOW_COMMANDS)."
    )
    for stem in MATRIX_NAME_TO_CMD.values():
        _parse_command_declaration(stem)  # asserts presence + validity


def test_command_integration_flags_match_declaration():
    """Any `integrations.<name>` flag a command's prose gates on must be declared
    as used (required/optional), never 'none' — catches a command that starts
    using an integration without updating its declaration."""
    token_re = re.compile(r"integrations\.(github|jira|calendar|news)")
    violations = []
    for stem in MATRIX_NAME_TO_CMD.values():
        text = (COMMANDS_DIR / f"{stem}.md").read_text()
        decl = _parse_command_declaration(stem)
        for integ in set(token_re.findall(text)):
            if decl[integ] == "none":
                violations.append(
                    f"{stem}.md gates on integrations.{integ} but declares it 'none'"
                )
    assert not violations, "\n".join(violations)


# --- Doc / site surface coverage -----------------------------------------
#
# `/valor-pr-console` shipped documented in docs/integrations.md only -- the one
# surface a test already forced -- and stayed missing from the README table, the
# architecture agent table, and the website for a full release. These tests put
# the remaining user-facing surfaces under the same contract, so the next new
# command can't be announced on one surface and forgotten on three.

ALL_COMMAND_STEMS = sorted(set(MATRIX_NAME_TO_CMD.values()) | NON_WORKFLOW_COMMANDS)

# Spelled-out counts, for the website's prose claim.
_COUNT_WORDS = {
    9: "Nine", 10: "Ten", 11: "Eleven", 12: "Twelve", 13: "Thirteen",
    14: "Fourteen", 15: "Fifteen",
}


@pytest.mark.parametrize("stem", ALL_COMMAND_STEMS)
def test_readme_documents_every_command(stem):
    """Every command appears in the README (agent table + command list)."""
    text = Path("README.md").read_text()
    assert f"/valor-{stem}" in text, (
        f"README.md never mentions /valor-{stem} -- add it to the "
        '"What Valor Does Today" table and the Commands list'
    )


@pytest.mark.parametrize("stem", ALL_COMMAND_STEMS)
def test_architecture_documents_every_command(stem):
    """Every command has a row in the architecture agent table."""
    text = Path("docs/architecture.md").read_text()
    assert f"/valor-{stem}" in text, (
        f"docs/architecture.md never mentions /valor-{stem} -- add a row to the "
        "Agent Architecture table"
    )


def test_architecture_states_the_real_agent_count():
    n = len(ALL_COMMAND_STEMS)
    text = Path("docs/architecture.md").read_text()
    assert f"Valor has {n} discrete agents" in text, (
        f"docs/architecture.md must say 'Valor has {n} discrete agents' "
        f"({n} files in commands/)"
    )


def test_agent_rule_declares_every_command():
    """rules/valor-agent.md is the always-injected source of truth: its command
    table and its stated count must match commands/."""
    n = len(ALL_COMMAND_STEMS)
    text = Path("rules/valor-agent.md").read_text()
    assert f"**{n} agent commands**" in text, (
        f"rules/valor-agent.md must say '**{n} agent commands**'"
    )
    for stem in ALL_COMMAND_STEMS:
        assert f"/valor-{stem}" in text, (
            f"rules/valor-agent.md has no trigger row for /valor-{stem}"
        )


# --- Ambient coaching grounding (the always-on rule is all most agents read) ---

AGENT_RULE = Path("rules/valor-agent.md")
COACHING_REF = Path("src/coaching-ref.md")


def test_agent_rule_inlines_valid_competencies_and_activities():
    """The rule must name every valid competency slug and every ambient activity
    from coaching-ref's table — a bare placeholder led to invented footer
    headings and rejected `add` calls."""
    from src.evidence_cli import VALID_COMPETENCIES

    text = AGENT_RULE.read_text()
    missing = [c for c in VALID_COMPETENCIES if f"`{c}`" not in text]
    assert not missing, f"rules/valor-agent.md omits competency slugs {missing}"
    activities = re.findall(r"^\| `([a-z_]+)`", COACHING_REF.read_text(), re.MULTILINE)
    assert activities, "coaching-ref.md lost its Activity Classification table"
    missing = [a for a in activities if a not in text]
    assert not missing, f"rules/valor-agent.md omits activities {missing}"
    assert "{primary_competency}" not in text


def test_agent_rule_footer_uses_context_target_level():
    text = AGENT_RULE.read_text()
    assert "🎯 *{levels.target} would also:*" in text
    assert "[Target level] would also" not in text
    assert "re-run" in text and "evidence_cli.py context" in text


@pytest.mark.parametrize("path", [AGENT_RULE, COACHING_REF])
def test_no_ambient_footer_after_valor_command_output(path):
    """Ambient footers appended to a /valor-* command's or scheduled run's own
    output double-coach; both coaching surfaces must forbid it."""
    text = " ".join(path.read_text().split())
    assert (
        "No ambient footer, and no suggestions of other Valor commands, after "
        "the output of a `/valor-*` command or a scheduled Valor run"
    ) in text.replace("**", "")
    assert "at most once per deliverable" in text
    assert "After every completed task" not in text


@pytest.mark.parametrize("path", ["commands/briefing.md", "src/utilities.md"])
def test_credential_hard_rule(path):
    """Credential discovery must never print secret values into the transcript."""
    text = " ".join(Path(path).read_text().split())
    assert "**Credentials (hard rule):**" in text
    assert "`.env` files or environment variable values" in text
    assert '`[ -n "$VAR" ] && echo set`' in text


def test_website_workflow_count_matches_command_set():
    """The landing page's 'N on-demand workflows' claim must match commands/."""
    n = len(ALL_COMMAND_STEMS)
    word = _COUNT_WORDS.get(n)
    assert word, f"add {n} to _COUNT_WORDS in this test"
    text = Path("website/index.html").read_text()
    assert f"{word} on-demand workflows" in text, (
        f"website/index.html must say '{word} on-demand workflows' "
        f"({n} files in commands/)"
    )


def _case_body(text, flag):
    start = text.index(f"{flag})")
    body = text[start:text.index(";;", start)]
    # Drop comment lines so prose ("never pulls main") can't trip substring checks.
    return "\n".join(
        line for line in body.splitlines() if not line.lstrip().startswith("#")
    )


# The bug-prone silent auto-apply machinery (tag checkout + reinstall, re-exec,
# downgrade/dirty-tree guards) was stripped and deferred to issue #67. The update
# paths are now NOTIFY-ONLY: they surface a newer release and the manual update
# command, and never mutate anything. These tests lock that in.

def test_upgrade_is_notify_only():
    """--upgrade must resolve+notify, never pull, check out, re-install, or
    re-exec itself."""
    text = Path("install.sh").read_text()
    body = _case_body(text, "--upgrade")
    assert "resolve_newer_release" in body, "--upgrade should resolve the latest release"
    assert "print_update_instructions" in body, "--upgrade should print manual update steps"
    for banned in ("pull", "checkout", "exec bash", "--target all"):
        assert banned not in body, f"--upgrade must not self-mutate (found {banned!r})"


def test_auto_update_is_notify_only():
    """--auto-update is the agent-triggered path: notify only, never pull `main`,
    check out a tag, or re-install."""
    text = Path("install.sh").read_text()
    body = _case_body(text, "--auto-update")
    assert "resolve_newer_release" in body, "--auto-update should resolve the latest release"
    for banned in ("pull", "checkout", "exec bash", "--target all"):
        assert banned not in body, f"--auto-update must not self-mutate (found {banned!r})"


def test_no_self_mutating_update_machinery_remains():
    """The removed release-tag checkout/reinstall/re-exec glue must not leak back
    in (deferred to #67); nothing may silently track `main`."""
    text = Path("install.sh").read_text()
    for banned in ("VALOR_UPGRADE_REEXEC", "DID_UPGRADE_PULL",
                   "checkout_release_tag", "resolve_latest_release_tag",
                   "version_gt"):
        assert banned not in text, f"removed update machinery leaked back in: {banned!r}"


def test_clone_bootstrap_keeps_existing_checkout_unchanged():
    """Re-running the public bootstrap must reinstall the checked-out version,
    not silently move an existing checkout to `main`."""
    text = Path("install.sh").read_text()
    start = text.index("# --- Handle --clone early")
    end = text.index("# --- Command source files", start)
    body = text[start:end]
    assert "pull --ff-only" not in body
    assert 'git -C "$VALOR_CLONE_DIR" pull' not in body
    assert "leaving checkout unchanged" in body


# --- Utilities reference tests ---

def test_utilities_documents_integrations():
    text = Path("src/utilities.md").read_text()
    assert "integrations" in text
    assert "integrations.github" in text or "GitHub" in text
    assert "integrations.jira" in text or "Jira" in text


# --- Documentation tests ---

def test_integrations_doc_exists():
    assert Path("docs/integrations.md").exists()


def test_getting_started_doc_exists():
    assert Path("docs/getting-started.md").exists()


def test_getting_started_mentions_integrations():
    text = Path("docs/getting-started.md").read_text()
    assert "integrations" in text


def test_installer_delegates_migration_to_evidence_cli():
    # The schema migrator has ONE source of truth: evidence_cli._migrate_state_in_memory.
    # install.sh must delegate to `evidence_cli.py state-migrate` rather than carry
    # its own inline copy — the two had drifted to different key sets, and a
    # short-circuit pop bug once slipped through the duplicate. This test forbids a
    # reintroduction: the migration logic itself is covered in test_evidence_cli.py.
    install = Path("install.sh").read_text()
    assert 'evidence_cli.py" state-migrate' in install, \
        "install.sh must delegate schema migration to `evidence_cli.py state-migrate`"
    assert 'migrate_msg=$(python3 -c "' not in install, \
        "install.sh must not reintroduce an inline duplicate of the migrator"


def test_installer_reads_schema_version_from_evidence_cli():
    # The installer derives the schema version from evidence_cli.py's
    # STATE_SCHEMA_VERSION instead of hardcoding a second literal that could drift.
    install = Path("install.sh").read_text()
    assert "STATE_SCHEMA_VERSION" in install, \
        "install.sh should read STATE_SCHEMA_VERSION from evidence_cli.py"
    assert "schema_version=16" not in install, \
        "install.sh must not hardcode a schema-version literal"


# --- Verification-gate lifecycle <-> spec contract --------------------------
#
# The phantom-send incident showed prose instructions drift; these tests pin
# the spec<->runtime vocabulary so a renamed/removed subcommand or a spec that
# stops referencing the lifecycle fails CI instead of silently regressing.

VERIFY_SPEC_SURFACES = (
    "commands/wrapup.md",
    "commands/briefing.md",
    "src/utilities.md",
    "src/coaching-ref.md",
)


def test_verify_subcommands_named_in_specs_exist():
    """Every `verify.py <subcommand>` a spec mentions must exist in verify.py's
    argparse, and vice-versa for the lifecycle trio the specs depend on."""
    src_text = Path("src/verify.py").read_text()
    registered = set(re.findall(r'add_parser\(\s*\n?\s*["\']([a-z-]+)["\']', src_text))
    assert {"register", "reconcile", "carry-write"} <= registered
    used = set()
    # Invocation-shaped mentions only ("verify.py <cmd> --flag", "`verify.py
    # <cmd>`", or end-of-line) — prose like "verify.py is unavailable" doesn't
    # name a subcommand. Under-capture is fine: the assert is used ⊆ registered.
    invocation = re.compile(r"verify\.py\s+([a-z][a-z-]*)(?=\s+--|\s*`|\s*$)", re.MULTILINE)
    for surface in VERIFY_SPEC_SURFACES:
        used |= set(invocation.findall(Path(surface).read_text()))
    unknown = used - registered
    assert not unknown, f"specs reference verify.py subcommands that don't exist: {sorted(unknown)}"
    assert {"register", "reconcile"} <= used  # the lifecycle is actually invoked


def test_wrapup_runs_the_claims_lifecycle():
    """Wrap-up must register claims, consume the reconcile worklist, and write
    the carry-forward via carry-write (cache-stamped statuses) — not raw Write."""
    text = Path("commands/wrapup.md").read_text()
    assert "verify.py register" in text
    assert "verify.py reconcile" in text
    assert "carry-write" in text
    assert "from:me" in text          # the broad send-sweep before asking
    assert "Gate:" in text            # printed gate-summary line


def test_briefing_consumes_context_claims_with_default_deny():
    text = Path("commands/briefing.md").read_text()
    assert "context.claims" in text
    assert "stale_needs_check" in text
    assert "Default-deny" in text
    assert "parked" in text           # confirm-only expiry honored
    assert "Gate:" in text


def test_ambient_registers_send_claims_at_draft_time():
    """coaching-ref (on-demand, zero always-loaded cost) must tell the ambient
    flow to register a send-claim when it records a drafted communication."""
    text = Path("src/coaching-ref.md").read_text()
    assert "verify.py register" in text
    assert "--confirm-only" in text


def test_coaching_ref_documents_deliverable_tagging():
    """Ambient coaching must tell the flow to tag a deliverable's evidence with
    status/role/value/ai_tier as it records it, so forward evidence is
    review-accurate — and to omit (never invent) a tag it's unsure of."""
    text = Path("src/coaching-ref.md").read_text()
    assert "--status" in text
    assert "--role" in text
    assert "--value" in text
    assert "--ai-tier" in text
    assert "never invent one" in text   # the AI-tier safety guarantee
    assert "blank is honest" in text    # omit-when-unsure guidance


def test_context_embeds_claims_worklist():
    text = Path("src/evidence_cli.py").read_text()
    assert "context_claims_summary" in text
    assert '"claims"' in text


# --- Meeting typing + ad-hoc prep (from the 2026-06-11 missed-prep incident) --

def test_two_person_meeting_is_one_on_one_only_for_manager():
    """'Exactly two attendees -> 1:1' misfired on a colleague design-doc review
    (typed 1:1 -> no prep). 1:1 is manager-only; any other 2-person meeting is a
    project discussion (prep-worthy)."""
    for surface in ("commands/briefing.md", "src/utilities.md"):
        text = Path(surface).read_text()
        assert "ONLY" in text and "manager" in text, surface
        assert "project discussion" in text, surface
        # a distinct prep-worthy category — NOT project_sync, so a colleague
        # discussion never triggers auto sync-prep / last-sync bookkeeping /
        # the new-project alert
        assert "`discussion`" in text, surface
        assert "auto sync-prep" in text, surface


def test_briefing_preps_adhoc_meetings_and_mines_agenda():
    text = Path("commands/briefing.md").read_text()
    assert "ad-hoc" in text                  # one-offs are prep-typed on the spot
    assert "Mine conversations" in text      # agenda from Slack/evidence, not title
    assert "Parked ≠ unprepped" in text      # parking never suppresses prep


def test_wrapup_sweep_captures_commitments():
    """The from:me sweep must also net commitments made directly in Slack
    (booked meetings, read-ahead asks) — agent sessions never see those."""
    text = Path("commands/wrapup.md").read_text()
    assert "commitments net" in text
    assert "carry-forward item" in text


def test_wrapup_sweep_captures_incoming_asks():
    """`from:me` is blind to asks directed AT the user (review requests, "can you
    take a look?"). A `to:me` / mentions pass nets those as owed carry-forward
    items, deduped against asks already answered from:me."""
    text = Path("commands/wrapup.md").read_text()
    assert "to:me" in text
    assert "no reply from you" in text   # an unanswered incoming ask is owed
    assert "double-carry" in text        # dedup against an already-answered ask


# --- OOO awareness (from the 2026-06-30 "runs on every weekday" flag) -------
#
# cmd_context is offline, so OOO awareness reaches the suggest-gate only via the
# ooo_dates state list the briefing records from the calendar. These pin the
# briefing/wrapup behavior so a refactor can't quietly drop it.

def test_briefing_records_ooo_dates_and_skips_on_ooo():
    text = Path("commands/briefing.md").read_text()
    assert "ooo_dates" in text                 # records full-day OOO from the calendar
    assert "context.ooo.today" in text         # short-circuits when today is OOO
    assert "outOfOffice" in text


def test_wrapup_skips_on_ooo():
    text = Path("commands/wrapup.md").read_text()
    assert "context.ooo.today" in text


def test_prep_frames_goals_against_weekly_capacity():
    text = Path("commands/prep.md").read_text()
    assert "working days" in text              # computes the week's real capacity
    assert "context.ooo.dates" in text         # subtracts recorded OOO days
    assert "integrations.calendar" in text     # gated on the calendar integration


def test_briefing_overcommit_is_capacity_aware():
    text = Path("commands/briefing.md").read_text()
    assert "working days left this week" in text
    assert "context.ooo.dates" in text


# --- Day-plan follow-through (from the 2026-06-12 briefing flags) -----------

def test_briefing_renders_partial_deep_blocks():
    text = Path("commands/briefing.md").read_text()
    assert "partial: true" in text and "remains for the next deep block" in text


def test_wrapup_audits_planned_vs_done():
    """Planned ≠ done: wrap-up must verify each day-plan item instead of letting
    tomorrow's briefing assume yesterday's plan executed itself."""
    text = Path("commands/wrapup.md").read_text()
    assert "planned ≠ done" in text
    assert "today_priorities" in text


# --- Finished-goal retention (from the 2026-06-17 re-planned-done-goals flag) --
#
# Goals finished in a meeting/demo leave no PR/ticket for the §6 claim gate to
# catch. The wrap-up marks them into prioritization.completed_goals at capture
# time; the briefing retires by READING status instead of re-inferring
# completion from free-text evidence every morning (the scan silently
# under-fired and re-planned two finished goals two mornings running).

def test_wrapup_marks_completed_week_goals():
    text = Path("commands/wrapup.md").read_text()
    assert "completed_goals" in text
    assert "state-set prioritization" in text   # read-modify-write; week_goals untouched
    assert "partial or ambiguous progress leaves it open" in text  # default-deny


def test_briefing_retires_goals_by_status_then_backstop():
    text = Path("commands/briefing.md").read_text()
    assert "completed_goals" in text
    assert "retired by status" in text   # primary pass: read status, no inference
    assert "Backstop scan" in text       # the evidence scan is now only secondary


def test_briefing_checks_overnight_replies():
    """A reply that lands between wrap-up and briefing must flip 'chase X' into
    'read and respond' — the wrap-up cannot have seen it."""
    text = Path("commands/briefing.md").read_text()
    assert "Overnight replies" in text
    assert "last_wrapup_timestamp" in text


def test_briefing_retires_completed_week_goals():
    """A finished week goal must stop generating tasks (the staging test was
    re-planned twice after the job was already deployed and exercised) —
    the briefing checks the week's evidence before ranking against a goal."""
    text = Path("commands/briefing.md").read_text()
    assert "Retire completed goals" in text
    assert "non-retired" in text
    assert "--limit 0" in text  # unbounded scan — default limit drops early-week entries


# --- Onboarding-surface accuracy (issue #58) --------------------------------
#
# Both onboarding surfaces — the plugin skill (skills/setup/SKILL.md) and the
# /valor-setup command (commands/setup.md) — had drifted from the shipped
# command set, and SKILL.md pinned a stale "state_schema_version": 2 literal
# (code was already at 19) while re-implementing state seeding inline. These
# pin the surfaces to the CANONICAL command set (the files in commands/*.md) so
# a stale count/list or a reintroduced schema literal fails CI instead of
# shipping. The expected command set is derived from commands/*.md, never a
# hand-maintained list, so the tests themselves can't go stale.

SKILL_SETUP = Path("skills/setup/SKILL.md")
COMMAND_SETUP = Path("commands/setup.md")


def _canonical_command_stems():
    """The canonical command set is exactly the files in commands/*.md."""
    return {p.stem for p in COMMANDS_DIR.glob("*.md")}


def test_skill_setup_has_no_hardcoded_schema_version():
    """SKILL.md must not pin a state_schema_version literal — it drifts from
    evidence_cli.STATE_SCHEMA_VERSION (the root cause here). Seeding is
    delegated to the CLI's state-migrate instead."""
    text = SKILL_SETUP.read_text()
    assert not re.search(r'state_schema_version["\s:]*\d', text), (
        "skills/setup/SKILL.md hardcodes a state_schema_version number; seed via "
        "`evidence_cli.py state-migrate` instead so the schema can't drift"
    )
    assert "state-migrate" in text, (
        "SKILL.md should seed state.json via `evidence_cli.py state-migrate`"
    )


@pytest.mark.parametrize("doc", [SKILL_SETUP, COMMAND_SETUP])
def test_onboarding_surface_has_no_stale_command_count(doc):
    """Neither onboarding surface may pin a command/agent COUNT that disagrees
    with the number of files in commands/*.md — that literal (e.g. "the 8 Valor
    commands") silently goes stale as commands are added or removed."""
    n = len(_canonical_command_stems())
    text = doc.read_text()
    stale = sorted({
        int(m.group(1))
        for m in re.finditer(r"(\d+)\s+Valor\s+(?:command|agent)s?", text, re.I)
        if int(m.group(1)) != n
    })
    assert not stale, (
        f"{doc} pins a Valor command/agent count {stale} != actual {n} "
        f"({sorted(_canonical_command_stems())})"
    )


def test_setup_command_agent_list_covers_every_command():
    """The /valor-setup 'Your Valor agents' list must reference every command in
    commands/*.md by its /valor-<stem> slash command, derived from the canonical
    source so the list can't silently omit one — it was missing Performance
    Reflection (/valor-reflection) and Upward Feedback (/valor-upward-feedback)."""
    text = COMMAND_SETUP.read_text()
    parts = text.split("Your Valor agents:", 1)
    assert len(parts) == 2, "commands/setup.md lost its 'Your Valor agents:' list"
    listing = parts[1].split("```", 1)[0]
    missing = [
        stem for stem in sorted(_canonical_command_stems())
        if f"/valor-{stem}" not in listing
    ]
    assert not missing, (
        f"'Your Valor agents' list omits {missing}; add each as /valor-<stem>"
    )


def test_skill_setup_delegates_config_and_states_limited_helpers():
    """SKILL.md must delegate framework/level config to /valor-setup (not
    duplicate it) and be honest that the plugin path installs a LIMITED helper
    set, pointing at install.sh for the helpers the commands actually invoke."""
    text = SKILL_SETUP.read_text()
    assert "/valor-setup" in text, "SKILL.md must delegate config to /valor-setup"
    assert "install.sh" in text, "SKILL.md must point at install.sh for the full set"
    assert re.search(r"limited", text, re.I), (
        "SKILL.md must state the plugin path installs a limited helper set"
    )
    for helper in ("verify.py", "plan.py", "focus.py", "collect_transcripts.py"):
        assert helper in text, (
            f"SKILL.md should name {helper} as an install.sh-only helper"
        )


def test_specs_map_user_dismissals_to_dropped_never_completion():
    """'Not needed / not mine / stop mentioning this' must record the terminal
    `dropped` verdict — `resolved` would log abandoned work as an achievement."""
    for cmd in ("wrapup", "briefing"):
        text = Path(f"commands/{cmd}.md").read_text()
        assert "--result dropped" in text, cmd
        assert "not mine" in text, cmd
    wrapup = Path("commands/wrapup.md").read_text()
    assert "Never write a completion\n   evidence row for a dropped item" in wrapup


def test_weekly_triages_parked_and_long_unresolved_claims():
    """The specs say the weekly owns parked confirm-only claims; the weekly must
    actually walk them (and long-unresolved ones) through keep / drop / reframe."""
    text = Path("commands/weekly.md").read_text()
    assert "verify.py reconcile" in text
    assert "parked" in text
    assert "--result dropped" in text
    for verb in ("**keep**", "**drop**", "**reframe**"):
        assert verb in text


def test_briefing_followup_makes_corrections_stick():
    """'Done / not mine / stop mentioning X' must change state, not just the
    order: a verdict for claims, muted_ids for live sources, goal status, the
    calendar block — and any re-plan starts from a fresh calendar."""
    text = Path("commands/briefing.md").read_text()
    followup = text[text.index("## Follow-Up Interaction"):]
    assert "--result resolved" in followup and "--result dropped" in followup
    assert "state-set muted_ids" in followup
    assert "completed_goals" in followup
    assert "valor:task:" in followup
    assert "Re-fetch today's calendar first" in followup and "plan.py fit" in followup
    gathering = text[text.index("## Data Gathering"):text.index("### 1. Jira Tickets")]
    assert "context.muted_ids" in gathering   # filtered before ranking


# `gh pr list` needs a repo checkout, so it fails in scheduled runs started
# from anywhere else; CHANGED takes DURING/AFTER/BEFORE, never a comparison.
GH_SEARCH_PRS_JSON_FIELDS = {
    "assignees", "author", "authorAssociation", "body", "closedAt",
    "commentsCount", "createdAt", "id", "isDraft", "isLocked", "isPullRequest",
    "labels", "number", "repository", "state", "title", "updatedAt", "url",
}


def _fenced_blocks(text):
    return re.findall(r"```[^\n]*\n(.*?)```", text, re.DOTALL)


@pytest.mark.parametrize("path", sorted(COMMANDS_DIR.glob("*.md")) + [Path("src/utilities.md")],
                         ids=lambda p: p.name)
def test_spec_queries_work_from_any_directory(path):
    for block in _fenced_blocks(path.read_text()):
        assert not re.search(r"^\s*gh pr list\b", block, re.MULTILINE), path
        assert not re.search(r"\bchanged\s*[<>=]", block, re.IGNORECASE), path
        for fields in re.findall(r"gh search prs .*--json[ =](\S+)", block):
            assert set(fields.split(",")) <= GH_SEARCH_PRS_JSON_FIELDS, (path, fields)


def test_specs_use_gh_search_prs_for_merged_and_reviewed():
    for cmd in ("weekly", "briefing", "prep"):
        text = (COMMANDS_DIR / f"{cmd}.md").read_text()
        assert "gh search prs --author=@me --merged --merged-at=" in text, cmd
        assert "gh search prs --reviewed-by=@me --merged --merged-at=" in text, cmd
    weekly = (COMMANDS_DIR / "weekly.md").read_text()
    assert 'status CHANGED DURING ("REFLECTION_WEEK_START", "REFLECTION_WEEK_END_EXCLUSIVE")' in weekly


def test_briefing_sync_prep_never_schedules_in_unattended_runs():
    text = (COMMANDS_DIR / "briefing.md").read_text()
    step = text[text.index("**Sync prep**"):text.index("## Monday / Return-from-Absence Mode")]
    step = " ".join(step.split())
    assert "Scheduled or unattended run" in step
    assert "never call `create_scheduled_task`" in step
    assert "opt-in; off by default" in step
    # One-off tasks leave their folders behind; cleanup is prefix- and date-bound.
    assert "self-delete" not in text
    assert "do **not** delete themselves" in step
    assert "starts with `valor-sync-prep-` and whose date is before today" in step


def test_installer_defaults_auto_sync_prep_off():
    assert _fresh_state()["project_focus"]["auto_sync_prep"] is False
