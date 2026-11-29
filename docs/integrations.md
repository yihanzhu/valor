# Integrations

Valor commands pull data from external tools when available. Every command
works without any external integrations -- the local evidence store and git
history are always available.

## Configuration

Integrations are controlled by the `integrations` object in
`~/.valor/state.json`:

```json
{
  "integrations": {
    "github": true,
    "jira": true,
    "calendar": true,
    "news": true
  }
}
```

Set an integration to `false` to disable it. Disabled integrations are
skipped silently -- no probing, no "unavailable" messages.

The installer auto-detects `gh` CLI availability. `jira` and `calendar`
start as `false`; `/valor-setup` turns them on once it has confirmed the
corresponding tool is connected. `news` starts as `true`.

## Integration Matrix

Which integrations each command uses:

<!-- This table is verified against each command's valor:integrations declaration
(a comment near the command's title in commands/) by tests/test_command_docs.py.
If you change a cell here, update the matching command's declaration too — and
vice versa — or CI will fail. -->


| Command | GitHub | Jira | Calendar | News | Evidence (local) |
|---------|--------|------|----------|------|------------------|
| Morning Briefing | PRs to review, your open PRs, Monday catch-up | Active tickets, watched tickets, spare-capacity backlog pickups (unassigned/stale/High-priority) | Today's events, RSVP status, day-plan scheduling, OOO-aware suggest (records off-days, skips on OOO) | AI/ML, tech, world headlines, markets (US + Canada) pulse | Competency stats, coaching tone |
| PR Review Coach | **Required** -- fetches PR diff and metadata | -- | -- | -- | Records review evidence |
| PR Review Console | **Required** -- fetches PR diff and metadata to build the interactive C4 review console | -- | -- | -- | Records review-console evidence |
| Design Doc Coach | -- | Ticket lookup for context | -- | -- | Records design doc evidence |
| Weekly Reflection | Merged PRs, reviewed PRs | Tickets completed this week | -- | -- | Competency breakdown, trends |
| Evening Wrap-up | Optional: today's activity from your repos | Optional: today's ticket activity | Captures meeting notes from event attachments into evidence | -- | Today's entries, carry-forward |
| 1:1 Prep | Merged/reviewed PRs (optional) | Completed tickets (optional) | This week's working-day capacity (off-days/holidays) to frame goals; the actual 1:1 date for opt-in doc write-back | -- | Primary source: evidence + weekly summaries |
| Project Sync Prep | Project PRs since last sync (optional) | Project tickets since last sync (optional) | Identifies the next project sync | -- | Primary source: project progress since last sync |
| Performance Reflection | Coverage: merged PRs not in the log (optional) | Coverage: completed tickets not in the log (optional) | Coverage: meeting decisions not captured (optional) | -- | Primary source: the cycle's evidence mapped to competency + value (+ AI-tier when an entry or the framework supplies one); git + transcripts cross-checked for uncaptured work |
| Upward Feedback | -- | -- | -- | -- | Primary source: manager behaviors from meeting_notes + 1:1 evidence |

**Legend:** "Required" means the command cannot function without it. "--"
means the command does not use that integration. All other entries are
optional enrichment.

## Setup per Integration

### GitHub (`integrations.github`)

**Tool:** `gh` CLI

**Setup:**
```bash
gh auth login
```

**Used for:** PR metadata, PR diffs, issue lists, merged PR history.

**Auto-detected:** Yes -- the installer checks `gh auth status`.

### Jira (`integrations.jira`)

**Tool:** Atlassian MCP plugin or Jira-related slash commands

**Setup:** Install an Atlassian/Jira MCP plugin in your coding agent. Set
`jira_projects` in `~/.valor/state.json` to your project keys
(e.g. `["PROJ", "TEAM"]`).

**Used for:** Ticket lookup, JQL searches for active/stale/unassigned work.

**Auto-detected:** No -- defaults to `false`. `/valor-setup` (or you, in
`state.json`) sets it to `true` once the Jira tool is connected.

### Calendar (`integrations.calendar`)

**Tool:** Google Calendar MCP plugin or calendar-related slash commands

**Setup:** Install a Google Calendar plugin in your coding agent.

**Used for:** Today's meetings, RSVP status, prep suggestions, day-plan
scheduling, and meeting-notes capture from event attachments at wrap-up.

**Auto-detected:** No -- defaults to `false`. `/valor-setup` (or you, in
`state.json`) sets it to `true` once the calendar tool is connected.

### News (`integrations.news`)

**Tool:** WebSearch (built into most coding agents)

**Setup:** No setup required if your coding agent supports web search.

**Used for:** Morning briefing news section (AI/ML, tech, world headlines,
plus a US + Canada markets pulse).

**Auto-detected:** No -- defaults to `true`. Set to `false` if you don't
want news in briefings or your agent doesn't support web search.

## Local-Only Mode

If all integrations are set to `false`, Valor still works:

- **Morning Briefing:** Career coaching from evidence store, suggested
  priorities based on recent activity.
- **Evening Wrap-up:** Git log, evidence entries, carry-forward items.
  (Meeting-notes capture from calendar attachments requires Calendar and is
  skipped here.)
- **Weekly Reflection:** Evidence-based competency breakdown and trends.
- **Design Doc Coach:** Fully functional -- asks user for context directly.
- **1:1 Prep:** Fully functional from evidence store and weekly summaries.
- **Project Sync Prep:** Functional from the evidence store -- project progress since the last sync from recorded evidence.
- **Performance Reflection:** Fully functional -- the draft is built from the evidence store and career framework, and the coverage check still runs on local git history and agent transcripts. Enabled integrations only add optional coverage cross-checks (uncaptured PRs/tickets/meetings).
- **Upward Feedback:** Fully functional -- built entirely from the evidence store (meeting_notes + 1:1 evidence) and the optional 1:1 doc; no integrations used.
- **PR Review Coach:** Requires GitHub (cannot function without it).
- **PR Review Console:** Requires GitHub (cannot function without it).

This is a valid workflow for users who want career coaching without
connecting external services.
