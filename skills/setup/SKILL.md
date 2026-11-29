---
name: setup
description: "Initialize Valor local state (~/.valor/) for first-time users. Run this after installing the plugin."
---

# Valor Setup

Initialize the local Valor directory at `~/.valor/` for first-time use.

> **Plugin-only path — limited by design.** This skill seeds local state and
> copies a *limited* helper set so the core commands can run. It does **not**
> install every shared helper, and it cannot enable ambient coaching. For the
> full experience, run `install.sh` from the Valor repo (see step 7).

## Steps

### 1. Check if already initialized

```bash
ls -la ~/.valor/state.json 2>/dev/null
```

If `state.json` exists, tell the user: "Valor is already set up. Your state
and evidence are at `~/.valor/`. Run `valor-evidence stats` to see your
evidence summary."

### 2. Create the directory

```bash
mkdir -p ~/.valor/carry-forward
```

### 3. Install the evidence CLI

The evidence CLI is bundled with the plugin at `bin/valor-evidence`, but it
needs the Python script at `~/.valor/evidence_cli.py`. Find the plugin
directory and copy it:

```bash
# The plugin's bin/ directory is on PATH when the plugin is enabled.
# The evidence_cli.py source is next to the bin/ directory in the plugin.
PLUGIN_DIR="$(dirname "$(dirname "$(which valor-evidence)")")"
cp "$PLUGIN_DIR/src/evidence_cli.py" ~/.valor/evidence_cli.py
```

If that fails, tell the user to run `install.sh` from the Valor repo
instead. Run this copy again after every plugin update: the commands and the
CLI ship together, and a command that calls a newer CLI subcommand (for example
`routine-done`) fails against an older `~/.valor/evidence_cli.py`.

### 4. Seed `state.json`

The CLI owns every default (`DEFAULT_STATE` in `evidence_cli.py`), so there is
nothing to write by hand. One command creates the file, stamps the schema
version and fills every key — including `integrations`, which starts with
nothing connected (`github`, `jira` and `calendar` are `false`; step 6 and the
setup questions turn them on):

```bash
python3 ~/.valor/evidence_cli.py state-migrate
```

Do **not** write a `state.json` or a `state_schema_version` number yourself:
the CLI (`STATE_SCHEMA_VERSION` in `evidence_cli.py`) is the single source of
truth, and a second copy of the defaults is exactly how they drifted apart.

### 5. Install the career framework template

```bash
cp "$PLUGIN_DIR/src/career_framework.md" ~/.valor/career_framework.md
cp "$PLUGIN_DIR/src/utilities.md" ~/.valor/utilities.md
```

### 6. Detect GitHub CLI

```bash
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    python3 ~/.valor/evidence_cli.py state-set integrations.github true
    echo "GitHub CLI detected and authenticated."
fi
```

### 7. Configure your framework and levels via `/valor-setup`

Do **not** walk the user through editing `career_framework.md` or setting
levels here — that logic lives in one place, the `/valor-setup` command.
Hand off to it:

> Run `/valor-setup` (or say "set up valor") to fill in your career framework
> (levels, competencies, values), set your current / target / ceiling levels,
> and configure integrations and routines. It is re-runnable and only walks
> through what is still missing.

### 8. Full experience: run `install.sh`

The plugin-only path above installs a **limited** helper set —
`evidence_cli.py`, `career_framework.md`, and `utilities.md`. It does not copy
the other shared helpers, so features that depend on them are unavailable
until you run `install.sh`:

- **`verify.py`** — the verification gate used by `/valor-briefing` and
  `/valor-wrapup`.
- **`plan.py`** — day-planning / calendar fit used by `/valor-briefing`.
- **`focus.py`** — project-focus planning.
- **`collect_transcripts.py`** — the local coverage check in
  `/valor-reflection`.

Ambient coaching (always-on career coaching after tasks) also requires adding
Valor's rule to your `~/.claude/CLAUDE.md`, which the plugin cannot do. Run
`install.sh` from the Valor repo to copy the full helper set and enable
ambient coaching:

```bash
cd ~/.valor/repo && bash install.sh
```

Without `install.sh`, the command set still loads, but the features listed
above and automatic coaching annotations after tasks are not available.
