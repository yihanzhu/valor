#!/bin/bash
# Valor installer -- deploys agent rule + commands to Claude Code, Codex, and Cursor.
#
# Source of truth: rules/valor-agent.md + commands/*.md (Claude Code format)
# For Cursor/Codex: install.sh generates SKILL.md wrappers with frontmatter.
#
# Usage:
#   ./install.sh                              Install for all targets (default)
#   ./install.sh --target all                 Same as above
#   ./install.sh --target claude-code         Install for Claude Code only
#   ./install.sh --target codex               Install for Codex CLI only
#   ./install.sh --target cursor              Install for Cursor only
#   ./install.sh --check                      Check for drift (uses current target)
#   ./install.sh --target codex --check       Check drift for Codex
#   ./install.sh --version                    Print version and exit
#   ./install.sh --upgrade                    Check for a newer release + show how to update (notify-only)
#   ./install.sh --auto-update                Notify if a newer release exists (agent-triggered; notify-only)
#
# Updates are NOTIFY-ONLY. Valor never silently tracks `main` HEAD or checks out
# a tag for you -- it tells you when a newer RELEASE (tagged vX.Y.Z) is available,
# and you update manually. With no release tagged yet (or offline) the check is a
# clean no-op.
#
# Update to the latest release manually:
#   git -C ~/.valor/repo fetch --tags && git -C ~/.valor/repo checkout vX.Y.Z && bash ~/.valor/repo/install.sh
# Pin a version (stop the daily check from nudging you off it):
#   set "update_check_interval_hours": 0 in ~/.valor/state.json
#
# Quick install (clones when absent; otherwise reinstalls the existing checkout
# without pulling or checking out anything):
#   curl -fsSL https://raw.githubusercontent.com/yihanzhu/valor/main/install.sh | bash -s -- --clone
# It's a short shell script -- read it before piping to bash:
#   curl -fsSL .../main/install.sh | less

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VALOR_HOME="$HOME/.valor"
VALOR_REPO="https://github.com/yihanzhu/valor.git"
VALOR_CLONE_DIR="$VALOR_HOME/repo"

# --- Release-update notification (notify-only; never self-mutates) ----------
# Valor never silently pulls `main` or checks out a tag. These helpers only
# *look*: they resolve origin's latest RELEASE tag (vX.Y.Z) and, when it is newer
# than the installed VERSION, tell the user how to update and pin -- manually.
# The semver-aware "which tag is latest / is it newer" logic lives in the pure,
# tested scripts/latest_release_tag.py; here we just query origin and format the
# message. Offline, no release tagged yet, and already-current all degrade to a
# clean no-op -- nothing is ever checked out or re-installed. Only a tag whose
# commit is on origin/main is offered: main is the branch that PRs and checks
# gate, so a tag pushed on any other commit never reaches users.

# Print origin's newest release tag that is strictly newer than the version
# installed in repo $1 AND whose commit is an ancestor of origin/main; otherwise
# print nothing. A tag that fails the ancestry test is named on stderr and the
# next newest is tried. It fetches refs and objects into the repo's .git (origin's
# main, and the tag into FETCH_HEAD) but never touches the checkout, local tags
# or branches. A missing resolver, an unreachable origin, a failed fetch (the
# ancestry cannot be proven) or no-newer-release all yield empty output (return
# 0), so callers cleanly no-op.
resolve_newer_release() {
    local repo_dir="$1" quiet="${2:-}"   # quiet=quiet: no stderr notes, for the silent auto-update check
    local resolver="$SCRIPT_DIR/scripts/latest_release_tag.py"
    [ -f "$resolver" ] || return 0
    local installed tags tag
    installed="$(cat "$repo_dir/VERSION" 2>/dev/null || echo "unknown")"
    # ls-remote reads origin's CURRENT tags; on failure (offline) the pipe is
    # empty and the resolver prints nothing. `--candidates` lists every release
    # tag strictly newer than $installed, newest first.
    local remote_tags main_sha tag_sha fetched rc
    local net=(-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=20)
    remote_tags="$(git -C "$repo_dir" "${net[@]}" ls-remote --tags origin 2>/dev/null)" || return 0
    tags="$(printf '%s\n' "$remote_tags" \
        | python3 "$resolver" --installed "$installed" --candidates 2>/dev/null)" || return 0
    [ -n "$tags" ] || return 0
    # Transfers get a deadline (a stalled remote must not hang an agent-triggered
    # check); --refmap= ignores any remote.origin.fetch mapping, so nothing is
    # written outside the one ref (or FETCH_HEAD) named here.
    git -C "$repo_dir" "${net[@]}" fetch --quiet --no-tags --refmap= origin \
        "+refs/heads/main:refs/remotes/origin/main" 2>/dev/null || return 0
    main_sha="$(git -C "$repo_dir" rev-parse --verify --quiet refs/remotes/origin/main^{commit})" || return 0
    for tag in $tags; do
        # The commit the tag points to, from ls-remote itself (an annotated tag lists
        # its peeled commit on a ^{} line): an immutable id, not the shared FETCH_HEAD.
        tag_sha="$(printf '%s\n' "$remote_tags" | awk -v t="refs/tags/$tag^{}" '$2 == t {print $1}')"
        [ -n "$tag_sha" ] || tag_sha="$(printf '%s\n' "$remote_tags" | awk -v t="refs/tags/$tag" '$2 == t {print $1}')"
        [ -n "$tag_sha" ] || continue
        # A failed fetch means the ancestry cannot be proven: offer nothing at all.
        git -C "$repo_dir" "${net[@]}" fetch --quiet --no-tags --refmap= origin "refs/tags/$tag" 2>/dev/null \
            || return 0
        # The tag may have been moved since ls-remote: what was fetched must be the
        # commit that was advertised, or the ancestry test would judge the wrong one.
        fetched="$(git -C "$repo_dir" rev-parse --verify --quiet "FETCH_HEAD^{commit}" 2>/dev/null)" || return 0
        if [ "$fetched" != "$tag_sha" ]; then
            [ "$quiet" = quiet ] || echo "Ignoring release tag $tag: it changed while it was being checked." >&2
            continue
        fi
        rc=0
        git -C "$repo_dir" merge-base --is-ancestor "$tag_sha" "$main_sha" 2>/dev/null || rc=$?
        if [ "$rc" -eq 0 ]; then
            echo "$tag"
            return 0
        fi
        if [ "$rc" -eq 1 ]; then
            [ "$quiet" = quiet ] || echo "Ignoring release tag $tag: its commit is not on origin/main." >&2
        else
            return 0   # git could not decide (e.g. missing history): offer nothing
        fi
    done
    return 0
}

# Print manual update + pin instructions for a newer release $2 (installed $3, in
# repo $1). Notify-only: it prints commands for the user to run, never runs them.
# The printed install command keeps the hosts the user chose: an explicit
# --target, else the targets recorded in ~/.valor/installed_targets at install
# time. A bare `bash install.sh` installs into ALL hosts, so it is printed only
# when all three were installed (or nothing is recorded, i.e. a legacy install).
update_install_command() {
    local repo_dir="$1" targets="" t cmd="" n=0
    if [ "$TARGET_SET" = true ] && [ "$TARGET" != "all" ]; then
        targets="$TARGET"
    elif [ "$TARGET_SET" != true ] && [ -f "$VALOR_HOME/installed_targets" ]; then
        targets="$(grep -E '^(claude-code|codex|cursor)$' "$VALOR_HOME/installed_targets" | sort -u | tr '\n' ' ')"
    fi
    for t in $targets; do n=$((n + 1)); done
    if [ "$n" -eq 0 ] || [ "$n" -ge 3 ]; then
        printf 'bash %q\n' "$repo_dir/install.sh"
        return 0
    fi
    for t in $targets; do
        [ -n "$cmd" ] && cmd+=" && "
        cmd+="bash $(printf '%q' "$repo_dir/install.sh") --target $t"
    done
    echo "$cmd"
}

print_update_instructions() {
    local repo_dir="$1" tag="$2" installed="$3"
    echo "A new Valor release is available: $tag (installed: $installed)."
    echo "  Update:  git -C $(printf '%q' "$repo_dir") fetch --tags && git -C $(printf '%q' "$repo_dir") checkout $tag && $(update_install_command "$repo_dir")"
    echo "  Pin:     after checkout, set \"update_check_interval_hours\": 0 in ~/.valor/state.json"
}

# --- Handle --clone early (bootstrap only; existing checkouts never mutate) ---
for arg in "$@"; do
    if [ "$arg" = "--clone" ]; then
        mkdir -p "$VALOR_HOME"
        # Migrate from legacy ~/valor to ~/.valor/repo/ if needed
        if [ -d "$HOME/valor/.git" ] && [ ! -d "$VALOR_CLONE_DIR/.git" ]; then
            echo "Migrating Valor repo from ~/valor to $VALOR_CLONE_DIR..."
            mv "$HOME/valor" "$VALOR_CLONE_DIR"
        fi
        if [ -d "$VALOR_CLONE_DIR/.git" ]; then
            echo "Valor repo already exists at $VALOR_CLONE_DIR -- leaving checkout unchanged."
            echo "Reinstalling that checkout. Run its install.sh --upgrade to check for a newer release."
        else
            echo "Cloning Valor to $VALOR_CLONE_DIR..."
            git clone "$VALOR_REPO" "$VALOR_CLONE_DIR"
        fi
        remaining_args=()
        for a in "$@"; do
            [ "$a" != "--clone" ] && remaining_args+=("$a")
        done
        exec bash "$VALOR_CLONE_DIR/install.sh" "${remaining_args[@]+"${remaining_args[@]}"}"
    fi
done

# --- Command source files and their target names ---
# Format: "source-name:claude-code-name:cursor-skill-name:cursor-description"
# source-name: filename in commands/ (without .md), also the plugin command name
# claude-code-name: filename when installed standalone to ~/.claude/commands/
COMMAND_MAP=(
    "briefing:valor-briefing:valor-morning-briefing:Valor morning briefing: gathers Jira tickets, PRs, calendar, tech/world news, and career coaching into a comprehensive daily briefing"
    "pr-review:valor-pr-review:valor-pr-review-coach:Valor PR review coach: helps give senior-level code review feedback with architecture, testing, and career coaching annotations"
    "design-doc:valor-design-doc:valor-design-doc-coach:Valor design doc coach: helps write technical design documents with structured options, trade-offs, and career coaching"
    "weekly:valor-weekly:valor-weekly-reflection:Valor weekly reflection: summarizes the week's work mapped to target-level competencies, identifies gaps, generates narrative for 1:1 with manager"
    "wrapup:valor-wrapup:valor-evening-wrapup:Valor evening wrap-up: summarizes the day's work, captures carry-forward items for tomorrow, and reflects on competencies exercised"
    "prep:valor-prep:valor-prep:Valor 1:1 prep: generates a structured document for manager 1:1s grounded in evidence, weekly summaries, and career framework alignment"
    "sync-prep:valor-sync-prep:valor-sync-prep:Valor project sync prep: generates team-facing talk points for an upcoming project sync (progress since last sync, decisions to land, open questions) for the user to review and share"
    "reflection:valor-reflection:valor-performance-reflection:Valor performance reflection: turns the cycle's evidence log into a review-ready self-reflection draft (impact themes mapped to competency and company value) plus a confirm-before-submit list of status/role uncertainties"
    "upward-feedback:valor-upward-feedback:valor-upward-feedback:Valor upward feedback: assembles a draft of feedback about your manager for a review cycle, grounded in observed behaviors from meeting notes and 1:1 evidence, for you to review and paste"
    "setup:valor-setup:valor-setup:Valor setup: guided configuration of career framework, levels, and integrations"
    "pr-console:valor-pr-console:valor-pr-review-console:Valor PR review console: turns a pull request into an interactive C4 diagram (Context to Component to real code) plus a coverage-driven, answer-verified mastery quiz that gates approval on understanding"
)

# --- Version ---
VALOR_VERSION="$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null || echo "unknown")"

# --- Parse arguments ---
TARGET="all"
TARGET_SET=false   # true when --target was given on the command line
CHECK_ONLY=false

# Read --target first, so `--upgrade --target X` and `--target X --upgrade` agree.
prescan=("$@")
if [ "${#prescan[@]}" -gt 0 ] && [ "${prescan[$((${#prescan[@]} - 1))]}" = "--target" ]; then
    echo "Missing value for --target (use 'claude-code', 'codex', 'cursor', or 'all')"
    exit 1
fi
for ((i = 0; i + 1 < ${#prescan[@]}; i++)); do
    if [ "${prescan[$i]}" = "--target" ]; then
        case "${prescan[$((i + 1))]}" in
            claude-code|codex|cursor|all) TARGET="${prescan[$((i + 1))]}"; TARGET_SET=true ;;
            *)
                echo "Unknown target: ${prescan[$((i + 1))]} (use 'claude-code', 'codex', 'cursor', or 'all')"
                exit 1
                ;;
        esac
    fi
done

while [ "$#" -gt 0 ]; do
    case "$1" in
        --target)
            shift
            if [ "$#" -eq 0 ]; then
                echo "Missing value for --target (use 'claude-code', 'codex', 'cursor', or 'all')"
                exit 1
            fi
            TARGET="$1"
            TARGET_SET=true
            ;;
        --check)
            CHECK_ONLY=true
            ;;
        --version)
            echo "Valor $VALOR_VERSION"
            exit 0
            ;;
        --upgrade)
            echo "=== Valor Update Check ==="
            echo ""
            # Notify-only: report whether a newer release exists and how to apply
            # it. Never pulls `main`, checks out a tag, or re-installs.
            if [ -d "$SCRIPT_DIR/.git" ]; then
                installed="$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null || echo "unknown")"
                newer="$(resolve_newer_release "$SCRIPT_DIR")"
                if [ -n "$newer" ]; then
                    print_update_instructions "$SCRIPT_DIR" "$newer" "$installed"
                else
                    echo "Valor is up to date (installed $installed) -- no newer release tagged (or offline)."
                fi
            else
                echo "Not a git repo -- clone from $VALOR_REPO first, then update manually."
                exit 1
            fi
            exit 0
            ;;
        --auto-update)
            # Notify-only (agent-triggered). Stays silent unless a newer release
            # exists; never pulls `main`, checks out a tag, or re-installs.
            repo_dir="$VALOR_HOME/repo"
            if [ -d "$repo_dir/.git" ]; then
                installed="$(cat "$repo_dir/VERSION" 2>/dev/null || echo "unknown")"
                newer="$(resolve_newer_release "$repo_dir" quiet)"
                if [ -n "$newer" ]; then
                    print_update_instructions "$repo_dir" "$newer" "$installed"
                fi
                # No newer release / no release tagged yet / offline: clean no-op.
            else
                echo "Valor auto-update: no repo at $repo_dir (run install.sh --clone first)" >&2
                exit 1
            fi
            exit 0
            ;;
        *)
            echo "Unknown argument: $1"
            exit 1
            ;;
    esac
    shift
done

RULE_SOURCE="$SCRIPT_DIR/rules/valor-agent.md"

# --- Handle --target all --check by re-invoking per target (detailed output) ---
if [ "$TARGET" = "all" ] && [ "$CHECK_ONLY" = true ]; then
    overall_exit=0
    for t in claude-code codex cursor; do
        echo ""
        bash "$SCRIPT_DIR/install.sh" --target "$t" --check || overall_exit=$?
        echo ""
    done
    exit "$overall_exit"
fi

# --- Target-specific paths ---
if [ "$TARGET" = "cursor" ]; then
    AGENT_RULES="$HOME/.cursor/rules"
    AGENT_SKILLS="$HOME/.cursor/skills"
elif [ "$TARGET" = "codex" ]; then
    CODEX_DIR="$HOME/.codex"
    CODEX_SKILLS="$CODEX_DIR/skills"
elif [ "$TARGET" = "claude-code" ]; then
    CLAUDE_DIR="$HOME/.claude"
    CLAUDE_COMMANDS="$CLAUDE_DIR/commands"
elif [ "$TARGET" = "all" ]; then
    : # install path handled after function definitions below
else
    echo "Unknown target: $TARGET (use 'claude-code', 'codex', 'cursor', or 'all')"
    exit 1
fi

# --- Auto-detect available integrations ---
# Only GitHub can be detected (gh CLI + auth). Jira and calendar stay off until
# /valor-setup confirms them (DEFAULT_STATE in evidence_cli.py owns the rest).
detect_integrations() {
    local github="false"
    if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
        github="true"
    fi
    echo "{\"github\": $github}"
}

# --- Transforms for non-Claude-Code targets (stdin -> stdout) ---
# All are built from COMMAND_MAP, so a new command needs no edit here.
# A slash command `/valor-x` is rewritten only as a whole word: not when it is
# the tail of a longer path or name (left) and not when more name or path
# follows (right).
apply_shared_transforms() {
    local args=(-E) entry cc_name skill_name pass
    # Two passes: the first match also consumes the character after it, so two
    # references one character apart (`/valor-a /valor-a`) need a second sweep.
    for pass in 1 2; do
        for entry in "${COMMAND_MAP[@]}"; do
            IFS=':' read -r _ cc_name skill_name _ <<< "$entry"
            args+=(-e "s#(^|[^A-Za-z0-9_.~])/${cc_name}([^A-Za-z0-9_/-]|\$)#\\1${skill_name} skill\\2#g")
        done
    done
    args+=(-e 's#Bash tool#Shell tool#g')
    sed "${args[@]}"
}

# Backtick command references in the agent rule -> skill paths for a target dir.
# Stage 1 swaps each `/valor-x` command for a placeholder, stage 2 runs the shared
# transforms (the placeholder holds no slash command, so nothing is rewritten
# twice), stage 3 expands the placeholder to the real skill path.
apply_rule_transforms() {
    local target_dir="$1" args=(-E) entry cc_name skill_name
    for entry in "${COMMAND_MAP[@]}"; do
        IFS=':' read -r _ cc_name skill_name _ <<< "$entry"
        args+=(-e "s#\`/${cc_name}\` command#@@VALOR_SKILL=${skill_name}@@#g")
    done
    sed "${args[@]}" | apply_shared_transforms \
        | sed -E "s#@@VALOR_SKILL=([a-z0-9-]+)@@#\`~/${target_dir}/skills/\\1/SKILL.md\`#g"
}

# --- Generate Cursor .mdc from the universal agent rule ---
generate_cursor_rule() {
    local src="$1"
    local dst="$2"
    {
        echo '---'
        echo 'description: "Valor (Versatile Assistant for Life, Organization, and Reasoning) -- career growth assistant with contextual coaching agents"'
        echo 'alwaysApply: true'
        echo '---'
        echo ""
        apply_rule_transforms ".cursor" < "$src"
    } > "$dst"
}

# --- Generate Codex AGENTS.md content from the universal agent rule (stdout) ---
generate_codex_rule_content() {
    local src="$1"
    apply_rule_transforms ".codex" < "$src"
}

# --- Generate SKILL.md from a command file (shared by Cursor and Codex) ---
generate_skill() {
    local src="$1"
    local dst="$2"
    local skill_name="$3"
    local description="$4"
    {
        echo '---'
        echo "name: $skill_name"
        echo "description: \"$description\""
        echo '---'
        echo ""
        apply_shared_transforms < "$src"
    } > "$dst"
}

# --- Drift check ---
check_drift() {
    local drift_count=0

    # Check runtime files
    local runtime_sources=(
        "$SCRIPT_DIR/src/evidence_cli.py"
        "$SCRIPT_DIR/src/verify.py"
        "$SCRIPT_DIR/src/plan.py"
        "$SCRIPT_DIR/src/focus.py"
        "$SCRIPT_DIR/src/collect_transcripts.py"
        "$SCRIPT_DIR/src/career_framework.md"
        "$SCRIPT_DIR/src/utilities.md"
        "$SCRIPT_DIR/src/coaching-ref.md"
        "$SCRIPT_DIR/src/pr-console/template.html"
        "$SCRIPT_DIR/src/pr-console/generate.js"
        "$SCRIPT_DIR/src/pr-console/assemble.py"
    )
    local runtime_dests=(
        "$VALOR_HOME/evidence_cli.py"
        "$VALOR_HOME/verify.py"
        "$VALOR_HOME/plan.py"
        "$VALOR_HOME/focus.py"
        "$VALOR_HOME/collect_transcripts.py"
        "$VALOR_HOME/career_framework.md"
        "$VALOR_HOME/utilities.md"
        "$VALOR_HOME/coaching-ref.md"
        "$VALOR_HOME/pr-console/template.html"
        "$VALOR_HOME/pr-console/generate.js"
        "$VALOR_HOME/pr-console/assemble.py"
    )

    for i in "${!runtime_sources[@]}"; do
        local src="${runtime_sources[$i]}"
        local dst="${runtime_dests[$i]}"
        if [ ! -f "$dst" ]; then
            echo "[MISSING] $dst"
            drift_count=$((drift_count + 1))
        elif [ "$(basename "$dst")" = "career_framework.md" ]; then
            # The user's own file: install keeps it and users customise it, so
            # only its existence is checked, never its bytes.
            echo "[OK]      $dst (yours; not compared)"
        elif ! diff -q "$src" "$dst" > /dev/null 2>&1; then
            echo "[DRIFT]   $dst"
            drift_count=$((drift_count + 1))
        else
            echo "[OK]      $dst"
        fi
    done

    # Check agent rule
    if [ "$TARGET" = "claude-code" ]; then
        local marker_start="# --- BEGIN VALOR ---"
        local marker_end="# --- END VALOR ---"
        local rule_dest="$CLAUDE_DIR/CLAUDE.md"
        if [ ! -f "$rule_dest" ]; then
            echo "[MISSING] $rule_dest"
            drift_count=$((drift_count + 1))
        elif tmp_extracted=$(mktemp); valor_block extract "$rule_dest" > "$tmp_extracted" 2>/dev/null; extract_rc=$?; [ "$extract_rc" -ne 1 ]; then
            if [ "$extract_rc" -eq 3 ]; then
                echo "[DRIFT]   $rule_dest (valor section is not exactly one block)"
                drift_count=$((drift_count + 1))
            elif ! diff -q <(awk 1 "$RULE_SOURCE") "$tmp_extracted" > /dev/null 2>&1; then
                echo "[DRIFT]   $rule_dest (valor section)"
                drift_count=$((drift_count + 1))
            else
                echo "[OK]      $rule_dest (valor section)"
            fi
            rm -f "$tmp_extracted"
        else
            rm -f "${tmp_extracted:-}"
            echo "[MISSING] $rule_dest (no valor section)"
            drift_count=$((drift_count + 1))
        fi
    elif [ "$TARGET" = "codex" ]; then
        local rule_dest="$CODEX_DIR/AGENTS.md"
        local marker_start="# --- BEGIN VALOR ---"
        local marker_end="# --- END VALOR ---"
        if [ ! -f "$rule_dest" ]; then
            echo "[MISSING] $rule_dest"
            drift_count=$((drift_count + 1))
        elif tmp_extracted=$(mktemp); valor_block extract "$rule_dest" > "$tmp_extracted" 2>/dev/null; extract_rc=$?; [ "$extract_rc" -ne 1 ]; then
            local tmp_expected
            tmp_expected=$(mktemp)
            generate_codex_rule_content "$RULE_SOURCE" | awk 1 > "$tmp_expected"
            if [ "$extract_rc" -eq 3 ]; then
                echo "[DRIFT]   $rule_dest (valor section is not exactly one block)"
                drift_count=$((drift_count + 1))
            elif ! diff -q "$tmp_expected" "$tmp_extracted" > /dev/null 2>&1; then
                echo "[DRIFT]   $rule_dest (valor section)"
                drift_count=$((drift_count + 1))
            else
                echo "[OK]      $rule_dest (valor section)"
            fi
            rm -f "$tmp_extracted" "$tmp_expected"
        else
            rm -f "${tmp_extracted:-}"
            echo "[MISSING] $rule_dest (no valor section)"
            drift_count=$((drift_count + 1))
        fi
    elif [ "$TARGET" = "cursor" ]; then
        local rule_dest="$AGENT_RULES/valor-agent.mdc"
        if [ ! -f "$rule_dest" ]; then
            echo "[MISSING] $rule_dest"
            drift_count=$((drift_count + 1))
        else
            local tmp_generated
            tmp_generated=$(mktemp)
            generate_cursor_rule "$RULE_SOURCE" "$tmp_generated"
            if ! diff -q "$tmp_generated" "$rule_dest" > /dev/null 2>&1; then
                echo "[DRIFT]   $rule_dest"
                drift_count=$((drift_count + 1))
            else
                echo "[OK]      $rule_dest"
            fi
            rm -f "$tmp_generated"
        fi
    fi

    # Check commands/skills
    for entry in "${COMMAND_MAP[@]}"; do
        IFS=':' read -r src_name cc_name skill_name description <<< "$entry"
        local src="$SCRIPT_DIR/commands/$src_name.md"

        if [ ! -f "$src" ]; then
            echo "[MISSING SRC] $src"
            drift_count=$((drift_count + 1))
            continue
        fi

        if [ "$TARGET" = "claude-code" ]; then
            local dst="$CLAUDE_COMMANDS/$cc_name.md"
            if [ ! -f "$dst" ]; then
                echo "[MISSING] $dst"
                drift_count=$((drift_count + 1))
            elif ! diff -q "$src" "$dst" > /dev/null 2>&1; then
                echo "[DRIFT]   $dst"
                drift_count=$((drift_count + 1))
            else
                echo "[OK]      $dst"
            fi
        else
            # Codex and Cursor both use generated SKILL.md wrappers
            local skills_root=""
            [ "$TARGET" = "codex" ] && skills_root="$CODEX_SKILLS"
            [ "$TARGET" = "cursor" ] && skills_root="$AGENT_SKILLS"
            local dst="$skills_root/$skill_name/SKILL.md"
            if [ ! -f "$dst" ]; then
                echo "[MISSING] $dst"
                drift_count=$((drift_count + 1))
            else
                local tmp_generated
                tmp_generated=$(mktemp)
                generate_skill "$src" "$tmp_generated" "$skill_name" "$description"
                if ! diff -q "$tmp_generated" "$dst" > /dev/null 2>&1; then
                    echo "[DRIFT]   $dst"
                    drift_count=$((drift_count + 1))
                else
                    echo "[OK]      $dst"
                fi
                rm -f "$tmp_generated"
            fi
        fi
    done

    echo ""
    if [ "$drift_count" -eq 0 ]; then
        echo "All installed files match the repo source ($TARGET)."
    else
        echo "$drift_count file(s) out of sync. Run ./install.sh --target $TARGET to update."
    fi
    return "$drift_count"
}

# --- Functions for --target all (single-pass install) ---

install_shared() {
    echo "Shared:"

    mkdir -p "$VALOR_HOME"
    mkdir -p "$VALOR_HOME/carry-forward"

    local detected_intg
    detected_intg=$(detect_integrations)

    # Schema version is owned by evidence_cli.py (STATE_SCHEMA_VERSION); read it
    # instead of hardcoding a second literal that could silently drift (M24).
    # `|| true` keeps a no-match (constant renamed/file moved) from aborting the
    # whole install under `set -euo pipefail`, so the fallback below can run.
    local schema_version
    schema_version=$(grep -oE 'STATE_SCHEMA_VERSION *= *[0-9]+' "$SCRIPT_DIR/src/evidence_cli.py" | grep -oE '[0-9]+' | head -1 || true)
    if [ -z "$schema_version" ]; then schema_version=1; fi

    # state.json: every default lives in evidence_cli.DEFAULT_STATE. The installer
    # only runs the migrator (which also creates a missing file), seeding the
    # detected integrations (github only) when none are stored, and stamps the
    # installed version. The CLI is the one writer of state.json.
    local migrate_out
    if migrate_out=$(python3 "$SCRIPT_DIR/src/evidence_cli.py" state-migrate \
            --integrations "$detected_intg" --installed-version "$VALOR_VERSION" 2>&1); then
        echo "  [OK] state.json (schema v$schema_version)"
        # Surface any warning lines (e.g. a corrupt state.json quarantined to a
        # backup); the normal status line is JSON, which we don't echo.
        printf '%s\n' "$migrate_out" | grep -v '^{' | grep . | sed 's/^/      /' || true
    else
        echo "  [WARN] state.json schema migration failed; existing file left untouched:"
        printf '%s\n' "$migrate_out" | sed 's/^/        /'
        if [ ! -f "$VALOR_HOME/state.json" ]; then
            echo "  [ERROR] no state.json could be created, so the install cannot continue." >&2
            exit 1
        fi
    fi

    cp "$SCRIPT_DIR/src/evidence_cli.py" "$VALOR_HOME/evidence_cli.py"
    echo "  [OK] evidence_cli.py"

    cp "$SCRIPT_DIR/src/verify.py" "$VALOR_HOME/verify.py"
    echo "  [OK] verify.py"

    cp "$SCRIPT_DIR/src/plan.py" "$VALOR_HOME/plan.py"
    echo "  [OK] plan.py"

    cp "$SCRIPT_DIR/src/focus.py" "$VALOR_HOME/focus.py"
    echo "  [OK] focus.py"

    cp "$SCRIPT_DIR/src/collect_transcripts.py" "$VALOR_HOME/collect_transcripts.py"
    echo "  [OK] collect_transcripts.py"

    if [ ! -f "$VALOR_HOME/career_framework.md" ]; then
        cp "$SCRIPT_DIR/src/career_framework.md" "$VALOR_HOME/career_framework.md"
        echo "  [OK] career_framework.md (template installed)"
    else
        echo "  [OK] career_framework.md (exists, not overwritten)"
    fi

    cp "$SCRIPT_DIR/src/utilities.md" "$VALOR_HOME/utilities.md"
    echo "  [OK] utilities.md"

    cp "$SCRIPT_DIR/src/coaching-ref.md" "$VALOR_HOME/coaching-ref.md"
    echo "  [OK] coaching-ref.md"

    # PR review console assets (used by /valor-pr-console): renderer template,
    # generator workflow, and deterministic layout+inject script.
    mkdir -p "$VALOR_HOME/pr-console"
    cp "$SCRIPT_DIR/src/pr-console/template.html" "$VALOR_HOME/pr-console/template.html"
    cp "$SCRIPT_DIR/src/pr-console/generate.js"   "$VALOR_HOME/pr-console/generate.js"
    cp "$SCRIPT_DIR/src/pr-console/assemble.py"   "$VALOR_HOME/pr-console/assemble.py"
    echo "  [OK] pr-console/ (template + generator + assembler)"
}

# Remove orphaned Valor artifacts left behind by a RETIRED command, so retiring a
# command self-cleans instead of lingering on every host. STRICTLY scoped: only
# touches the `valor-*` names Valor generates, and only those NOT in the current
# COMMAND_MAP — a user's own (non-`valor-`) commands/skills are never removed.
prune_orphans() {
    local kind="$1" dir="$2"   # kind: command (valor-*.md files) | skill (valor-*/ dirs)
    [ -d "$dir" ] || return 0
    local expected=" " entry src cc sk desc
    for entry in "${COMMAND_MAP[@]}"; do
        IFS=':' read -r src cc sk desc <<< "$entry"
        if [ "$kind" = command ]; then expected+="$cc "; else expected+="$sk "; fi
    done
    local path name
    if [ "$kind" = command ]; then
        for path in "$dir"/valor-*.md; do
            [ -e "$path" ] || continue
            name=$(basename "$path" .md)
            case "$expected" in
                *" $name "*) : ;;
                *) rm -f "$path"; echo "  [prune] removed retired command ${path##*/}" ;;
            esac
        done
    else
        for path in "$dir"/valor-*/; do
            [ -e "$path" ] || continue
            name=$(basename "$path")
            case "$expected" in
                *" $name "*) : ;;
                # Strip the trailing slash and pass `--`: on a *symlinked* dir, `rm -rf`
                # with a trailing slash dereferences the link and deletes the TARGET's
                # contents (which may live outside this dir). `${path%/}` makes rm act on
                # the entry itself, so a retired symlink is merely unlinked.
                *) rm -rf -- "${path%/}"; echo "  [prune] removed retired skill $name" ;;
            esac
        done
    fi
}

# Remember which hosts Valor is installed in, so the printed update command can
# keep them (see update_install_command).
record_installed_target() {
    local t="$1"
    mkdir -p "$VALOR_HOME"
    python3 - "$VALOR_HOME/installed_targets" "$t" <<'PYEOF'
import os, sys, tempfile
path, new = sys.argv[1:3]
valid = {"claude-code", "codex", "cursor"}
have = set()
try:
    have = {l.strip() for l in open(path, encoding="utf-8", errors="replace")} & valid
except FileNotFoundError:
    pass
except OSError as exc:  # unreadable: do not overwrite what we cannot read
    sys.stderr.write("  [WARN] cannot read %s (%s); installed-target record not updated\n" % (path, exc))
    sys.exit(0)
have.add(new)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
with os.fdopen(fd, "w") as f:
    f.write("".join(x + "\n" for x in sorted(have)))
os.replace(tmp, path)
PYEOF
}

# Remove the Valor block(s) from $1 before it is rewritten. Markers must be whole
# lines. Every BEGIN must be followed by an END before the next BEGIN. If any is
# not, nothing is touched, the file stays exactly as it was and this fails:
# deleting from BEGIN to the end of the file would destroy the user's own lines.
VALOR_MARK_S="# --- BEGIN VALOR ---"
VALOR_MARK_E="# --- END VALOR ---"
# Modes:
#   check    validate the markers and that the file can be rewritten
#   extract  print the body of the Valor block; exit 1 if none or malformed,
#            exit 3 if there is not exactly ONE block
#   install  validate, then write (rest of the file with every Valor block
#            removed) + (new block from the content file) in ONE temp file and
#            replace the real file. A symlink is followed and stays a link; the
#            mode is kept. Nothing is written if validation or writability fails.
valor_block() {
    local mode="$1" file="$2" content="${3:-}"
    [ -f "$file" ] || [ "$mode" = install ] || [ "$mode" = check ] || return 0
    python3 - "$mode" "$file" "$VALOR_MARK_S" "$VALOR_MARK_E" "$content" <<'PYEOF'
import os, shutil, sys, tempfile
mode, path, begin, end, content_path = sys.argv[1:6]
begin, end = begin.encode(), end.encode()
try:
    with open(path, "rb") as f:
        raw = f.read()
except FileNotFoundError:
    raw = b""
# Split on LF only, keep line endings; a marker is a line that is EXACTLY the
# marker (CR allowed): indented or inline text is the user's own content.
lines = raw.split(b"\n") if raw else []
if raw.endswith(b"\n"):
    lines.pop()
def kind(line):
    t = line[:-1] if line.endswith(b"\r") else line
    return "B" if t == begin else ("E" if t == end else "")
out, bodies, i, bad = [], [], 0, False
while i < len(lines):
    if kind(lines[i]) == "B":
        j = i + 1
        while j < len(lines) and not kind(lines[j]):
            j += 1
        if j >= len(lines) or kind(lines[j]) != "E":
            bad = True
            break
        bodies.append(lines[i + 1:j])
        if out and out[-1] == b"":
            out.pop()  # the one empty line the installer adds before the block
        i = j + 1
    else:
        out.append(lines[i])
        i += 1
def stop(msg):
    sys.stderr.write("  [STOP] %s\n         Left the file unchanged. Fix it, then re-run.\n" % msg)
    sys.exit(1)
if mode == "extract":
    if bad or not bodies:
        sys.exit(1)
    if len(bodies) != 1:
        sys.exit(3)
    sys.stdout.buffer.write(b"".join(l + b"\n" for l in bodies[0]))
    sys.exit(0)
if bad:
    stop("%s has a '%s' line with no '%s' line after it." % (path, begin.decode(), end.decode()))
real = os.path.realpath(path)
if os.path.exists(real):
    if not os.access(real, os.W_OK):
        stop("%s is not writable." % path)
    folder = os.path.dirname(real) or "."
else:
    # Not created yet: the nearest existing parent must be writable.
    folder = os.path.dirname(real)
    while folder and not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    folder = folder or "."
if not (os.access(folder, os.W_OK) and os.access(folder, os.X_OK)):
    stop("the folder %s is not writable, so %s cannot be written." % (folder, path))
if mode == "install":
    with open(content_path, "rb") as f:
        content = f.read()
    if content and not content.endswith(b"\n"):
        content += b"\n"
    data = b"\n".join(out) + (b"\n" if out else b"")
    data += b"\n" + begin + b"\n" + content + end + b"\n"
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if os.path.exists(real):
            shutil.copymode(real, tmp)
        else:
            um = os.umask(0)
            os.umask(um)
            os.chmod(tmp, 0o666 & ~um)  # a new file honours the user's umask
        os.replace(tmp, real)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
PYEOF
}

# Validate both user rule files BEFORE any install step writes anything, so a
# malformed file cannot leave a half-finished install.
preflight_rule_files() {
    local t
    for t in "$@"; do
        case "$t" in
            claude-code) valor_block check "$HOME/.claude/CLAUDE.md" || return 1 ;;
            codex) valor_block check "$HOME/.codex/AGENTS.md" || return 1 ;;
        esac
    done
}

install_target_compact() {
    local t="$1"
    local label=""
    local cmd_count=${#COMMAND_MAP[@]}

    case "$t" in
        claude-code)
            label="Claude Code"
            local cdir="$HOME/.claude"
            local ccmds="$cdir/commands"
            mkdir -p "$cdir" "$ccmds"

            valor_block install "$cdir/CLAUDE.md" "$RULE_SOURCE" || exit 1

            for entry in "${COMMAND_MAP[@]}"; do
                IFS=':' read -r src_name cc_name skill_name description <<< "$entry"
                cp "$SCRIPT_DIR/commands/$src_name.md" "$ccmds/$cc_name.md"
            done
            prune_orphans command "$ccmds"

            echo "$label:"
            echo "  [OK] Agent rule -> ~/.claude/CLAUDE.md"
            echo "  [OK] $cmd_count commands -> ~/.claude/commands/"
            ;;
        codex)
            label="Codex CLI"
            local cdir="$HOME/.codex"
            local cskills="$cdir/skills"
            mkdir -p "$cdir"

            local rule_tmp
            rule_tmp=$(mktemp)
            generate_codex_rule_content "$RULE_SOURCE" > "$rule_tmp"
            valor_block install "$cdir/AGENTS.md" "$rule_tmp" || { rm -f "$rule_tmp"; exit 1; }
            rm -f "$rule_tmp"

            for entry in "${COMMAND_MAP[@]}"; do
                IFS=':' read -r src_name cc_name skill_name description <<< "$entry"
                mkdir -p "$cskills/$skill_name"
                generate_skill "$SCRIPT_DIR/commands/$src_name.md" \
                    "$cskills/$skill_name/SKILL.md" "$skill_name" "$description"
            done
            prune_orphans skill "$cskills"

            echo "$label:"
            echo "  [OK] Agent rule -> ~/.codex/AGENTS.md"
            echo "  [OK] $cmd_count skills -> ~/.codex/skills/"
            ;;
        cursor)
            label="Cursor"
            local crules="$HOME/.cursor/rules"
            local cskills="$HOME/.cursor/skills"
            mkdir -p "$crules"

            generate_cursor_rule "$RULE_SOURCE" "$crules/valor-agent.mdc"

            for entry in "${COMMAND_MAP[@]}"; do
                IFS=':' read -r src_name cc_name skill_name description <<< "$entry"
                mkdir -p "$cskills/$skill_name"
                generate_skill "$SCRIPT_DIR/commands/$src_name.md" \
                    "$cskills/$skill_name/SKILL.md" "$skill_name" "$description"
            done
            prune_orphans skill "$cskills"

            echo "$label:"
            echo "  [OK] Agent rule -> ~/.cursor/rules/valor-agent.mdc"
            echo "  [OK] $cmd_count skills -> ~/.cursor/skills/"
            ;;
    esac
    record_installed_target "$t"
}

# Run check_drift for a target, only print DRIFT/MISSING lines (silent if clean)
check_drift_quiet() {
    local t="$1"
    local saved_target="$TARGET"
    TARGET="$t"
    case "$t" in
        cursor)
            AGENT_RULES="$HOME/.cursor/rules"
            AGENT_SKILLS="$HOME/.cursor/skills"
            ;;
        codex)
            CODEX_DIR="$HOME/.codex"
            CODEX_SKILLS="$CODEX_DIR/skills"
            ;;
        claude-code)
            CLAUDE_DIR="$HOME/.claude"
            CLAUDE_COMMANDS="$CLAUDE_DIR/commands"
            ;;
    esac
    local output
    output=$(check_drift 2>&1) || true
    echo "$output" | grep -E '^\[(DRIFT|MISSING)' || true
    TARGET="$saved_target"
}

print_summary_all() {
    echo ""
    echo "=== Installed (v$VALOR_VERSION) ==="
    echo ""
    echo "Agents:"
    echo "  1. Morning Briefing  -- auto-suggests before 11am"
    echo "  2. PR Review Coach   -- 'review PR #NNN'"
    echo "  3. Design Doc Coach  -- 'design doc for TICKET'"
    echo "  4. Weekly Reflection -- auto-suggests Friday"
    echo "  5. Evening Wrap-up   -- auto-suggests after 4pm"
    echo "  6. 1:1 Prep          -- 'prep for 1:1'"
    echo "  7. Project Sync Prep -- 'sync prep' before a project sync"
    echo "  8. Performance Reflection -- 'half-year reflection' at review time"
    echo "  9. Upward Feedback   -- 'feedback about my manager' at review time"
    echo "  10. Setup            -- /valor-setup or 'set up valor'"
    echo "  11. PR Review Console -- 'build a review console for #NNN'"
    echo "  12. Ambient Coaching -- always on ('valor quiet' to suppress)"
    echo ""
    echo "Next step: run /valor-setup (or say 'set up valor') in your agent"
    echo ""
    echo "Integrations:"
    python3 -c "
import json
from pathlib import Path
state = json.loads((Path.home() / '.valor' / 'state.json').read_text())
intg = state.get('integrations', {})
parts = []
for key, label in [('github', 'GitHub'), ('jira', 'Jira'), ('calendar', 'Calendar'), ('news', 'News')]:
    icon = '✓' if intg.get(key, False) else '✗'
    parts.append(f'{icon} {label}')
print('  ' + '    '.join(parts))
" 2>/dev/null || echo "  (could not read integrations)"
    echo ""
    echo "Data: $VALOR_HOME/"
}

# --- Handle --target all install (single-pass, compact output) ---
if [ "$TARGET" = "all" ]; then
    echo ""
    echo "=== Valor Installer ==="
    echo ""
    preflight_rule_files claude-code codex || exit 1
    install_shared
    echo ""
    for t in claude-code codex cursor; do
        install_target_compact "$t"
    done
    # Quiet drift check -- only show problems (deduplicate shared-file lines)
    drift_issues=""
    for t in claude-code codex cursor; do
        drift_issues+="$(check_drift_quiet "$t")"$'\n'
    done
    drift_issues=$(echo "$drift_issues" | sort -u | sed '/^$/d')
    if [ -n "$drift_issues" ]; then
        echo ""
        echo "Drift detected:"
        echo "$drift_issues"
    fi
    print_summary_all
    exit 0
fi

# --- Single-target flow below ---

if [ "$CHECK_ONLY" = true ]; then
    echo "=== Valor Drift Check ($TARGET) ==="
    echo ""
    check_drift
    exit $?
fi

echo "=== Valor Installer ($TARGET) ==="
echo ""
preflight_rule_files "$TARGET" || exit 1
install_shared
echo ""
install_target_compact "$TARGET"
# Quiet drift check -- only show problems
drift_issues=$(check_drift_quiet "$TARGET")
if [ -n "$drift_issues" ]; then
    echo ""
    echo "Drift detected:"
    echo "$drift_issues"
fi
print_summary_all
