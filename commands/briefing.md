
# Valor Morning Briefing

<!-- valor:integrations github=optional jira=optional calendar=optional news=optional -->

Generate a comprehensive morning briefing that cross-references the user's work
items, surfaces opportunities for career growth, and provides relevant news.

**OOO check (do this first).** If `context.ooo.today` is `true`, you're out of
office today — **don't generate a briefing.** Reply with one line — *"You're OOO
today — skipping the briefing. I'll run a catch-up when you're back."* — and
stop. (Your return is handled by Monday/Return-from-Absence Mode, which already
catches up on anything that moved while you were away.) This applies equally when
a scheduled routine fires the briefing on an OOO day.

## Integration Check

Use `context.integrations` from the session-start context (already loaded).
For any integration set to `false`, skip all sections that depend on it
entirely -- do not probe for the tool and do not print a skip message.

| Integration | Sections skipped when `false` |
|-------------|-------------------------------|
| `jira`      | Jira Tickets (1) |
| `github`    | GitHub PRs (2), Monday catch-up PR queries |
| `calendar`  | Calendar (3) |
| `news`      | News (4) |

Career Coaching (5) and Evidence are always available (local).

## Data Gathering

Gather data from all enabled sources in parallel using direct tool calls
(Shell, WebSearch, etc.). Do not delegate data gathering to Task subagents --
the commands are known, fast, and do not require discovery or exploration.

If an enabled source fails at runtime (e.g. `gh` not authenticated), note it
once and suggest the user either fix the tool or set the integration to `false`
in state.json.

**Credentials (hard rule):** never `cat`, `grep`, `echo` or `env`/`printenv`-dump
shell rc files (`~/.zshrc`, `~/.bashrc`, ...), `.env` files or environment
variable values -- anything printed lands in the transcript. Only check
presence: `[ -n "$VAR" ] && echo set`. If a credential is missing, say so and
let the user fix it.

**Drop muted ids before anything is ranked.** `context.muted_ids` holds the
stable ids (`owner/repo#N`, issue keys) the user said to stop mentioning (see
Follow-Up). Remove every gathered item whose id is in that list — review
requests, watched or assigned tickets, backlog pickups — before focus (§5.5) and ranking, so
it never reaches Priorities, On your radar, Spare capacity, or the day plan.
Don't announce the filtering.

### 1. Jira Tickets

**Preferred: Atlassian MCP**

Check if Atlassian MCP tools are available by looking in the MCP tools directory.
If `jira_search_issues` (or similar) exists, use it with these JQL queries:

- Assigned to current user, status in (In Progress, To Do, Blocked, In Review):
  `assignee = currentUser() AND status IN ("In Progress", "To Do", "Blocked", "In Review") ORDER BY status, updated DESC`
- Recently updated tickets the user is watching:
  `watcher = currentUser() AND updated >= -2d ORDER BY updated DESC`

**Fallback: Jira slash commands**

If Atlassian MCP is not available, check for any
Jira-related slash command (look for commands matching `*jira*`). If found,
read and use it to search for tickets.

**If nothing is available:** Skip the Jira section. If `integrations.jira` is
`true`, note: "Jira tools not found -- install an Atlassian/Jira plugin, or
set `integrations.jira` to `false` in `~/.valor/state.json`."

### 2. GitHub PRs

Use `gh` CLI via the Bash tool. Prefer `gh search prs` over `gh pr list`
because it works globally (no git repo context required):

```bash
# PRs requesting your review
gh search prs --review-requested=@me --state=open --json number,title,author,createdAt,url,repository --limit 20

# Your open PRs
gh search prs --author=@me --state=open --json number,title,createdAt,url,repository --limit 20
```

If `gh` is not authenticated, skip and note: "GitHub: `gh auth login` needed,
or set `integrations.github` to `false` in `~/.valor/state.json`."

For cross-team detection: if a PR's repository or author is outside the user's
typical scope (based on evidence store history), flag it as "cross-team."

### 3. Calendar

**Check for calendar slash commands:** Check for any Google
Calendar or calendar-related slash command (look for commands matching
`*google*` or `*calendar*`). If found, read and use it to fetch today's events.

**If not available:** Skip. If `integrations.calendar` is `true`, note:
"Calendar tools not found -- install a Google Calendar plugin, or set
`integrations.calendar` to `false` in `~/.valor/state.json`."

**RSVP status (mandatory):** After fetching the event list, retrieve full
details for each event (including attendee response statuses). For each event:

1. **Check the user's own RSVP** (`responseStatus` where `self: true`).
   Use it for planning; in the rendered Schedule, flag only the exceptions
   (*tentative*, *needsAction*) — accepted is the default and goes unlabeled.
2. **Filter out declined events.** If the user has declined, show it with
   strikethrough (~~event~~) rather than as an active commitment.
3. **Check other attendees for small meetings** (<=5 attendees). If a key
   attendee has declined, note it -- e.g., "Alice: declined". This prevents
   prepping for meetings that won't happen.
4. **Distinguish today vs. next-week preview.** Only today's accepted/tentative
   events affect priority suggestions. Next-week events are informational.

**Record out-of-office days.** While you have the calendar open, collect every
**full-day `outOfOffice`** event in the window you scanned (today through the
look-ahead) and persist their dates, so the auto-suggest stops offering the
briefing/wrap-up/weekly on days you're off — `cmd_context` is offline and can't
read the calendar itself, so this is its only OOO signal:
```bash
python3 ~/.valor/evidence_cli.py state-set ooo_dates '["YYYY-MM-DD", ...]'
```
Pass **today + future** OOO dates only (drop past ones — `state-set` replaces the
whole list; reconcile against `context.ooo.dates`). If you discover here that
**today** is a full-day OOO that wasn't already recorded, write the list and then
honor the OOO check above — stop with the one-line skip rather than finishing the
briefing.

### 3.5 Previous-Day Meeting Notes (backstop for a missed wrap-up)

Meeting decisions normally reach the briefing through the wrap-up, which reads
each meeting's notes doc and records a `meeting_notes` evidence entry (wrap-up
§1.7). If the wrap-up didn't run, or ran late in another session, those decisions
never land, and the briefing ranks against yesterday's assumptions. That's how
a task a 1:1 had just taken off the user's plate came back as priority #1. Skip
this step if `integrations.calendar` is `false`.

1. **Find the previous working day.** Go back one day at a time, skipping
   weekends and the dates in `context.ooo.dates`.
2. **List that day's substantive meetings.** Fetch its calendar events and apply
   the same filter as wrap-up §1.7: only events with a notes-doc attachment
   (e.g. Gemini "Notes by Gemini"), skipping short recurring standups.
3. **Find what's already captured.** Run
   `python3 ~/.valor/evidence_cli.py list --from <that day> --limit 0` and keep
   the `meeting_notes` entries dated that day. A meeting that already has one is
   covered.
4. **Read each uncovered meeting's notes doc.** Use the same docs reader as
   wrap-up §1.7. Pull out only the user's action items and the decisions that
   were agreed. Record each one exactly as wrap-up §1.7 does, but with
   `--agent valor-morning-briefing --date <that day>`, so a late wrap-up skips it.
5. **Apply what you find in this run.** A meeting decision is newer than the
   cached `week_goals`, the carry-forward and the focus rotation, and it wins
   over all of them:
   - work the meeting removed (descoped, reassigned, paused) leaves Priorities
     and the day plan;
   - an action item the user took becomes a candidate todo for §6.5;
   - a moved sync date goes into the §5.5 focus resolve.

   Name the source in the priority line (e.g. "per yesterday's 1:1"), so the
   user can see why the order changed.

The check runs every morning, not only when `last_wrapup_date` is stale, so it
also catches a wrap-up that ran but missed a meeting. If every meeting is already
covered, the cost is one calendar read and one evidence list. Without a docs
reader, record the meeting with its notes link (as wrap-up does) and add one
"Needs confirmation" line: *"[meeting] notes unread — check for decisions."*

### 4. News

Use the WebSearch tool to search for **general** current news. Always
include the current date in search queries to anchor results.

**Coverage window:** The news section covers a continuous timeline from
the last briefing to now -- no gaps, no overlaps.

Use `context.briefing_meta.news_window_start` (ISO 8601 timestamp from the
session-start context). The coverage window is:

  `[news_window_start, now)`

For example, if last briefing was Tuesday 10:00 AM and this briefing is
Wednesday 9:00 AM, cover news published between Tuesday 10 AM and
Wednesday 9 AM.

Translate the window into search terms:

- **Same-day re-run** (< 12 hours): `"[topic] news today [Month Day Year]"`
- **Next-day** (12-36 hours): `"[topic] news today [Month Day Year]"`
- **Weekend gap** (2-3 days): `"[topic] news this week [Month Year]"`
- **Extended absence** (4+ days): `"[topic] news past week [Month Year]"`
  and select a few more headlines (2-3 per category).

Always search for **broad, general topics** -- never narrow the search
query to the user's work areas:

- `"AI ML research news [window] [date]"` -- general AI/ML
- `"tech industry news [window] [date]"` -- general tech
- `"world news headlines [window] [date]"` -- general world
- `"stock market today S&P 500 Nasdaq Dow futures [date]"`,
  `"TSX Canada stock market today [date]"`, and
  `"10-year Treasury yield oil WTI USD/CAD today [date]"` -- markets
  (US + Canada): indices, pre-market/futures, and macro levers

**Work area relevance annotations:** After collecting headlines, check if
any naturally overlap with the user's `user_work_areas` from state.json.
If a headline is relevant, add a brief inline note explaining the
connection. Do NOT force relevance -- only annotate when there is a genuine
match. Most headlines will have no annotation and that is fine.

**Recency filter (mandatory):** Only include articles published within
the coverage window. Discard anything published before
`last_briefing_timestamp`, even if highly relevant. If a result has no
clear publication date, use WebFetch to check the article page. If still
unclear, skip it.

This filter governs the AI/ML, Tech, and World article slots. The **Markets**
slot is exempt for its *reference data* -- the prior session's close, macro
levels, and the week/month trend are retrospective by design and should be
reported regardless of the window. Any *driver story* the Markets slot cites
should still come from within the coverage window.

Select **1-2 headlines per category** — the most consequential, not the most
numerous. For AI/ML news, add a brief note on relevance to the user's work if
applicable.

**Markets (US + Canada):** A market pulse, not a list of standalone headlines,
and not just a day's up/down number -- a single session says little on its own.
Gather at full depth, but **render in 3 lines** (US · Canada & macro · trend &
watch) plus an optional sourced driver story — see Briefing Format.

**First, fix the market state.** US and Canadian markets (S&P 500, Nasdaq, Dow,
S&P/TSX Composite) all trade 9:30 AM - 4:00 PM Eastern. Convert the current time
to ET, compare against that window, and frame the slot accordingly:

- **Pre-open** (before 9:30 ET -- the usual case for a ~9 AM ET briefing): write
  a morning note. Recap the *prior* session's close and why, then today's
  pre-market/futures direction and the day's scheduled catalysts. Do not report
  a "today" index level -- nothing has traded yet.
- **Open** (9:30-16:00 ET): report live intraday levels, marked "as of [time] ET".
- **Closed / weekend / holiday**: report the most recent close and say which
  session it was. US and Canadian holidays differ -- if one market is open and
  the other closed, report each on its own footing.

**Gather, at full depth** (then compress into the 3 rendered lines — keep the
numbers and the *why*, drop the prose):

1. **US.** S&P 500, Nasdaq, Dow -- direction and magnitude (or futures, if
   pre-open). Name the sector leadership (e.g. tech/AI led, industrials lagged)
   and any notable **divergence** between the indices -- the contrast is usually
   the real signal.
2. **Canada (TSX).** S&P/TSX Composite, with its own drivers -- it is
   energy/financials/materials heavy, so it often moves on oil and rates rather
   than with US tech.
3. **Macro levers.** The cross-asset drivers behind the moves: US 10-year
   Treasury yield, WTI crude oil, USD/CAD, and gold. These explain the *why*, and
   the oil/CAD lines matter for a Canadian reader.
4. **Why.** Tie the moves together in 1-2 sentences -- rates/Fed, an inflation or
   jobs print, major earnings, commodities. Cite one specific story.
5. **Trend.** Put the day in context with the recent trajectory pulled from
   current reporting: past-week and past-month direction and magnitude, notable
   streaks ("4th straight down session"), and distance from a reference point
   ("near a record high," "~8% off its peak"). Read this from sources each
   morning -- do not store or compute it from prior briefings.
6. **What to watch.** The next scheduled catalyst -- a Fed meeting, CPI or jobs
   print, or a major earnings report -- especially anything landing today.

Index/level moves need no URL; any specific story you cite still follows the
**Source URLs** rule below (specific article, never a "markets today" hub/roundup
page). No work-area relevance annotation -- this slot is general-interest. If a
macro level, the driver story's specific-article URL, or the trend is missing
from the first round of results, run one targeted follow-up search before
dropping it -- never fabricate a figure. Skip the slot only if no reliable
market data is available.

**Source URLs:** Every news headline must be plain text, with the source URL on
an indented line below. The link must point to the **specific article** — never a
homepage, section, topic, or daily-roundup/aggregator page (e.g. `site.com/`,
`site.com/topic/ai`, or a "news briefs for [date]" roundup). Those drop the reader
into dozens of unrelated items — the #1 complaint about this section. Prefer the
article permalink WebSearch returns; if a result only yields a hub/section page,
`WebFetch` it and cite the specific story's link instead. If a headline has no
specific-article URL, omit it rather than linking a hub or showing it unsourced.

### 5. Career Coaching

**Check if evidence store exists** at `~/.valor/evidence.sqlite`.

If it exists, query it using the evidence CLI:
```bash
python3 ~/.valor/evidence_cli.py stats
```

Use these counts to identify:
- Strongest competency area (highest count)
- Gap areas (lowest count or zero)
- Specific opportunities tied to today's work items

**If evidence store doesn't exist or is empty:** Skip the coaching line
entirely. Don't show empty placeholders.

**Render as one line, or not at all.** The stats feed the *ranking* (§6.5) and
spare-capacity pickups; the briefing itself shows at most a single 🦅 line
naming one gap competency and the **specific action today** that builds it. No
strongest-area recap, no counts list. If no today action genuinely fits, omit it.

**Competency reference** (from `valor/src/evidence_cli.py`):
- Subject Matter (`subject_matter`): technical designs, clean code, ML concepts
- Industry Knowledge (`industry_knowledge`): awareness of tools, methods, algorithms
- Collaboration (`collaboration`): cross-team alignment, task identification
- Autonomy & Scope (`autonomy_scope`): independent execution, PR reviews beyond own scope, design docs
- Leadership (`leadership`): go-to expert, design decisions, identifying improvements

**Ground every suggestion — no bare-metric nudges.** A low competency count is a
signal to *look*, not a license to manufacture a task. Before surfacing a
knowledge-sharing action (publish a write-up / 1-pager / doc), require **precedent
or an explicit reason**, and cite it:
- Does Confluence show your team or the parent epic documenting similar work?
  (search it — don't assume.)
- Does the career framework name this behavior for the target level?
- Is there a finished artifact actually ready to share?

If you can cite ≥1, surface it **with that evidence** (e.g. "the epic's sibling
tickets all have Confluence write-ups; yours is the gap"). If you can't, **don't
surface it** — a low metric alone is not a to-do. Same bar for Suggested
Priorities: each carries its grounded *why*, never a bare number.

### Coaching Tone Evolution

Use `context.briefing_meta.tone_tier` (pre-computed from briefing count):

- **onboarding:** Explain what each competency means and why the suggested
  action matters. E.g., "Cross-team PR reviews build Leadership visibility --
  senior engineers are expected to review beyond their direct scope."
- **developing:** Concise nudges with data. E.g., "Cross-team review
  ratio: 10% (target: 25%). Sam's #123 is a good candidate."
- **established:** Data only. E.g., "Cross-team: 10/25%. #123 available."

### 5.5 Project Focus (filter to the current project — run before Priorities)

If `context.project_focus.enabled` is `false` (the default), skip this and
surface all projects as usual. When it's on, the user works **one project at a
time** and has deliberately deferred the others for a later cycle — mixing in
deferred work is noise, so resolve the current focus and filter to it.

Resolve the focus:

- **meeting_derived** (`context.project_focus.mode`): the focus follows a
  recurring per-project sync meeting (you work on whichever project's sync is
  next). Look at the **upcoming calendar** (next ~3 weeks), match event titles
  against the configured sync labels (`python3 ~/.valor/focus.py config` shows
  them — each maps a title fragment to a project), build the dated sync list,
  then:
  ```bash
  python3 ~/.valor/focus.py resolve --syncs '[{"project":"...","date":"YYYY-MM-DD"}, ...]'
  ```
- **manual**: `focus.py resolve` returns the user's set `current_project`.

Apply the result:

- **`current_project` is empty** → focus couldn't be determined; **fail open**
  (don't filter — surface everything). Never hide every project on a misconfig.
- Otherwise, **classify each candidate ticket/PR by reading it** (epic /
  component / labels / content — not a key prefix, since two projects can share a
  prefix) and **keep only items belonging to `current_project`.** Off-focus items
  are **hidden entirely** — not shown under a "later" heading — across
  Priorities, Schedule, and On your radar. A PR that only
  needs your approval still counts as off-focus: a review is a focus session, not
  a click, and the user has asked to hold that boundary.
- **`transition_today` is true** (the focus just flipped — today is the first working day after a sync):
  lead Priorities with a one-time hand-off line, e.g. *"Focus shifts to
  [current_project] this cycle; [next_project] resumes after its sync on
  [next_sync_date]."* Outside the transition, do not preview the off-focus project
  at all.

This is cheap: reuse the §3 calendar read + one `focus.py` call.

**Project & meeting intelligence (every briefing).** Reconcile your recurring
meetings against the **catalog** (each meeting categorized; `focus.py config`
shows the current one). This is a **daily drift-check** — known meetings stay
silent, only genuinely new ones surface — so there's no periodic gate:

1. Build the list of your **current recurring meeting titles** (scan **~3–4
   weeks** so biweeklies are caught; recurring only — has a `recurringEventId`;
   dedupe by title), then:
   ```bash
   python3 ~/.valor/focus.py catalog-diff --current '["Title A", "Title B", ...]'
   ```
2. **Categorize the `new` meetings (and ALL on a `seed`) from the signals, not the
   name.** Before deciding, use the signals **already in the calendar payload (all
   free — no fetch)**: the **description**, the **attendees** (same recurring small
   group → standup; **exactly two → `1:1` ONLY if the other attendee is the
   user's manager** (`state.manager` / the configured 1:1 sync; if neither is
   configured, type a recurring manager-style 1:1 by its title and confirm
   once) — any other 2-person meeting is a **project discussion**: categorize
   it **`discussion`** (prep-worthy, but NOT a `project_sync` — it must never
   trigger auto sync-prep, last-sync bookkeeping, or the new-project alert;
   a clearly-casual 2-person chat — coffee, donut — stays `social`); broad
   invite → social), the **cadence +
   duration** (short + frequent → standup; monthly → demo/huddle), and the
   **attachment titles** ("…Project Plan" → project_sync; "…Agenda/Notes" → a
   working meeting). Also honor known **team names** from memory — a team's sync is
   a `standup`, not a `project_sync`. Categories: `1:1` / `discussion` / `focus` /
   `personal` / `standup` / `project_sync` / `team_planning` / `social` /
   `demo_huddle` / `external` / `other`. **Only if the free signals still don't resolve it** (or you
   can't tell team-vs-project) spend a content fetch: open an attached doc →
   Confluence (the project/topic) → Slack (recent context, e.g. a project you were
   just onboarded to). For a `project_sync`, record which **project**. On a `seed`,
   after categorizing, list them and flag any you're **unsure** about for a
   one-line confirm — catch misclassifications upfront, not weeks later. **Tag how
   you decided each** — `source: "signals"` (the free payload was enough) or
   `source: "fetch"` (you had to open a doc / Confluence / Slack) — and pass it
   through to `catalog-sync`. When any meeting needed a fetch, add a one-line note
   (*"opened 'X''s doc to classify it as project_sync"*); those mark where the
   signal heuristic is weak and worth revisiting over time.
3. **Surface, don't swallow — but only once.** A `project_sync` whose project is
   **neither in your focus mapping (`project_focus.syncs`) nor in
   `project_focus.parked_projects`** is a candidate new project — pin a
   top-of-briefing **Heads up**: *"'X' looks like a new project (Y, per its
   docs/Slack) — add it to your rotation?"* On confirm, append `{project, match}`
   to `syncs`; **if the user declines or defers, append the project to
   `parked_projects`** (via `state-set` on the whole `project_focus` block) so the
   *daily* check never re-asks — a parked project (one you joined but set aside)
   must not nag every morning. A `gone` project_sync prompts *"drop project Y?"*.
   Do this **even on a `seed`** (cold start): categorize everything, then flag the
   unmapped, **unparked** project_syncs — don't silently absorb a third project.
4. Write the categorized catalog:
   ```bash
   python3 ~/.valor/focus.py catalog-sync --entries '[{"title":"...","category":"project_sync","project":"Y"}, ...]'
   ```

### 6. Verification Gate (anti-phantom — run before Priorities)

Yesterday's `today_priorities` (from state) and the carry-forward file are
**claims, not facts**. The phantom-propagation bug is the briefing re-asserting
"PROJ-42 1-pager unposted (week 14)" — or planning a calendar block around a
message that was sent yesterday — on a guess nobody ever checked.

**Your worklist already arrived: `context.claims`** (loaded at session start).
Do not re-derive claims from carry-forward prose — the runtime enumerated every
open claim for you. Process it:

1. `context.claims.stale_needs_check` — run each entry's embedded `lookup` with
   the matching tool (Atlassian/Slack/Drive MCP; `github_pr` entries are usually
   auto-resolved already), then
   `verify.py record --type <T> --id "<ID>" --result <resolved|unresolved|unverified>`
   (when the lookup shows a PR **closed unmerged**, `--result dropped --by gh`; a lookup
   with method `ask_repo` has no command: ask the user which repository the claim is
   about instead of guessing, and never record it against the current checkout).
   **resolved** → done: drop it from priorities and, if it closes a streak,
   record the completion. **unresolved** → surface with the real `day_count`.
   **dropped** (an auto-checked PR closed without merging) → moot: leave it out
   entirely, and record no completion.
2. `context.claims.unverifiable` — confirm-only claims: ask the user
   ("confirm or drop?"). **Skip entries marked `parked`** — they've gone
   unanswered 3+ mornings; the weekly owns them now.
3. `context.claims.unstamped_assertions` — claim-shaped lines in the
   carry-forward with no registered claim behind them (a bypassed or hand-edited
   wrap-up). Tell the user in one line, register the real ones
   (`verify.py register`), and treat their assertions as unverified until checked.

**User corrections are verdicts.** An answer of "done" records
`--result resolved`. "Not needed", "don't bother", "moot", "not mine", or
"stop mentioning this" records
`verify.py record --type <T> --id "<ID>" --result dropped --reason "<short>"` —
terminal: the claim leaves every worklist and is **never** recorded as a
completion. Items under the carry-forward's "Dropped" section are history;
never resurface them.

**Default-deny:** an artifact claim may appear in Priorities, On your radar, or
the coaching line **only with a fresh verdict from this run's gate**
(`fresh`, or just recorded). Anything else — unverified, never-checked,
confirm-only, unstamped — goes under "Needs confirmation" as
"unverified — confirm or drop?", never as a numbered priority, never with an
advanced "week N / Nd" figure. Doing nothing must be the safe path.

After processing, print the gate summary in the briefing's footer line:
`Gate: K claims — R resolved · U unresolved · V unverified` (compressible to
`Gate K: R resolved · U unresolved · V unverified`).

**Overnight replies (conversational items):** a verified send isn't the end of
the loop. For each carried conversational item — a sent message awaiting a
reply, a review you're chasing, a "loop in X" follow-up — run one quick Slack
check of that thread/DM for activity since `state.last_wrapup_timestamp`
(if unset, since yesterday morning) — yesterday's wrap-up cannot have seen
anything that arrived after it ran. This check runs whenever Slack is
available, independent of the verification kill switch below. A
reply flips the task: "chase X" / "draft follow-up to X" becomes "read X's
reply and respond" — never plan a loop-in to someone whose answer is already
sitting in the channel.

- If `context.verification.enabled` is `false`, skip this step.
- If `context.claims` is missing (older runtime), fall back to the per-claim
  protocol in `~/.valor/utilities.md` ("Verification Gate"):
  `verify.py check --type <TYPE> --id "<ID>"` for each carried artifact claim.

**Don't manufacture downstream tasks.** A "publish / write up / document X" item
is a real priority only once the upstream work it describes has actually reached
a publishable stage (the ticket is resolved, or a finished draft exists — confirm
it, don't assume). Until then, keep it as a *coaching nudge* ("when X lands, a
short write-up is strong industry_knowledge evidence"), never a numbered priority
or a carry-forward claim. Surfacing the write-up before the work is done is what
turns an unfinished investigation into a recurring "publish the 1-pager" ghost.
When you do record a claim, identify it by its **stable id** (ticket key, PR
number, doc title) — not a prose phrasing that drifts day to day — so the same
item stays one claim instead of fragmenting into near-duplicates.

### 6.5 Prioritize against the week's goals + dependencies (before the Day Plan)

Runs after focus (§5.5) and the gate (§6), before the Day Plan (§7). The candidate
todos are already focus-filtered and verified; this step decides their **order** so
the plan schedules the *right* work — not just the most recently-updated ticket
(the failure mode: a downstream "In Progress" task outranking the week's actual
goal). Read the inputs from the session-start context: `context.prioritization`
(`week_goals` — this week's ordered goals; `week_goals_stale`; `week_start_current`
— the authoritative ISO-Monday) and `context.standing_rules` (durable
sequencing/priority corrections, e.g. *"Task B waits until task A ships"*; a separate top-level field).

**Refresh goals when stale — silently, never ask.** If `week_goals_stale` is true
(new week) or `week_goals` is empty, and a docs reader is available and
`one_on_one.doc` is set, **read the 1:1 doc** (the same capability `/valor-prep`
uses) and extract this week's goals *by meaning* — the short list of what the user
said they're driving this week (format varies per person; don't assume a section).
The 1:1 *meeting's* captured notes (`activity: meeting_notes`) are a secondary
cross-check on what was actually agreed. Store and move on — set `week_start` to
`context.prioritization.week_start_current` **verbatim** (don't compute it yourself,
or the stale check will never match):
```bash
python3 ~/.valor/evidence_cli.py state-set prioritization \
  '{"week_goals": ["..."], "week_start": "<context.prioritization.week_start_current>", "goals_source": "one_on_one_doc"}'
```
This writes only the goals block; `standing_rules` live in their own key and are
untouched here. No doc/reader available → keep the cached goals (or none) and rank
without goal weighting. Never block, never ask to confirm.

**Retire completed goals before ranking against them.** A week goal is a static
Monday snapshot; the work moves all week. Retire in two passes — the durable
signal first, the scan only as a backstop:

1. **Read `context.prioritization.completed_goals`** — week goals the wrap-up
   already confirmed done (typically a meeting decision or a demo: completions
   with no PR/ticket for the §6 gate to catch). Such a goal is
   **retired by status** — no scan, no inference. Trust it; this is what stops
   the daily re-derivation that re-planned finished goals.
2. **Backstop scan** for any goal *not* already in `completed_goals`: scan this
   week's evidence (`evidence_cli.py list --from <week_start> --limit 0` —
   unbounded; the default limit drops early-week entries late in the week) for
   proof it is substantially done — a completion entry, a deploy-and-exercised
   record, an explicit correction saying so. **Ambiguous progress evidence
   keeps the goal open** — retiring needs proof, the same default-deny ethos as
   the §6 gate. (A goal you retire here that the wrap-up never marked is the
   capture gap surfacing, not a duplicate — the next wrap-up owns marking it.)

A goal retired by **either** pass is shown "✓ done (per wrap-up / <date>
evidence)" and **stops generating tasks** — the failure mode is a finished goal
re-spawning a deep block every morning ("test in staging" planned twice after
the pipeline was already deployed and exercised). A genuine residual (e.g.
"re-validate after the fix-PR merges") is gated on its blocker — a Held item,
not a revival of the goal.

**Rank the candidate todos**, in this order:
1. **Dependencies first (hard rule, not a tie-breaker).** Apply `standing_rules`: a
   todo blocked behind unfinished upstream is **held** — listed under "Held
   (blocked)", *never* as a numbered priority — until its blocker is done.
2. **Goal alignment.** A todo that advances or unblocks an **open** (non-retired)
   `week_goal` outranks one that doesn't.
3. **Closeness-to-done / unblocks-others**, then **staleness** (the existing
   tie-breakers).

Show the **why** on each priority line ("advances week goal: <goal>"; "unblocks
<goal>") so a wrong call is obvious at a glance and the user can correct it in one
line. If the in-progress load clearly exceeds a week, add the one-line over-commit
heads-up (a nudge, not estimation math). **Weigh that against the week's real
capacity:** count the working days left this week (remaining weekdays minus any in
`context.ooo.dates` that fall in this ISO week), and when days off have shrunk the
week — e.g. *"3 working days this week (off [days]) against [N] open goals"* —
flag it so the user can defer or descope rather than silently carrying a full
week's goals into a short one.

**Make corrections stick.** When the user corrects the order ("B should wait for
task A to ship"; "X is this week's focus, not Y"), append it to the `standing_rules`
key so the next briefing honors it automatically — they shouldn't re-correct the
same thing weekly. Re-emit the existing rules from `context.standing_rules` plus the
new one (`state-set` replaces the whole list — never drop an existing rule):
```bash
python3 ~/.valor/evidence_cli.py state-set standing_rules \
  '[<existing rules from context.standing_rules>, "Task B waits until task A ships"]'
```
Keep rules short and stable; if a correction contradicts an existing rule, replace
that rule rather than stacking a conflicting one. `standing_rules` and `week_goals`
are user-visible state — the user can ask to see or prune them anytime.

**Spare capacity → backlog pickups.** *Only* when the day plan is genuinely light
(open windows, or ≤2 real priorities), surface 1–2 *backlog* pickups so the user can
proactively grab high-impact work — never pad a full day with them. Pull from the
backlog, gated on the integration:
- **Jira** (`integrations.jira`): unassigned, stale (>2w), or High/Highest-priority
  tickets in `context.jira_projects`.
- **GitHub** (`integrations.github`): open PRs in your domain worth picking up —
  **skip any PR already shown in Priorities or On your radar** so a review-requested PR
  appears once, not twice (say "review PR repo#N" to start a coached review).

Rank them by the **same lens** as priorities: advances an **open** `week_goal`, fills a
competency **gap** (from §5's stats — e.g. a low `industry_knowledge` or `leadership`
count), or is a cross-team / design task (stronger career signal), plus Jira
urgency/staleness. Surface under "Spare capacity" with a one-line *why*. If the user
picks one up, record it so the proactivity counts as evidence:
```bash
python3 ~/.valor/evidence_cli.py add --activity task_identified --competency <gap> \
  --statement "Proactively picked up <KEY>: <title>" --agent valor-morning-briefing
```

## Briefing Format

The briefing is read in a minute, not studied. All the gathering, gating,
focus filtering, ranking and day-fitting above still runs in full — this section
governs only what gets **rendered**.

**Rendering rules:**

- **Lead with what needs action.** Priorities and the schedule come first;
  status and news come after. Within any list, show what *changed* or *needs a
  decision* — not a re-statement of steady state.
- **Each item appears once.** A ticket, PR, meeting or claim is rendered in
  exactly one place. If it is a priority, it lives in Priorities (fold its useful
  status — draft, CI red, N comments, blocks X — into that line) and the Schedule
  refers to it by number (`#1`, `#2`), never by repeating the description.
  "On your radar" lists only items that are **not** already a priority.
- **One line per item.** No second "cross-reference" line unless it carries a
  fact the reader needs to act today (e.g. "reply already in the thread").
- **Omit empty or low-signal parts entirely** — no headings with nothing under
  them, no "none today" placeholders, no restating the integration list.
- **Soft budget:** the non-news part (heading through On your radar, plus the
  footer) aims for **~30–40 lines**. If it runs long, trim radar items and
  annotations first — never drop a priority, a held/needs-confirmation note, or
  a schedule entry.

```
## Valor Morning Briefing -- [Day], [Date]
[*Focus: [current_project] ([sync time if today]) — off-focus hidden.* — one line, only when focus filtering is active]

[📌 **Heads up:** rare, high-signal one-time alerts — e.g. a possible new/dropped
project from §5.5's drift check. Omit entirely when there's nothing.]

### Priorities
[Ranked by the §6.5 pass — week goals + dependencies first. One line each:
action, the artifact it touches, its status if useful, and *why*.]
1. [action] ([KEY] / #[PR] [draft · CI red · N comments]) -- [why, e.g. "week goal: <goal>" or "unblocks <goal>"]
2. [action] -- [why]
3. ...
[**Held (blocked):** [item] — behind [unfinished upstream]. Only if something is held.]
[**Needs confirmation:** [claim] — unverified, confirm or drop? Only gate-demoted claims (§6).]
[**Goals done:** ✓ [goal] — retired. Only if a goal was retired this run.]
[**Heads-up:** looks like more than a week's work — consider deferring [item]. Only when clearly over-committed.]
[**Spare capacity:** 1–2 backlog pickups — [KEY/PR] [why]. Only if the day is light.]

### Schedule
[Today's calendar and the §7 Day Plan as ONE timeline, in time order. If the
calendar integration is off, omit this section.]
- [HH:MM] [meeting] [· [HH:MM] [meeting] — consecutive routine meetings may share a line]
- [HH:MM]–[HH:MM] #1 [short label] *(deep)*   [or "start #1 (Nm now, ~Mm next deep block)" for a partial block]
- [HH:MM] prep → [HH:MM]–[HH:MM] [prep-worthy meeting] [— one agenda hint if mined]
- [HH:MM] [meeting] — *[needsAction / tentative]* [RSVP shown ONLY when not accepted; ~~declined~~ only if worth noting; "Alice declined" only if it changes the meeting]
- [HH:MM]–[HH:MM] #2, #3 *(fragmented)*
[**Open windows:** [HH:MM]–[HH:MM][, …] — one line, if any]
[**Push to next deep block:** [unassigned deep_only items], if any]
[**No prep time before** [meeting] — make room, or prep the day before. If any.]

### On your radar
[Only items NOT already a priority, and only if worth knowing today: a review
request you're not taking today, a blocked teammate waiting on you, a ticket
whose status changed. One line each, ≤5 lines. Omit the section if empty.]
- #[num] [title] ([author], [age], [CI]) -- [why it's not today / what would change that]
- [KEY] [title] -- *[status change]*

### News
[See §4. 1–2 headlines per category (AI/ML, Tech, World); Markets is 3 lines.]

**AI/ML**
- headline [-- relevance note, only if a genuine work-area match]
  url

**Tech Industry** / **World** — same shape.

**Markets** *[state — e.g. pre-open]*
- US: S&P [±x%], Nasdaq [±x%], Dow [±x%] -- [leadership / divergence]
- Canada & macro: TSX [±x%]; 10-yr [y%], WTI [$], USD/CAD [r], gold [$] -- [the why]
- Trend & watch: [week/month direction or streak]; next: [catalyst + date]
[- driver story headline, optional
  url]

[🦅 [Competency]: [one specific action today that builds it]. — ONE line, only
when tied to a today action and grounded per §5; otherwise omit.]
*[Gate K: R resolved · U unresolved · V unverified] · [Catch-up: N merged, M new tickets] · [Calendar: N blocks written | plan only]*
[Footer: a single italic line. Include each part only when it applies — the
gate part is mandatory whenever any artifact claim was processed; drop the line
entirely if no part applies.]
```

## Day Plan & Calendar (§7 — after priorities)

Turn the ranked priorities into a time-blocked plan fit to today's calendar,
and (optionally) write the blocks back as events so the user sees their to-dos
without re-asking. Skip this whole section if `context.integrations.calendar`
is `false`.

Follow the full protocol in `~/.valor/utilities.md` ("Day Planning & Calendar
Write"). In short:

1. Reuse the calendar you already fetched (§3); **drop declined — plus anything
   you marked *tentative/maybe* or are only an *optional* attendee on; those are
   free to schedule over, not busy.** **Always fit against the real calendar —
   never pass an empty event list.** Accepted meetings *and* personal holds (lunch,
   OOO, "busy" blocks) stay busy; a task placed over one is always a bug. If the
   user says the day is "open" or there's "nothing on the calendar," read that as
   **no hard syncs to plan around — not as an empty day**: still pass the accepted
   events + holds and fill only the genuine gaps. Build events with each event's
   **`type`**
   (`default`/`focusTime`/`outOfOffice`/`workingLocation`)
   so plan.py leaves focus-time free for deep work and blocks only real meetings
   + OOO. Mark **real meetings** so plan.py adds a breather after them: set
   **`is_meeting: true`** for collaborative meetings (or pass **`attendees`** and
   plan.py treats > 1 as a meeting). Lunch / personal holds / OOO are not meetings
   and get no break. **Flag prep-worthy meetings** — those categorized
   `project_sync`, `discussion`, or `external` in the catalog, **plus ad-hoc
   ones**: a one-off meeting isn't in the catalog, so type it on the spot with
   the same rules (2-person non-manager → project discussion → `discussion` →
   prep-worthy) — with **`prep: true`** plus their **`summary`**; plan.py reserves a prep block (default 30
   min) immediately before each. You only *attend* standups / demos / planning,
   so those get no prep. Two rules learned from a real miss:
   - **Mine conversations for the agenda, not just calendar fields.** An ad-hoc
     meeting often has an empty description; its agenda lives in recent Slack
     DMs with the attendee (e.g. "here's the design doc … can we go over it
     tomorrow?") and the evidence store. One Slack search on the attendee's
     name beats guessing from the title — and a doc handed over with a
     read-ahead ask makes the prep block non-optional.
   - **Parked ≠ unprepped.** A parked project hides its *work items* from
     priorities, but a meeting the user accepted still gets prep — parking
     never suppresses the prep block or its agenda mining.
   If the calendar tool exposes the user's working hours, pass
   `--workday-start/--workday-end`; otherwise plan.py uses `state.planning`.
2. Build the **post-gate** priorities as `{"text", "est_minutes"}` objects. A
   task built on an artifact claim enters this list **only if the §6 gate gave
   that claim a fresh `unresolved` verdict this run** — never one demoted to
   "unverified", never one whose claim went unchecked (that's how a calendar
   block got planned around an already-sent message). **Estimate each task's
   duration from its nature** — a publish/post is ~15 min, a PR review ~30–45, a
   pipeline/implementation change is a multi-hour deep block, not 45 min. Lean
   **generous** (better to finish early than overflow). Then fit to the day's gaps:
   ```bash
   python3 ~/.valor/plan.py fit --events "$EVENTS" --priorities "$PRIORITIES"
   ```
   Render `blocks` **exactly as plan.py returns them** — its times, in order;
   don't re-time, merge, or improvise the schedule — and never invent a block for
   a task plan.py left `unassigned`. A block with **`partial: true`** is a
   deliberate *start* on a deep task too big for any single window — render it
   as "start: [task] (Nm now, ~Mm remains for the next deep block)"; the
   remainder is what carries, not the whole task. plan.py won't start tasks before
   `workday_start + morning_buffer_minutes` (your AM ritual) and **prefers
   focus-time blocks for deep work** (that's what they're for); a short task that
   only fits a small window now lands there instead of being pushed. Surface
   `unassigned` `deep_only` items as "push to your next deep block". plan.py also
   returns **`open_windows`** (free slots ≥15 min left after assignment, including
   the leftover of a partly-used gap — render them as **"Open windows: …"** quick-
   win / overflow slots so short free gaps aren't invisible), **`prep_blocks`** (a
   prep slot before each prep-worthy meeting — render them in the plan alongside
   task blocks) and **`prep_unassigned`** (a prep-worthy meeting with no free slot
   before it — surface as *"no prep time before X today — make room, or prep the
   day before"*).
3. **Calendar write** — only if `context.planning.calendar_auto_write` is `true`
   AND a writer is available. These are personal to-dos, so write them
   **private**: prefer a **Google Task** per block (private by nature) if a
   task-create tool exists; otherwise a **private** calendar event
   (`visibility: private` + `transparency: transparent`/free) so the title is
   hidden from others and you're not shown busy. **Reminders are a known
   limitation:** the calendar MCP writer can't suppress them — passing
   `overrideReminders: []` is a no-op (the event keeps `useDefault: true` and
   inherits the calendar's default popup), so expect Valor blocks to ping you at
   the calendar's default. Only a direct Google Calendar API call
   (`reminders: {useDefault: false, overrides: []}`) can zero it, where that path
   is available. **Write the task onto the
   block** — a short actionable description (next action + the artifact's
   **clickable URL**, resolved so it doesn't 404) so it's readable at do-time,
   with a single `valor:task:<slug>` idempotency token appended (labeled "leave
   it"; no shape tag). **Prep blocks** (from `prep_blocks`) get written the same way
   — title `Prep: <for_meeting>`, a "gather docs + frame 2–3 talking points"
   description, and a `valor:prep:<slug>` token (idempotent like the task token).
   Idempotent via the `valor:task:` token (never duplicate), **skip
   unverified claims**, delete/complete items whose claim has since verified
   **resolved** or been **dropped**, and never touch items Valor didn't create. No writer → present
   the plan only, note once.
4. **Sync prep** — skip if `planning.pre_meeting_prep_minutes` is 0 (prep is
   disabled). For each **`project_sync` occurring today**, the day plan's prep
   block before it (from `prep_blocks`) carries "run `/valor-sync-prep`" as its
   next action. That prep block is the default, and the only output in a
   scheduled run.
   - **Scheduled or unattended run** (e.g. the `valor-morning-briefing`
     routine, or any run with no one there to answer): **never call
     `create_scheduled_task`** or any other scheduled-tasks tool, whatever
     `auto_sync_prep` says. Put the prep block in the day plan and move on.
   - **Interactive run, and `context.project_focus.auto_sync_prep` is `true`**
     (opt-in; off by default): also schedule a one-off run of `/valor-sync-prep`
     at **(sync start − `planning.pre_meeting_prep_minutes`, default 30 min)**
     with taskId `valor-sync-prep-YYYY-MM-DD-<project-slug>`, so your talk
     points are generated right as the prep block opens. Rules: **idempotent** —
     first list existing scheduled tasks and skip any sync already scheduled for
     today; **multiple syncs** → one scheduled run each; **past lead time** — if
     (sync − prep minutes) is already past, run `/valor-sync-prep` now when the
     sync is still upcoming (within ~the hour), else skip. If scheduling fails,
     keep the prep block and don't retry. The run keeps its own no-op safeguard
     (does nothing if no `project_sync` is imminent), so a stale trigger is
     harmless.
   - **Cleanup:** one-off tasks do **not** delete themselves after they fire;
     their dated task folders pile up. While you have the task list open in an
     interactive run, delete (if a delete tool exists) only tasks whose taskId
     starts with `valor-sync-prep-` and whose date is before today. Never
     delete any other task.

## Monday / Return-from-Absence Mode

If `context.briefing_meta.is_monday_or_catchup` is `true`, gather what changed
while the user was away:

- PRs merged while you were away
- New tickets assigned since [last_briefing_date]
- Status changes on your tickets

Render it **without a separate section**: anything that changes today's work
(a new assignment, a PR that now needs you) becomes a priority or a radar line;
everything else is a count in the footer (`Catch-up: N merged, M new tickets`).
Never re-list an item already shown elsewhere in the briefing.

Run additional queries:
```bash
# PRs you merged, and PRs you reviewed that merged, since the last briefing
gh search prs --author=@me --merged --merged-at=">LAST_DATE" --json number,title,closedAt,repository,url --limit 10
gh search prs --reviewed-by=@me --merged --merged-at=">LAST_DATE" --json number,title,author,closedAt,repository,url --limit 10
```

## Evidence Recording

Do NOT record a generic "morning briefing completed" entry. Instead, record
what was actually prioritized and surfaced. Build the `--statement` dynamically
from the briefing content.

**Template:**
```bash
python3 ~/.valor/evidence_cli.py routine-done --slot briefing \
    --competency autonomy_scope \
    --statement "Prioritized: [top 2-3 items from Priorities]. Key items: [N] tickets, [M] PRs, [P] meetings." \
    --agent valor-morning-briefing
```

**Examples of GOOD statements:**
- "Prioritized: PROJ-123 data pipeline fix (blocked on data), PR #245 review. Key items: 3 tickets, 1 PR, 2 meetings."
- "Prioritized: unblock PROJ-200 cache migration, prep for 1:1. Key items: 2 tickets, 0 PRs, 1 meeting. Gap flagged: no cross-team reviews this week."

**Examples of BAD statements (never use these):**
- "Completed daily planning and prioritization via Valor briefing"
- "Morning briefing completed"

If the user acts on a coaching suggestion during the conversation (e.g.,
reviews a cross-team PR, starts a design doc), record additional evidence
with a specific statement describing what they did:

```bash
python3 ~/.valor/evidence_cli.py add \
    --activity pr_review_cross_team \
    --competency collaboration \
    --statement "Reviewed cross-team PR #123 from Sarah -- flagged missing error handling in retry logic" \
    --agent valor-morning-briefing
```

Available activities and competencies are defined in `valor/src/evidence_cli.py`.
Competencies: subject_matter, industry_knowledge, collaboration, autonomy_scope, leadership.

## State Update

After the briefing, update state:

```bash
python3 ~/.valor/evidence_cli.py state-set \
  last_briefing_date "$(date +%Y-%m-%d)" \
  last_briefing_timestamp "$(date -Iseconds)" \
  briefing_count +1 \
  today_priorities '["Review PR #412","Finish PROJ-1234 design doc"]'
```

Replace the `today_priorities` value with the actual suggested priorities
as a JSON array (single-quoted to prevent shell expansion).

### Work Area Auto-Detection

Refresh `user_work_areas` in state.json when `context.briefing_meta.work_area_refresh_due`
is `true` (already computed by the context command based on briefing count and interval).

#### Step 1: Gather project signals

Use data already collected for the briefing plus lightweight exploration:

1. **Jira tickets** (already fetched): collect summaries and descriptions of
   all active tickets.
2. **Recent PRs** (already fetched): collect titles and repo names.
3. **Repo READMEs**: inspect the current workspace first, then nearby project
   directories the assistant can already access. Look for repos or project
   roots that contain a `.git/` directory or project files (`README.md`,
   `PROJECT.md`, `pyproject.toml`). Read the README/PROJECT.md of each
   (first 80 lines is enough). Skip repos that look like forks, personal
   config, or one-off experiments.

#### Step 2: Extract research-relevant keywords

From the gathered signals, derive **technical keywords that would surface
relevant AI/ML and industry news**. Apply these rules:

- **NO internal project names** (e.g., "Project Atlas", "System Phoenix"). These
  won't match any external news articles.
- **YES to the underlying technical concepts** (e.g., "automated data
  cataloging", "LLM metadata generation", "text-to-SQL").
- Group keywords by project/domain for organizational clarity.
- Keywords are used for **relevance annotations** on general news
  headlines, not for narrowing search queries.
- Include both specific terms ("content moderation ML") and broader terms
  ("RAG retrieval augmented generation") so annotations can match a wider
  range of general headlines.

#### Step 3: Staleness check on pinned keywords

Before merging, check whether pinned keywords are still relevant:

1. Read `user_work_areas_pinned` from state.
2. For each **group** of pinned keywords (they cluster by project -- e.g.,
   keywords related to the same project area all cluster together as a
   group), check if the project still has active work:
   - Any assigned Jira tickets in non-Done status that relate to this area?
   - Any open PRs or recent commits in related repos?
   - Any currently active repo in the user's accessible workspaces still tied
     to this domain?
3. If a keyword group has **no active signals** (all tickets Done/Closed,
   no recent PRs, no active repo), flag it for removal. Present the user
   with a brief prompt:
   > "These pinned work areas appear inactive -- remove from news tracking?
   > [list of stale keywords]. Say 'keep' to retain them."
4. If the user confirms removal, move the keywords from
   `user_work_areas_pinned` to `user_work_areas_retired` (a new list in
   state.json for historical reference).
5. If the user says "keep", leave them pinned. Do not ask again for
   `staleness_suppress_interval` briefings (default: 10 if not set in
   state). Track via `staleness_check_suppressed_until` count in state.

**Manual removal:** If the user says "remove X from my work areas" or
"I'm done with project Y", immediately remove related keywords from both
`user_work_areas` and `user_work_areas_pinned`, and add them to
`user_work_areas_retired`.

#### Step 4: Merge and write to state

Merge intelligently:

1. Surviving pinned keywords (after staleness removal) stay.
2. Auto-detected keywords replace the non-pinned portion.
3. Final list = surviving pinned + auto-detected, deduplicated.

When the user **manually requests** a keyword addition (like "add Project Atlas
keywords"), add those keywords to `user_work_areas_pinned` so they survive
future auto-detection runs.

```bash
python3 ~/.valor/evidence_cli.py state-set \
  user_work_areas '["keyword1","keyword2"]' \
  user_work_areas_last_refreshed "$(date +%Y-%m-%d)"
```

Replace the `user_work_areas` value with the actual combined (pinned + auto-detected,
deduplicated) keyword list.

## Follow-Up Interaction

After the briefing, the user may ask follow-up questions. Handle them naturally:

- **"Tell me more about [ticket/PR]"** -- Fetch details using the appropriate
  tool (Atlassian MCP for tickets, `gh pr view` for PRs)
- **"Draft a design doc for [ticket]"** -- Use the
  `/valor-design-doc` command for structured options and trade-offs
- **"What should I say in standup?"** -- Synthesize a concise standup update
  from the briefing data (yesterday, today, blockers)
- **"Help me review [PR]"** -- Use the
  `/valor-pr-review` command for coached review with career-level annotations
- **"Prioritize differently"** -- Re-order based on user's input, then re-plan
  (below)
- **"X is done" / "not mine" / "not needed" / "stop mentioning X"** -- a
  correction, not just a re-order. Resolve X to the stable id the briefing
  showed (`owner/repo#N`, issue key, doc title), then make it stick:
  1. **Claim-backed** (it came through the §6 gate): "done" →
     `verify.py record --type <T> --id "<ID>" --result resolved`; anything else
     → `verify.py record --type <T> --id "<ID>" --result dropped --reason "<their words>"`.
     A dropped item never gets a completion evidence row.
  2. **Live source** (a review request, a watched or assigned ticket — re-fetched
     every morning, so a claim drop can't hold it): for "not mine" / "stop
     mentioning", append the id to `muted_ids`. Re-emit the existing list —
     `state-set` replaces it:
     ```bash
     python3 ~/.valor/evidence_cli.py state-set muted_ids \
       '[<existing ids from context.muted_ids>, "owner/repo#123"]'
     ```
     "Unmute X" / "X is mine again" removes it the same way.
  3. **Week goal**: if X is one of `context.prioritization.week_goals` and it's
     done, append it to `completed_goals` (same read-modify-write as the
     wrap-up; carry `week_goals` / `week_start` / `goals_source` verbatim). If
     it's not the user's or no longer needed, remove it from `week_goals`
     instead — it must not read "✓ done".
  4. **Calendar**: delete today's `valor:task:<slug>` block for X if Valor
     wrote one (never touch blocks Valor didn't create), then re-plan.
- **Re-plan mid-session** (after a correction or a re-order) -- the morning
  calendar snapshot is stale by now (meetings move, blocks were written).
  **Re-fetch today's calendar first**, then re-run
  `python3 ~/.valor/plan.py fit` (§7) with the updated priorities and render
  its blocks — never patch the old plan by hand.

These follow-ups are part of the natural conversation -- no special trigger needed.
