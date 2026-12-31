"""Tests for the two Herdr wrappers octo-lite still ships.

Both are thin shims over native Herdr commands, so there is nothing to test in
the happy path that Herdr does not already own. What is tested here is only the
handful of failure modes that are real, silent, and were each observed against a
live Herdr 0.9.0:

  * a freshly created pane is not yet at a shell prompt (`agent_pane_busy`)
  * an agent that opens its trusted-folder dialog reports `agent_not_ready` from
    `agent start`, which is a started agent awaiting a keystroke, not a failure
  * the dialog's highlighted row may be "No, exit", so confirming blindly kills
    the agent being spawned
  * a failed spawn must not leave an orphan tab behind
  * `herdr-say` must map a blocked target to exit 75, which is the contract
    `herdr-wake`, Spec Chat's wake provider, relies on
  * a Codex contract sent as a prompt is worked as a task, and a Codex thread
    on the shared daemon outlives its tab
  * a detached child outlives its closed tab unless `herdr-close` reaps it
  * `herdr agent wait` on an agent outlives the agent's closed tab, so every
    wait is bounded, and a gone from the waiter's own close would read as news
    of an agent spawned again under the same name
  * a parked agent must hold no process but its pane's shell and what it
    started apart from its terminal, refuse when working or Codex, and resume
    once, in its own pane while Herdr has it, under its name when messaged
  * Herdr reports a starting Claude idle before its prompt takes input, and
    a message typed then sits in the prompt unsubmitted
  * a hand-off log may hold a line that is not JSON, or a parked line or
    session record naming no role, and none may break a park or a resume
  * a pane's Claude session record may be one an ended Claude left at a pid
    since reused, or a background session's that carries the pane's id
  * Claude may offer to teach auto mode about the box a moment after it
    reports a status, and a brief sent then lands in that offer
  * Herdr ids repeat across sessions, so state, parking, waking, and closing
    must stay in the caller's Herdr session
  * a Claude agent's turn may die at once on an API rate limit, so Herdr sees
    it work though it never processed the message
  * a message queued behind a running turn may never be taken in, and Claude
    records a slash command transformed, never as typed
  * Herdr reports a prompt stalled that the agent took in all the same, or
    that sits typed in its input, unsent
  * a wake send outliving Spec Chat's bound fails after Spec Chat counted it
    sent, so only the operator can be told
  * a box that protects its Herdr server from the out-of-memory killer passes
    that protection to every pane's shell, and through it to each agent and
    its tests, which only root may lower again
  * a background command's end invokes only a Claude caller, and a message
    typed to a Claude caller reads as the operator's, so a wait on an agent
    ends a Claude caller's own task, wakes any other by message, and ends
    with the caller's tab
  * an ending Claude ends every process under it, a test the every-role
    recipe runs in a session of its own too, and a background task's end
    seen while it runs starts a turn, so a park must move a kept test out
    from under a Claude it has stopped (Claude 2.1.341, 2026-12-10)
"""

import contextlib
import hashlib
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
import types
import unittest
import uuid
from pathlib import Path

from tests import progress
from tests.test_box_lock import BOX, LOCK, alive
from tests.test_run_recipe import session, spans

ROOT = Path(__file__).resolve().parents[1]
SPAWN = ROOT / "skills/herdr-comms/assets/herdr-spawn"
SAY = ROOT / "skills/herdr-comms/assets/herdr-say"
ASK = ROOT / "skills/herdr-comms/assets/herdr-ask"
WAKE = ROOT / "skills/herdr-comms/assets/herdr-wake"
CLOSE = ROOT / "skills/herdr-comms/assets/herdr-close"
AWAIT = ROOT / "skills/herdr-comms/assets/herdr-await"
SESSION = ROOT / "skills/herdr-comms/assets/herdr-claude-session"
STATE = ROOT / "scripts/octo-lite-state"
PART = ROOT / "agents/parts/every-role.md"
# What a spawn exports of the operating model it handed: the file, and its
# hand-over, the repository it handed it in and the file as one value,
# <repository>:<file> (herdr-transport.spec.html#roles-operating-model).
HANDED = ("OCTO_LITE_OPERATING_MODEL", "OCTO_LITE_OPERATING_MODEL_HANDED")


def scratch_of(env, name, key=None):
    # The scratch folder of agent name spawned from env, in Herdr session key,
    # else env's: 12 hex characters of sha256 of <key>/<name>, in ~/.ol
    # (disk.spec.html#scratch-folder).
    key = key or env.get("HERDR_SESSION", "default")
    return Path(env["HOME"], ".ol", hashlib.sha256(f"{key}/{name}".encode()).hexdigest()[:12])


def scratch_line(folder):
    # The line naming the scratch folder by its literal path, which every
    # start, resume, and reload hands right after the every-role part.
    return f"Your scratch folder, `$TMPDIR`, is `{folder}`."


def part_handed(env, name):
    # What a spawn from env hands agent name ahead of any operating model.
    return PART.read_text() + "\n" + scratch_line(scratch_of(env, name)) + "\n"

# A stand-in for the `herdr` binary. Behaviour is driven entirely by environment
# variables so each test can pose one exact failure without a live server.
FAKE_HERDR = r"""#!/usr/bin/env bash
set -eu
echo "$*" >>"$FAKE_LOG"
[[ -z "${FAKE_ENV_LOG:-}" ]] || echo "session=${HERDR_SESSION:-} socket=${HERDR_SOCKET_PATH:-}" >>"$FAKE_ENV_LOG"
[[ -z "${FAKE_HOME_LOG:-}" ]] || echo "${HOME-unset}" >>"$FAKE_HOME_LOG"
sub="$1 ${2:-}"

dialog_state() { [[ -f "$FAKE_DIALOG" ]] && cat "$FAKE_DIALOG" || echo none; }
# Codex 0.180.0's review of hooks it does not trust, the row $1 names
# highlighted; hooksonly, one with no row that goes on without trust.
hook_review() {
  local n=0 row rows=("Review hooks" "Trust all and continue" "Continue without trusting (hooks won't run)")
  [[ "$1" != hooksonly ]] || rows=("${rows[@]:0:2}")
  printf '  Hooks need review\n  6 hooks are new or changed.\n  Hooks can run outside the sandbox after you trust them.\n\n'
  for row in "${rows[@]}"; do
    n=$((n + 1)); [[ "$1" == "hooks$n" || "$1 $n" == "hooksonly 1" ]] && printf '\xe2\x80\xba ' || printf '  '
    printf '%s. %s\n' "$n" "$row"
  done
  printf '\n  enter confirm \xc2\xb7 esc skip\n'
}
# FAKE_GONE lists targets Herdr finds no agent for; a started name leaves it.
gone() { [[ -f "${FAKE_GONE:-}" ]] && grep -qxF "$1" "$FAKE_GONE"; }
not_found() { echo '{"error":{"code":"agent_not_found","message":"not found"}}' >&2; exit 1; }
# Herdr's own refusal of name $1 (read on Herdr 0.9.0).
name_form() {
  [[ "$1" =~ ^[abcdefghijklmnopqrstuvwxyz][abcdefghijklmnopqrstuvwxyz0123456789_-]{0,31}$ ]] ||
    { echo '{"error":{"code":"invalid_agent_name","message":"agent name must start with a lowercase letter"}}' >&2; exit 1; }
}
# FAKE_BLOCKED lists targets blocked on interactive input until the test frees
# them; a line "TARGET MESSAGE" refuses only that prompt.
blocked() { [[ -f "${FAKE_BLOCKED:-}" ]] && grep -qxF "$1" "$FAKE_BLOCKED"; }
# FAKE_HELD, once written, poses an agent that ended: Herdr still finds it, and
# refuses its name to a start, for the number of reads FAKE_HELD holds, then
# frees it; a start then clears it. FAKE_AGENT_CLAUDE is the pid of the agent's
# Claude: once that has exited, FAKE_HELD holds FAKE_HOLD reads, else none,
# as Herdr 0.9.0 still found a Claude a second after its TERM. A stopped
# Claude, whose shell took the terminal back, is ended to Herdr too, which
# reads the pane's foreground process (ANN-2512).
ended() {
  [[ -n "${FAKE_AGENT_CLAUDE:-}" && ! -e "$FAKE_HELD" && ! -e "$FAKE_HELD.started" ]] || return 0
  ps -o stat= -p "$FAKE_AGENT_CLAUDE" | grep -qv '^[ZT]' || echo "${FAKE_HOLD:-0}" >"$FAKE_HELD"
}
held() { ended; [[ -f "${FAKE_HELD:-}" && "$(cat "$FAKE_HELD")" != 0 ]]; }
freed() {
  ended
  [[ -f "${FAKE_HELD:-}" ]] || return 1
  held && { echo $(($(cat "$FAKE_HELD") - 1)) >"$FAKE_HELD"; return 1; }
  echo "free $1" >>"$FAKE_LOG"
}
# A Claude agent starting in pane $1, as Claude starts: its process in the pane
# (FAKE_CLAUDES lists its pid, for the test to end), and its session record, of
# the session it resumes, under the name it starts with, at the folder it
# starts in, the spawn's, which gets its status once its prompt takes input.
# FAKE_CLAUDE_BOOT holds that off until that many reads of the agent, though
# Herdr reports it idle; FAKE_CLAUDES.booting holds the reads left. It reads
# its appended system prompt file once, at its start, into
# FAKE_START_ARGV.prompt, and into FAKE_START_ARGV.prompt.PANE for the pane it
# starts in. It draws the dialog FAKE_LATE_DIALOG names once Herdr has
# reported it, as Claude may draw its auto mode offer.
claude_in() {
  local pane="$1" sid="s-new" name="" pid rec; shift
  while (($#)); do
    case "$1" in
      --resume) sid="$2" ;;
      --name) name="$2" ;;
      --append-system-prompt-file) tee "$FAKE_START_ARGV.prompt" <"$2" >"$FAKE_START_ARGV.prompt.$pane" ;;
    esac
    shift
  done
  HERDR_PANE_ID="$pane" "$FAKE_SLEEP" 600 </dev/null >/dev/null 2>&1 & pid=$!
  echo "$pid" >>"$FAKE_CLAUDES"
  mkdir -p "$HOME/.claude/sessions"; rec="$HOME/.claude/sessions/$pid.json"
  jq -nc --argjson pid "$pid" --arg sid "$sid" --arg start "$(cut -d' ' -f22 "/proc/$pid/stat")" \
    --arg boot "${FAKE_CLAUDE_BOOT:-}" --arg name "$name" --arg cwd "$PWD" \
    '{pid: $pid, sessionId: $sid, procStart: $start, name: $name, cwd: $cwd} + if $boot == "" then {status: "idle"} else {} end' >"$rec"
  [[ -z "${FAKE_CLAUDE_BOOT:-}" ]] || echo "$FAKE_CLAUDE_BOOT $rec" >"$FAKE_CLAUDES.booting"
  [[ -z "${FAKE_LATE_DIALOG:-}" ]] || echo "$FAKE_LATE_DIALOG" >"$FAKE_DIALOG.late"
}
# One read of a booting Claude: at its last, its record gets its status.
booted() {
  local n rec
  [[ -f "$FAKE_CLAUDES.booting" ]] || return 0
  read -r n rec <"$FAKE_CLAUDES.booting"
  if ((n > 1)); then echo "$((n - 1)) $rec" >"$FAKE_CLAUDES.booting"; return; fi
  jq -c '.status = "idle"' "$rec" >"$rec.new" && mv "$rec.new" "$rec" && rm "$FAKE_CLAUDES.booting"
}
# A Claude agent taking in message $1.
# FAKE_REPLIES: one line per message, the Claude agent's reply that its
# transcript FAKE_TRANSCRIPT records after the record carrying the message,
# as Claude does: rate_limit, ok, or none. Two words pose a target already
# working: the message is enqueued, the running turn's reply (the first)
# lands at once, and the message is taken in later, its reply the second:
# mid-turn after an ok, at the turn's end after a rate_limit; a second
# exit: the turn ends, or Claude exits, before taking it in.
# FAKE_TRANSCRIPT.later holds what lands later, one line per wait (sleep),
# a blank line the running turn's time.
# A slash command's user record is Claude's: its name and args in tags.
take_in() {
  [[ -n "${FAKE_REPLIES:-}" ]] || return 0
  local first second text="$1" said="$1" cmd args submitted
  read -r first second <"$FAKE_REPLIES" || true; sed -i 1d "$FAKE_REPLIES"
  mkdir -p "$(dirname "$FAKE_TRANSCRIPT")"
  at() { date -u +%FT%T.%3NZ; }
  record() { jq -nc --arg m "$text" --arg s "$said" --arg at "$(at)" "{isSidechain: false, timestamp: \$at} + $1"; }
  reply() { case "$1" in
      rate_limit) record '{type: "assistant", isApiErrorMessage: true, error: "rate_limit", apiErrorStatus: 429, message: {content: [{type: "text", text: "API Error: Request rejected (429) · All credentials are cooling down"}]}}' ;;
      ok) record '{type: "assistant", message: {content: [{type: "text", text: "on it"}]}}' ;;
    esac; }
  if [[ "$text" == /* ]]; then
    cmd="${text%% *}" args="${text#"${text%% *}"}"
    said="<command-name>$cmd</command-name>
        <command-message>${cmd#/}</command-message>
        <command-args>${args# }</command-args>"
  fi
  if [[ -z "$second" ]]; then
    { record '{type: "user", message: {role: "user", content: $s}}'; reply "$first"; } >>"$FAKE_TRANSCRIPT"
  else
    submitted="$(at)"
    { record '{type: "queue-operation", operation: "enqueue", content: $m}'; reply "$first"; } >>"$FAKE_TRANSCRIPT"
    { printf '\n%.0s' {1..12}
      if [[ "$second" == exit ]]; then
        :
      elif [[ "$first" == ok ]]; then
        record '{type: "queue-operation", operation: "remove", reason: "absorbed_mid_turn", content: $m}'
        record '{type: "user", message: {role: "user", content: [{type: "tool_result", content: "done"}]}}'
        record "{type: \"attachment\", attachment: {type: \"queued_command\", prompt: \$m}, timestamp: \"$submitted\"}"
      else
        record '{type: "queue-operation", operation: "dequeue"}'
        record '{type: "user", message: {role: "user", content: $s}}'
      fi
      reply "$second"; } >>"$FAKE_TRANSCRIPT.later"
  fi
}

case "$sub" in
  "workspace create")
    echo '{"result":{"workspace":{"workspace_id":"w2"},"tab":{"tab_id":"w2:t1"},"root_pane":{"pane_id":"w2:p1"}}}' ;;
  "tab create")
    echo '{"result":{"tab":{"tab_id":"w1:t1"},"root_pane":{"pane_id":"w1:p1"}}}' ;;
  "pane get")
    # FAKE_PANES lists the panes Herdr still has, an agent in it or not.
    # While FAKE_UNAVAILABLE exists, Herdr's server is too loaded to answer.
    [[ ! -e "${FAKE_UNAVAILABLE:-}" ]] ||
      { echo '{"error":{"code":"server_unavailable","message":"server unavailable"}}' >&2; exit 1; }
    [[ -f "${FAKE_PANES:-}" ]] && grep -qxF "$3" "$FAKE_PANES" ||
      { echo '{"error":{"code":"pane_not_found","message":"not found"}}' >&2; exit 1; }
    echo "{\"result\":{\"pane\":{\"pane_id\":\"$3\"}}}" ;;
  "pane process-info")
    # FAKE_SHELL_PID is the pid of the pane's shell.
    echo "{\"result\":{\"process_info\":{\"pane_id\":\"$4\",\"shell_pid\":${FAKE_SHELL_PID:-null}}}}" ;;
  "agent rename")
    name_form "$4"
    [[ -z "${FAKE_RENAME_FAIL:-}" ]] || { echo '{"error":{"code":"agent_name_taken","message":"already used"}}' >&2; exit 1; }
    echo '{"result":{}}' ;;
  "agent list")
    echo "${FAKE_AGENT_LIST:-{\}}" ;;
  "pane list")
    # FAKE_DEAF is a session that answers FAKE_DEAF_SAYS, its exit code first.
    [[ -z "${FAKE_DEAF:-}" || "${HERDR_SESSION:-}" != "$FAKE_DEAF" ]] ||
      { echo "${FAKE_DEAF_SAYS#* }"; exit "${FAKE_DEAF_SAYS%% *}"; }
    echo "${FAKE_PANE_LIST:-{\}}" ;;
  "session list")
    # FAKE_SESSION_LIST lists the box's Herdr sessions, each with its socket.
    echo "${FAKE_SESSION_LIST:-{\}}" ;;
  "tab close"|"workspace close")
    # Herdr then finds no agent it closed, by name or pane id, and takes
    # longer than a wait's bound to return, so a wait not ended before the
    # close sees its agent gone (ANN-1316).
    [[ "$1" == tab ]] && f=tab_id || f=workspace_id
    jq -r --arg f "$f" --arg id "$3" '.result.agents[]? | select(.[$f] == $id) | (.name // empty), .pane_id' \
      <<<"${FAKE_AGENT_LIST:-{\}}" >>"$FAKE_GONE"
    # Nor has it any pane it closed.
    jq -r --arg f "$f" --arg id "$3" '.result.panes[]? | select(.[$f] == $id) | .pane_id' \
      <<<"${FAKE_PANE_LIST:-{\}}" | while read -r p; do sed -i "/^$p\$/d" "$FAKE_PANES" 2>/dev/null || :; done
    # FAKE_PANE_PID is a process of its pane, which Herdr ends with it.
    [[ -z "${FAKE_PANE_PID:-}" ]] || kill -KILL "$FAKE_PANE_PID"
    "$FAKE_SLEEP" 0.5
    echo "CLOSED" >>"$FAKE_CLOSED"; echo '{"result":{}}' ;;
  "agent start")
    n=0
    [[ -f "$FAKE_START_COUNT" ]] && n="$(cat "$FAKE_START_COUNT")"
    n=$((n + 1)); echo "$n" >"$FAKE_START_COUNT"
    printf '%s\0' "$@" >"$FAKE_START_ARGV"
    # The out-of-memory score adjustment the agent inherits from its pane's shell.
    cat "/proc/$FAKE_SHELL_PID/oom_score_adj" >"$FAKE_START_ARGV.score" 2>/dev/null || :
    name_form "$3"
    if held; then
      echo '{"error":{"code":"agent_name_taken","message":"agent name is already used; status=Done"},"id":"cli:agent:start"}' >&2; exit 1
    fi
    # FAKE_START_FAIL_FRESH fails only a start that resumes no session.
    if [[ -n "${FAKE_START_FAIL_OTHER:-}" || ( -n "${FAKE_START_FAIL_FRESH:-}" && "$*" != *" --resume "* ) ]]; then
      echo '{"error":{"code":"agent_pane_not_found","message":"no pane"},"id":"cli:agent:start"}' >&2; exit 1
    fi
    [[ ! -f "${FAKE_HELD:-}" ]] || mv "$FAKE_HELD" "$FAKE_HELD.started"
    if [[ -n "${FAKE_START_BUSY_COUNT:-}" && "$n" -le "$FAKE_START_BUSY_COUNT" ]]; then
      echo '{"error":{"code":"agent_pane_busy","message":"not an available shell"},"id":"cli:agent:start"}' >&2; exit 1
    fi
    # FAKE_START_GATE holds the start until the test creates that file.
    while [[ -n "${FAKE_START_GATE:-}" && ! -e "$FAKE_START_GATE" ]]; do sleep 0.05; done
    # Herdr then finds the agent, by name and pane id.
    if [[ -f "${FAKE_GONE:-}" ]]; then sed -i "/^$3\$/d; /^$7\$/d" "$FAKE_GONE"; fi
    [[ "$5" != claude ]] || claude_in "$7" "${@:8}"
    # A Codex agent loads for FAKE_LOADING reads of it, its status unknown to
    # Herdr, and draws the dialog FAKE_LATE_DIALOG names once loaded.
    if [[ "$5" == codex && -n "${FAKE_LATE_DIALOG:-}" ]]; then
      echo "$FAKE_LOADING" >"$FAKE_DIALOG.loading"; echo none >"$FAKE_DIALOG"
    fi
    # agent_not_ready: started, but on its trust dialog.
    if [[ -n "${FAKE_START_NOT_READY:-}" ]]; then
      echo '{"error":{"code":"agent_not_ready","message":"blocked during startup"},"id":"cli:agent:start"}' >&2; exit 1
    fi
    echo '{"result":{}}' ;;
  "pane read")
    case "$(dialog_state)" in
      no)  printf ' Quick safety check: Is this a project you created or one you trust?\n ❯ No, exit\n   Yes, I trust this folder\n' ;;
      yes) printf ' Quick safety check: Is this a project you created or one you trust?\n   No, exit\n ❯ Yes, I trust this folder\n' ;;
      # A dialog the pane's fourth read finds gone: blank, or not read at all.
      blank|unread)
        if (($(grep -c '^pane read ' "$FAKE_LOG") <= 3)); then
          printf ' Quick safety check: Is this a project you created or one you trust?\n   No, exit\n'
        elif [[ "$(dialog_state)" == unread ]]; then exit 1
        fi ;;
      stuck) printf ' Quick safety check: Is this a project you created or one you trust?\n   No, exit\n ❯ Yes, I trust this folder\n' ;;
      codexno)  printf ' Do you trust the contents of this directory?\n   1. Yes, continue\n \xe2\x80\xba 2. No, quit\n' ;;
      codexyes) printf ' Do you trust the contents of this directory?\n \xe2\x80\xba 1. Yes, continue\n   2. No, quit\n' ;;
      codexquit)  printf ' Do you trust the contents of this directory?\n   1. Trust and continue\n \xe2\x80\xba 2. Quit\n' ;;
      codextrust) printf ' Do you trust the contents of this directory?\n \xe2\x80\xba 1. Trust and continue\n   2. Quit\n' ;;
      hookskey) printf ' Hooks need review\n Press t to trust all hooks\n' ;;
      hookslist) printf '  Hooks\n  6 hooks need review before they can run.\n\xe2\x80\xba PreToolUse   1  0  1\n  t trust all \xc2\xb7 enter review \xc2\xb7 esc close\n' ;;
      hooks[123]|hooksonly) hook_review "$(dialog_state)" ;;
      agyyes)     printf 'Accessing workspace:\n/root/workbench/wt/new-lane\nDo you trust the contents of this project?\nAntigravity CLI requires permission to read, edit, and execute files here.\n> Yes, I trust this folder\n  No, exit\n  \xe2\x86\x91/\xe2\x86\x93 Navigate \xc2\xb7 enter Confirm\n' ;;
      agyno)      printf 'Accessing workspace:\n/root/workbench/wt/new-lane\nDo you trust the contents of this project?\nAntigravity CLI requires permission to read, edit, and execute files here.\n  Yes, I trust this folder\n> No, exit\n  \xe2\x86\x91/\xe2\x86\x93 Navigate \xc2\xb7 enter Confirm\n' ;;
      theme)    printf ' Choose the text style\n   1. Auto\n \xe2\x9d\xaf 2. Dark mode\n   3. Light mode\n' ;;
      # Written a line at a time, as Herdr may write a read, the pause letting
      # a reader that quits at the offer's first line always cut the read off.
      automode) printf ' Teach auto mode about your environment?\n'; "$FAKE_SLEEP" 0.2
        printf ' Claude Code reads this project and your recent Claude sessions.\n \xe2\x9d\xaf 1. Yes, teach it\n   2. Not now\n' ;;
      # FAKE_PROMPT holds an agent's input line, or its screen, as Herdr reads it.
      *)   printf 'root@box:/tmp# \n'; [[ ! -f "${FAKE_PROMPT:-}" ]] || cat "$FAKE_PROMPT" ;;
    esac ;;
  "pane send-keys")
    key="${4:-}"
    case "$(dialog_state)" in
      codexno)
        # confirming here picks "No, quit" and kills the agent
        [[ "$key" == Enter ]] && echo "CONFIRMED_NO_EXIT" >>"$FAKE_WRONG"
        [[ "$key" == Up ]] && echo codexyes >"$FAKE_DIALOG"
        [[ "$key" == Down ]] && echo codexyes >"$FAKE_DIALOG" ;;
      codexquit)
        # confirming here picks "Quit" and kills the agent
        [[ "$key" == Enter ]] && echo "CONFIRMED_NO_EXIT" >>"$FAKE_WRONG"
        [[ "$key" == Up || "$key" == Down ]] && echo codextrust >"$FAKE_DIALOG" ;;
      codextrust)
        [[ "$key" == Enter ]] && echo none >"$FAKE_DIALOG" ;;
      codexyes)
        [[ "$key" == Enter ]] && echo none >"$FAKE_DIALOG" ;;
      hooks3)
        [[ "$key" == Enter ]] && echo untrusted >"$FAKE_DIALOG"
        [[ "$key" == Down ]] && echo hooks1 >"$FAKE_DIALOG" ;;
      hooks[12]|hooksonly)
        [[ "$key" == Enter ]] && echo "TRUSTED_OR_LEFT_IN_REVIEW" >>"$FAKE_WRONG"
        [[ "$key" == Down ]] && echo "hooks$(($(dialog_state | tr -dc 0-9) + 1))" >"$FAKE_DIALOG" ;;
      agyyes)
        [[ "$key" == Enter ]] && echo none >"$FAKE_DIALOG"
        [[ "$key" == Down || "$key" == Up ]] && echo agyno >"$FAKE_DIALOG" ;;
      agyno)
        [[ "$key" == Enter ]] && echo "CONFIRMED_NO_EXIT" >>"$FAKE_WRONG"
        [[ "$key" == Down || "$key" == Up ]] && echo agyyes >"$FAKE_DIALOG" ;;
      theme)
        [[ "$key" == Enter ]] && echo none >"$FAKE_DIALOG" ;;
      automode)
        # Confirming accepts the offer, whose scan reads the box.
        [[ "$key" == Enter ]] && echo "ACCEPTED_AUTO_MODE" >>"$FAKE_WRONG"
        [[ "$key" == esc ]] && echo none >"$FAKE_DIALOG" ;;
      no)
        # Confirming here is the bug this suite exists to catch: it selects
        # "No, exit" and kills the agent that was just spawned.
        [[ "$key" == Enter ]] && echo "CONFIRMED_NO_EXIT" >>"$FAKE_WRONG"
        [[ "$key" == Down ]] && echo yes >"$FAKE_DIALOG" ;;
      yes)
        [[ "$key" == Enter ]] && echo none >"$FAKE_DIALOG" ;;
    esac
    echo '{"result":{}}' ;;
  "agent send-keys")
    # An agent on a dialog refuses agent-level input; the dialog must be answered
    # at the pane. Failing here keeps the wrappers honest about which one they use.
    if [[ "$(dialog_state)" != none ]] || blocked "$3"; then
      echo '{"error":{"code":"agent_blocked","message":"requires interactive input"},"id":"cli:agent:send-keys"}' >&2; exit 1
    fi
    # Enter submits what sits typed in its input.
    if [[ "$4" == enter && -s "${FAKE_PROMPT:-}" ]]; then take_in "$(cat "$FAKE_PROMPT")"; : >"$FAKE_PROMPT"; fi
    echo '{"result":{}}' ;;
  "agent get")
    # FAKE_NEVER_READY poses an agent that starts but never reports a session,
    # which is the window in which a prompt is silently lost.
    booted
    if [[ -f "${FAKE_DIALOG:-}.loading" ]]; then
      n="$(cat "$FAKE_DIALOG.loading")"
      if ((n > 0)); then
        echo $((n - 1)) >"$FAKE_DIALOG.loading"; echo '{"result":{"agent":{"agent_status":"unknown"}}}'; exit
      fi
      rm "$FAKE_DIALOG.loading"; echo "$FAKE_LATE_DIALOG" >"$FAKE_DIALOG"
    fi
    [[ ! -f "${FAKE_DIALOG:-}.late" ]] || mv "$FAKE_DIALOG.late" "$FAKE_DIALOG"
    if gone "$3" || freed "$3"; then
      not_found
    elif [[ -n "${FAKE_AGENT_GET_ERROR:-}" ]]; then
      echo "$FAKE_AGENT_GET_ERROR" >&2; exit 1
    elif [[ -n "${FAKE_AGENT_GET_HANG:-}" ]]; then
      exec sleep 30
    elif [[ -n "${FAKE_AGENT_GET_FILE:-}" ]]; then
      # The agent as the test last set it, SEQ a new number at each read.
      sed "s/SEQ/$(wc -l <"$FAKE_LOG")/" "$FAKE_AGENT_GET_FILE"
    elif [[ -n "${FAKE_AGENT_GET:-}" ]]; then
      # FAKE_AGENT_GET_WARN: a successful get that also warns on stderr.
      [[ -z "${FAKE_AGENT_GET_WARN:-}" ]] || echo "$FAKE_AGENT_GET_WARN" >&2
      # Working while a running turn's time (a blank line) is still to land.
      if [[ -n "${FAKE_TRANSCRIPT:-}" && -s "$FAKE_TRANSCRIPT.later" && -z "$(head -1 "$FAKE_TRANSCRIPT.later")" ]]; then
        jq -c '.result.agent.agent_status = "working"' <<<"$FAKE_AGENT_GET"
      else
        echo "$FAKE_AGENT_GET"
      fi
    elif [[ -n "${FAKE_NEVER_READY:-}" ]]; then
      echo '{"result":{"agent":{}}}'
    elif [[ -n "${FAKE_NO_SESSION:-}" ]]; then
      echo '{"result":{"agent":{"agent_status":"idle"}}}'
    else
      echo '{"result":{"agent":{"agent_session":{"value":"sess-123"},"agent_status":"idle"}}}'
    fi ;;
  "agent prompt")
    gone "$3" && not_found
    if [[ -n "${FAKE_PROMPT_BLOCKED:-}" ]] || blocked "$3" || blocked "$3 $4"; then
      echo '{"error":{"code":"agent_blocked","message":"requires interactive input"},"id":"cli:agent:prompt"}' >&2; exit 1
    fi
    # Typed into a Claude still booting, the message stays in its prompt unsubmitted.
    # FAKE_PROMPT_STALLED poses Herdr seeing no turn start, the message:
    # taken, taken in all the same; typed, kept typed in the agent's input
    # (FAKE_PROMPT) until an Enter submits it; screen, leaving the agent's
    # screen as FAKE_PROMPT.after has it; else never submitted.
    if [[ -n "${FAKE_PROMPT_STALLED:-}" || -e "$FAKE_CLAUDES.booting" ]]; then
      case "${FAKE_PROMPT_STALLED:-}" in
        taken) take_in "$4" ;;
        typed) printf '%s' "$4" >>"$FAKE_PROMPT" ;;
        screen) mv "$FAKE_PROMPT.after" "$FAKE_PROMPT" ;;
      esac
      echo '{"error":{"code":"agent_prompt_stalled","message":"no reaction"},"id":"cli:agent:prompt"}' >&2; exit 1
    fi
    if [[ -n "${FAKE_PROMPT_NOT_FOUND:-}" ]]; then
      echo '{"error":{"code":"agent_not_found","message":"not found"},"id":"cli:agent:prompt"}' >&2; exit 1
    fi
    # FAKE_PROMPT_NOT_READY: the agent's Claude is no longer its pane's
    # foreground process, as one its shell took the terminal back from.
    if [[ -n "${FAKE_PROMPT_NOT_READY:-}" ]]; then
      echo '{"error":{"code":"agent_not_ready","message":"agent is no longer the pane foreground process"},"id":"cli:agent:prompt"}' >&2; exit 1
    fi
    take_in "$4"
    # FAKE_LATE holds records Claude writes once after the message it took in.
    [[ ! -s "${FAKE_LATE:-}" ]] || { cat "$FAKE_LATE" >>"$FAKE_TRANSCRIPT"; : >"$FAKE_LATE"; }
    echo "delivered $3 $4" >>"$FAKE_LOG"
    echo '{"result":{"agent":{"agent_status":"working"}}}' ;;
  "agent wait")
    # Herdr's wait: it ends once its target is in a state --until names, by
    # default idle, done, or blocked. The target is blocked while FAKE_BLOCKED
    # lists it, else stopped in FAKE_WAIT_STATUS at state_change_seq 42, or 44
    # once FAKE_WORKED exists: it worked (43) and stopped again, its one work.
    # FAKE_WORKS_AFTER_WAIT has it do so just as a wait ends. FAKE_WAIT_EXITED
    # poses the agent exiting first. FAKE_WAIT_GATE holds the wait until the
    # test creates that file, held on as Herdr holds a wait on an agent whose
    # tab closes. Held past --timeout, the wait fails with Herdr's code timeout,
    # at a fast stand-in bound. While FAKE_UNAVAILABLE exists, Herdr's server is
    # too loaded to answer. The target's pane is FAKE_WAIT_PANE, else w9:p1.
    [[ ! -e "${FAKE_UNAVAILABLE:-}" ]] ||
      { echo '{"error":{"code":"server_unavailable","message":"server unavailable"}}' >&2; exit 1; }
    gone "$3" && not_found
    target="$3" states=() bound=; shift 3
    while (($#)); do case "$1" in --until) states+=("$2") ;; --timeout) bound=1 ;; esac; shift 2; done
    asked() { [[ " ${states[*]:-idle done blocked} " == *" $1 "* ]]; }
    hold() {
      local n=0
      while "$@"; do
        if [[ -n "$bound" ]] && ((++n > 6)); then
          echo '{"error":{"code":"timeout","message":"timed out waiting for agent status"},"id":"cli:agent:wait"}' >&2; exit 1
        fi
        sleep 0.05
      done
    }
    gated() { [[ -n "${FAKE_WAIT_GATE:-}" && ! -e "$FAKE_WAIT_GATE" ]]; }
    stuck() { blocked "$target" && ! asked blocked; }
    unworked() { [[ ! -e "$FAKE_WORKED" ]]; }
    hold gated
    hold stuck
    [[ -z "${FAKE_WAIT_EXITED:-}" ]] ||
      { echo '{"error":{"code":"agent_not_running","message":"agent exited"}}' >&2; exit 1; }
    s="${FAKE_WAIT_STATUS:-idle}" seq=42
    blocked "$target" && s=blocked
    [[ -e "$FAKE_WORKED" ]] && seq=44
    if ! asked "$s"; then
      # Its next work, never once it worked already.
      [[ -e "$FAKE_WORKED" ]] && hold true
      hold unworked
      s=working seq=43
    fi
    [[ -z "${FAKE_WORKS_AFTER_WAIT:-}" ]] || touch "$FAKE_WORKED"
    jq -nc --arg n "$target" --arg p "${FAKE_WAIT_PANE:-w9:p1}" --arg s "$s" --argjson seq "$seq" \
      '{result: {agent: {name: $n, pane_id: $p, agent_status: $s, state_change_seq: $seq}}, type: "agent_info"}' ;;
  *)
    echo "{}" ;;
esac
"""


# Agents' screens as `herdr pane read --source visible --format ansi` gives
# them: Claude's and Codex's read live, AGY's from the captures in upstream
# herdrdev/herdr#6569, #4052, #2354, #3530, and #4735.
BORDER = "─" * 60
OFF, DIM, GRAY, CODEX_BG = "\x1b[0m", "\x1b[2m", "\x1b[38;2;168;168;168m", "\x1b[48;2;41;41;41m"
AGY_QUEUED = "▸ {} (alt+m to send immediately)"


def under_cursor(char):
    # A character of a focused Claude prompt with its cursor on it.
    return f"{OFF}\x1b[7m{char}{OFF}"


def claude_screen(*prompt):
    return "\r\n".join(("● on it", "", f"{OFF}\x1b[38;2;136;136;136m{'─' * 40} a1 ─{OFF}", *prompt,
                        f"{OFF}\x1b[38;2;136;136;136m{BORDER}{OFF}", f"  {GRAY}⏵⏵ auto mode on · esc to interrupt{OFF}"))


def codex_screen(first, *rest):
    rows = [f"{CODEX_BG}\x1b[1m›{OFF}{CODEX_BG} {first}{OFF}", *(f"{CODEX_BG}{line}{OFF}" for line in rest)]
    return "\r\n".join((f"{DIM}\x1b[1m›{OFF} old message", "", "• Done.", "", *rows, f"  {DIM}gpt-6 high{OFF}", "  ? for shortcuts"))


def codex_bordered_screen(*prompt):
    # As Codex 0.180.0 draws it on a terminal whose background it cannot read.
    border = f"{OFF}\x1b[38;2;128;128;128m{BORDER}{OFF}"
    return "\r\n".join(("• Done.", " ", border, *prompt, border, f"  {OFF}\x1b[38;2;246;226;183mgpt-6 default{OFF} · ~/proj",
                        f"  {OFF}\x1b[1m←{OFF} for agents · {OFF}\x1b[1m? {OFF}for shortcuts"))


def agy_screen(*prompt, above=(), footer="? for shortcuts      auto · Gemini Neon · high"):
    return "\n".join(("● Running (sleep 9) (ctrl+o to expand)", *above, BORDER, *prompt, BORDER, footer))


def fake_herdr_env(test, d):
    """The env FAKE_HERDR reads, its files in folder d. Every Claude its agent
    start runs ends with test, as does the stand-in for its panes' shell. A
    spawn waits out no late dialog, as none draws but where a test poses one."""
    env = {name: str(d / file) for name, file in (
        ("FAKE_LOG", "calls.log"), ("FAKE_CLOSED", "closed.log"), ("FAKE_WRONG", "wrong.log"),
        ("FAKE_DIALOG", "dialog"), ("FAKE_START_COUNT", "count"), ("FAKE_START_ARGV", "start.argv"),
        ("FAKE_GONE", "gone"), ("FAKE_BLOCKED", "blocked"), ("FAKE_WORKED", "worked"),
        ("FAKE_CLAUDES", "claudes"), ("FAKE_PANES", "panes"))}
    test.addCleanup(end_claudes, d / "claudes")
    shell = subprocess.Popen([shutil.which("sleep"), "600"], start_new_session=True)
    test.addCleanup(lambda: (shell.kill(), shell.wait()))
    return {**env, "FAKE_SLEEP": shutil.which("sleep"), "HERDR_SPAWN_SETTLE_READS": "1",
            "FAKE_SHELL_PID": str(shell.pid), **offline_origins(d)}


GITHUB = ("git@github.com:", "https://github.com/", "ssh://git@github.com/")


def offline_origins(d):
    """The env under which git reaches no network: each GitHub origin a fixture
    names is the repository of that path in folder d's origins, none until a
    test makes it (origin_of)."""
    return {"GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_COUNT": str(len(GITHUB)),
            **{f"GIT_CONFIG_{at}_{n}": value for n, url in enumerate(GITHUB)
               for at, value in (("KEY", f"url.{d}/origins/.insteadOf"), ("VALUE", url))}}


COMMITTER = {f"GIT_{who}_{what}": "t@t" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}


def git(folder, *args):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, **COMMITTER}).stdout.strip()


def origin_of(d, url):
    """The repository a clone in folder d reaches at GitHub origin url, its main
    one empty commit, made once."""
    path = d / "origins" / re.sub("|".join(f"^{re.escape(host)}" for host in GITHUB), "", url)
    if not path.exists():
        path.mkdir(parents=True)
        git(path, "init", "-q", "--bare", "-b", "main")
        git(path, "update-ref", "refs/heads/main",
            git(path, "commit-tree", "-m", "first", git(path, "hash-object", "-wt", "tree", "/dev/null")))
    return path


# Stand-ins for the archive run and the box lock, at their paths in a copied
# clone, as the archive's seam states them (spec/domains/disk.spec.html
# #boundary-disk-archive). A run lists its pid in ARCHIVE_RUNS, for the test to
# end, appends its one line to the archive log, and runs on, as a run of
# minutes does. --restore SESSION copies the session's transcript back from
# the archive, which mirrors the home folder, else fails naming it.
FAKE_ARCHIVE = r"""#!/usr/bin/env bash
set -eu
archive="$XDG_STATE_HOME/octo-lite/archive"
if [[ "${1:-}" == --restore ]]; then
  echo "restore $2" >>"$FAKE_LOG"
  copies=("$archive"/.claude/projects/*/"$2".jsonl)
  [[ -f "${copies[0]}" ]] ||
    { echo "octo-lite-archive: $2 is neither on the box nor in the archive" >&2; exit 1; }
  path="${copies[0]#"$archive"/}"
  mkdir -p "$HOME/${path%/*}" && cp "${copies[0]}" "$HOME/$path"
  exit
fi
echo "$$" >>"$ARCHIVE_RUNS"
echo "moved 0 sessions' transcripts and 0 lanes' notes, freeing 0 B" >>"$archive.log"
exec "$FAKE_SLEEP" 600
"""
FAKE_LOCK = r"""#!/usr/bin/env bash
echo "octo-lite-lock $*" >>"$FAKE_LOG"
shift 2
exec "$@"
"""
# A stand-in for an agent's Claude running one background Bash task, $0, as
# Claude runs one: in a shell leading a session of its own, its output to file
# $1. Once the task's end reaches it, it logs `noticed` to $2, as Claude reads
# that end as news; ended, it ends every process under it, as Claude does, a
# test in a session of its own too.
ENDING_CLAUDE = r"""
tree() { local c; for c in $(cat /proc/$1/task/*/children 2>/dev/null); do echo $c; tree $c; done; }
trap 'kill -KILL $(tree $$) 2>/dev/null; exit 0' TERM
until [ -e "$HOME/.claude/sessions/$$.json" ]; do sleep 0.05; done
setsid -w bash -c "$0; :" >"$1" 2>&1 </dev/null &
wait $!
echo noticed >>"$2"
sleep 600 & wait
"""
# A stand-in for an agent's Claude run as a foreground job of the pane's
# interactive bash, that heeds no TERM: stopped, its shell takes the terminal
# back; continued in the background, it sets its terminal's modes again, as
# Claude does on SIGCONT, which stops it again (SIGTTOU), its memory kept
# (ANN-2512). Ready once file $1 exists.
STOPPING_CLAUDE = r"""
import os, signal, sys, termios
tty = os.open("/dev/tty", os.O_RDWR)
modes = termios.tcgetattr(tty)
signal.signal(signal.SIGCONT, lambda *_: termios.tcsetattr(tty, termios.TCSANOW, modes))
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(sys.argv[1], "w").close()
while True:
    signal.pause()
"""


def by_recipe(name, command, heavy=False):
    """Command run as the test name by the every-role part's recipe, as its
    code (octo-lite.spec.html#roles-test-run), heavy under the box lock asking
    nothing, its limit 600s."""
    mkdir, run, lock = spans("#roles-test-run", "mkdir ", "setsid ", "exec octo-lite-lock ")
    if heavy:
        run = run.replace(lock.replace("octo-lite-lock [asks] ", "nice -n 19 "), lock)
    return f"{mkdir} && " + (run.replace("<name>", name).replace("<limit>", "600").replace("[asks] ", "")
                             .replace("<command>", command))


MERGE = "gh pr merge <pr> --merge --match-head-commit <head sha>"


def merge_set(checks):
    """The GitHub skill's command for a merge set to run once checks passes, as
    written (octo-lite.spec.html#gates-merge-check)."""
    text = (ROOT / "skills/octo-lite-github/SKILL.md").read_text(encoding="utf-8")
    [command] = [c for c in re.findall(r"^```sh\n(.*)\n```$", text, re.M) if f"{checks} && {MERGE}" in c]
    return command


def end_claudes(claudes):
    for pid in claudes.read_text().split() if claudes.exists() else ():
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass


class HerdrWrapperTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        bindir = d / "bin"
        bindir.mkdir()
        fake = bindir / "herdr"
        fake.write_text(FAKE_HERDR)
        fake.chmod(0o755)
        # A real codex must never run here. The stub records any call, so a
        # spawn that invokes codex itself (e.g. to start its daemon) is visible.
        self.codex_calls = d / "codex.log"
        stub = bindir / "codex"
        stub.write_text(f'#!/usr/bin/env bash\necho "$*" >>"{self.codex_calls}"\n')
        stub.chmod(0o755)
        # Nor a real claude: `claude stop JOB` logs and ends the stand-in
        # whose session record holds that jobId, removing its record, as
        # Claude stops a background session; it refuses under the env an
        # agent's background-off settings give every command it runs, as
        # Claude does.
        stub = bindir / "claude"
        stub.write_text('#!/usr/bin/env bash\necho "claude $*" >>"$FAKE_LOG"\n[[ "$1" == stop ]] || exit 0\n'
                        'if [[ -n "$CLAUDE_CODE_DISABLE_AGENT_VIEW" ]]; then\n'
                        '  echo "\'stop\' is disabled by CLAUDE_CODE_DISABLE_AGENT_VIEW." >&2; exit 1\nfi\n'
                        'for f in "$HOME"/.claude/sessions/*.json; do\n'
                        '  [[ "$(jq -r .jobId "$f")" == "$2" ]] && kill "$(jq -r .pid "$f")" && rm "$f"\n'
                        'done\nexit 0\n')
        stub.chmod(0o755)
        self.cwd = d / "worktree"
        self.cwd.mkdir()
        self.env = {
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            **fake_herdr_env(self, d),
            "HOME": str(d),
            "XDG_STATE_HOME": str(d / "state"),
        }
        # Every process the test starts carries the one log of its fake Herdr.
        self.mark = f"FAKE_LOG={self.env['FAKE_LOG']}"
        self.addCleanup(progress.end, self.mark)
        # Scratch folders go in the test home, as do those an earlier octo-lite
        # put in its cache folder, never the box's.
        self.env.pop("XDG_CACHE_HOME", None)
        self.scratch = d / ".ol"
        self.cached = d / ".cache/octo-lite/scratch"
        self.log, self.closed, self.wrong, self.dialog, self.gone_file, self.blocked_file, self.panes = (
            Path(self.env[f"FAKE_{name}"]) for name in ("LOG", "CLOSED", "WRONG", "DIALOG", "GONE", "BLOCKED", "PANES"))
        for var in HANDED:
            self.env.pop(var, None)
        # Each test runs from no pane, in a Herdr session of its own: herdr-close
        # sweeps the box's /proc by session, so in the default one it would end
        # a concurrent run's waits, or a live agent's processes, under the same
        # ids. A test of the default session unsets it (default_session).
        for var in ("HERDR_WORKSPACE_ID", "HERDR_TAB_ID", "HERDR_PANE_ID"):
            self.env.pop(var, None)
        self.env["HERDR_SESSION"] = f"test-{uuid.uuid4().hex}"
        # The test stands in for that session's Herdr server, whose socket it
        # holds and whose panes' shells it starts.
        self.env["FAKE_SESSION_LIST"] = json.dumps({"sessions": [
            self.session(self.env["HERDR_SESSION"], self.socket())]})
        # The clone spawn and say run from; archive_box copies it.
        self.root = ROOT

    def socket(self):
        # A socket as a Herdr server holds one, in no folder, whose path a
        # bind may find too long.
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(f"\0herdr-{uuid.uuid4().hex}")
        return s

    def session(self, name, sock):
        # The row Herdr lists of session name, its server holding sock.
        return {"name": name, "running": True, "socket_path": "@" + sock.getsockname()[1:].decode()}

    def default_session(self):
        # The test runs in the default Herdr session, its ids its own.
        del self.env["HERDR_SESSION"]

    def spawn(self, extra=(), cwd=None, **env):
        return self.spawn_as("claude", extra, cwd, **env)

    def spawn_codex(self, extra=(), **env):
        return self.spawn_as("codex", extra, **env)

    def spawn_as(self, runtime, extra=(), cwd=None, **env):
        return subprocess.run(
            [str(self.root / SPAWN.relative_to(ROOT)), "--workspace", "w1", "--name", "a1", "--label", "L",
             "--cwd", str(cwd or self.cwd), "--role", "r", *extra, "--", runtime],
            capture_output=True, text=True, env={**self.env, **env},
        )

    def say(self, *args, **env):
        return subprocess.run(
            [str(self.root / SAY.relative_to(ROOT)), *args], capture_output=True, text=True, env={**self.env, **env}
        )

    # --- spawn -----------------------------------------------------------

    def test_retries_while_the_new_pane_is_still_busy(self):
        self.dialog.write_text("none\n")
        r = self.spawn(FAKE_START_BUSY_COUNT="2", HERDR_SPAWN_START_RETRIES="8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.log.read_text().count("agent start"), 3)
        self.assertFalse(self.closed.exists(), "a recoverable retry must not close the tab")

    def test_a_non_busy_start_failure_closes_the_tab(self):
        r = self.spawn(FAKE_START_FAIL_OTHER="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(self.closed.exists(), "a failed spawn must not orphan its tab")

    def test_a_name_another_live_agent_holds_is_refused_and_leaves_that_agents_file(self):
        # spec/domains/herdr-transport.spec.html#transport-spawn-name: the file
        # is Codex's profile or AGY's main-agent file, named by the agent. A
        # start in the agent's own pane, as a reload's, goes through.
        held = Path(self.tmp.name) / "held"
        agents = json.dumps({"result": {"agents": [{"name": "a1", "pane_id": "w9:p1"}]}})
        for runtime, path in (("codex", ".codex/{}.config.toml"), ("agy", ".gemini/config/agents/{}.md")):
            with self.subTest(runtime=runtime):
                self.dialog.write_text("none\n")
                held.write_text("99")
                file = Path(self.env["HOME"]) / path.format(f"octo-lite-{self.env['HERDR_SESSION']}-a1")
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text("the first agent's")
                r = self.spawn_as(runtime, FAKE_AGENT_LIST=agents, FAKE_HELD=str(held))
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(file.read_text() if file.exists() else None, "the first agent's")
                self.assertRegex(r.stderr, r"\Aherdr-spawn: [^\n]*\ba1\b[^\n]*another live agent holds[^\n]*\n\Z")
                self.assertNotIn("tab create", self.calls())
                held.unlink()
                r = self.spawn_as(runtime, ("--pane", "w9:p1"), FAKE_AGENT_LIST=agents)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotEqual(file.read_text(), "the first agent's")
                self.log.unlink()

    def test_agent_not_ready_is_a_started_agent_awaiting_the_trust_keystroke(self):
        # Regression: treating agent_not_ready as fatal tore down a tab whose
        # agent had in fact started and was sitting on its trust dialog.
        self.dialog.write_text("yes\n")
        r = self.spawn(FAKE_START_NOT_READY="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.closed.exists())
        self.assertIn("name=a1", r.stdout)

    def test_never_confirms_while_no_exit_is_highlighted(self):
        # Regression: a bare Enter confirms whatever row is highlighted. When
        # that row is "No, exit" it exits the agent being spawned.
        self.dialog.write_text("no\n")
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(
            self.wrong.exists(),
            "confirmed the dialog while 'No, exit' was highlighted",
        )
        self.assertEqual(self.dialog.read_text().strip(), "none")

    def test_answers_the_codex_trust_dialog(self):
        # Codex marks the row with a different glyph and its affirmative reads
        # "1. Yes, continue", so a Claude-shaped matcher never confirms it.
        self.dialog.write_text("codexno\n")
        r = self.spawn_codex()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.wrong.exists(), "confirmed while 'No, quit' was selected")
        self.assertEqual(self.dialog.read_text().strip(), "none")

    def test_answers_the_trust_and_continue_codex_dialog(self):
        # Codex reworded its affirmative to "1. Trust and continue" beside
        # "2. Quit"; the old matcher never confirmed it and spawn failed closed.
        self.dialog.write_text("codexquit\n")
        r = self.spawn_codex()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.wrong.exists(), "confirmed while 'Quit' was selected")
        self.assertEqual(self.dialog.read_text().strip(), "none")

    def test_confirms_the_appearance_wizard(self):
        # Every option is a preference, so this one may be confirmed as it
        # stands; otherwise a first run blocks the spawn forever.
        self.dialog.write_text("theme\n")
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dialog.read_text().strip(), "none")

    def test_declines_the_auto_mode_offer_before_the_agent_counts_ready(self):
        # octo-lite #390, acceptance-brief-before-goal: on a box that never
        # dismissed it, Claude offers to teach auto mode about the box, at its
        # start or a moment after it reported a status, and a brief sent then
        # lands in the offer. The spawn declines it, never confirming a row,
        # since accepting runs a scan of the box, and returns once the pane has
        # stayed clear of it, so the brief sent next reaches the prompt.
        for drawn, env in (("automode", {}), ("none", {"FAKE_LATE_DIALOG": "automode"})):
            self.dialog.write_text(drawn + "\n")
            r = self.spawn(HERDR_SPAWN_SETTLE_READS="", **env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.dialog.read_text().strip(), "none", "the spawn returned with the offer open")
            self.assertFalse(self.wrong.exists(), "accepted the offer")
            self.assertIn("pane send-keys w1:p1 esc", self.calls())
            self.log.unlink()

    def test_an_unrecognised_dialog_reports_what_it_saw(self):
        self.dialog.write_text("stuck\n")
        r = self.spawn(HERDR_SPAWN_READY_RETRIES="2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Pane showed", r.stderr)

    def test_a_dialog_that_did_not_clear_is_reported_as_judged_and_its_tab_closed(self):
        # ANN-2356: the pane, read again after the read that judged it, may
        # show nothing or not be read at all.
        for after in ("blank", "unread"):
            with self.subTest(after=after):
                self.dialog.write_text(f"{after}\n")
                self.closed.unlink(missing_ok=True)
                self.log.unlink(missing_ok=True)
                r = self.spawn(HERDR_SPAWN_READY_RETRIES="2")
                self.assertEqual(r.returncode, 69, r.stderr)
                self.assertIn("failing closed. Pane showed:\n Quick safety check", r.stderr)
                self.assertTrue(self.closed.exists(), "a failed spawn must not orphan its tab")

    def test_fails_closed_and_cleans_up_when_the_dialog_never_clears(self):
        self.dialog.write_text("stuck\n")
        r = self.spawn(HERDR_SPAWN_READY_RETRIES="2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("failing closed", r.stderr)
        self.assertTrue(self.closed.exists())

    def test_fails_when_the_agent_never_becomes_ready_for_prompts(self):
        # Regression: the trust dialog clearing is not readiness. Returning
        # success here let callers fire a prompt into a still-booting agent,
        # which Herdr rejects as agent_prompt_stalled and the message is lost.
        self.dialog.write_text("none\n")
        r = self.spawn(FAKE_NEVER_READY="1", HERDR_SPAWN_READY_RETRIES="2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not ready for prompts", r.stderr)
        self.assertTrue(self.closed.exists())

    def start_argv(self):
        return (Path(self.env["FAKE_START_ARGV"]).read_text().split("\0"))[:-1]

    def claude_args(self):
        # What Claude starts with past its one appended system prompt file,
        # which every start, resume, and reload hands it first, and the spawn
        # removes once Claude has read it, and past the settings that turn its
        # background sessions off on every start too
        # (spec/domains/herdr-transport.spec.html#transport-in-pane,
        # acceptance-in-pane-background-off, acceptance-in-pane-rule).
        argv = self.start_argv()
        args = argv[argv.index("--") + 1:]
        self.assertEqual(args[0], "--append-system-prompt-file", args)
        self.assertFalse(Path(args[1]).exists(), "the spawn left its system prompt file")
        settings = args.index("--settings")
        self.assertEqual(json.loads(args[settings + 1]), {"env": {"CLAUDE_CODE_DISABLE_AGENT_VIEW": "1"}})
        return args[2:settings] + args[settings + 2:]

    def claude_prompt(self, pane=None):
        # What Claude read from that file at its start; given pane, the one
        # started in that pane.
        return Path(self.env["FAKE_START_ARGV"] + ".prompt" + (f".{pane}" if pane else "")).read_text()

    def part(self, name="a1"):
        # What a spawn hands agent name ahead of any operating model.
        return part_handed(self.env, name)

    def codex_profile(self, name="a1"):
        # The Codex profile a spawn writes agent name, as AGY's agent file is
        # named (transport-spawn-bare).
        return Path(self.env["HOME"]) / f".codex/octo-lite-{self.env['HERDR_SESSION']}-{name}.config.toml"

    def codex_instructions(self, name="a1"):
        # What Codex reads at the developer layer, from the profile its launch
        # line names, the user's alone to read.
        argv, profile = self.start_argv(), self.codex_profile(name)
        self.assertEqual(argv[argv.index("-p") + 1], profile.name.removesuffix(".config.toml"))
        self.assertEqual(stat.S_IMODE(profile.stat().st_mode), 0o600)
        return tomllib.loads(profile.read_text())["developer_instructions"]

    def test_codex_contract_is_developer_instructions_not_a_prompt(self):
        # Regression: a contract sent as the first prompt was worked as a task.
        self.dialog.write_text("none\n")
        agents = Path(self.env["HOME"]) / ".claude/agents"
        agents.mkdir(parents=True, exist_ok=True)
        contract = '# Role\nWrite only in your "worktree".\\ Tab\there.\n'
        (agents / "r.md").write_text(contract)
        r = self.spawn_codex()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("contract=developer-instructions", r.stdout)
        self.assertNotIn("agent prompt", self.log.read_text())
        self.assertEqual(self.codex_instructions(), self.part() + "\n" + contract)

    def test_codex_takes_the_operating_model_ahead_of_its_contract(self):
        self.dialog.write_text("none\n")
        agents = Path(self.env["HOME"]) / ".claude/agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "r.md").write_text("# Role\n")
        model = self.cwd / "AGENTS.md"
        model.write_text("# Model\n")
        r = self.spawn_codex(extra=["--operating-model", str(model)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.codex_instructions(), self.part() + "\n# Model\n\n# Role\n")

    def test_every_runtime_starts_with_the_every_role_part_given_no_model(self):
        # herdr-transport.spec.html#roles-every-role, octo-lite
        # acceptance-one-source-every-role: a box given no operating model, a
        # role with no contract found.
        self.dialog.write_text("none\n")
        for runtime in ("claude", "codex", "pi"):
            r = self.spawn_as(runtime)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("contract=" + ("loaded-by-agent-flag" if runtime == "claude" else "not-found"), r.stdout)
            argv = self.start_argv()
            if runtime == "claude":
                self.assertEqual(self.claude_args(), ["--name", "a1", "--agent", "r"])
                self.assertEqual(self.claude_prompt(), self.part())
            elif runtime == "codex":
                self.assertEqual(self.codex_instructions(), self.part() + "\n")
            else:
                self.assertEqual(argv[argv.index("--") + 1:], ["--append-system-prompt", str(PART),
                                                                "--append-system-prompt", scratch_line(self.folder("a1"))])

    def test_every_runtime_is_handed_its_scratch_folders_literal_path_for_its_file_tool(self):
        # spec/domains/disk.spec.html#acceptance-disk-scratch-file-tool,
        # scratch-folder, boundary-disk-agent: each start hands the agent the
        # literal path of the folder its tab gets as TMPDIR, on a line right
        # after the every-role part, ahead of the model and contract; a script
        # its file tool writes there, before it runs any command, is in its
        # own scratch folder, none under /tmp. pi takes the line as text.
        self.dialog.write_text("none\n")
        agents = Path(self.env["HOME"]) / ".claude/agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "r.md").write_text("# Role\n")
        model = self.model_in(self.cwd, "# Model\n")
        for runtime in ("claude", "codex", "pi"):
            with self.subTest(runtime=runtime):
                r = self.spawn_as(runtime, extra=["--operating-model", str(model)])
                self.assertEqual(r.returncode, 0, r.stderr)
                argv = self.start_argv()
                if runtime == "claude":
                    self.assertEqual(self.claude_prompt(), self.part() + "\n# Model\n")
                elif runtime == "codex":
                    self.assertEqual(self.codex_instructions(), self.part() + "\n# Model\n\n# Role\n")
                else:
                    self.assertEqual(argv[argv.index("--") + 1:],
                                     ["--append-system-prompt", str(PART),
                                      "--append-system-prompt", scratch_line(self.folder("a1")),
                                      "--append-system-prompt", str(self.folder("a1") / "operating-model.md"),
                                      "--append-system-prompt", str(agents / "r.md")])

    def test_claude_appends_the_operating_model_to_its_system_prompt(self):
        self.dialog.write_text("none\n")
        model = self.cwd / "AGENTS.md"
        model.write_text("# Model\n")
        r = self.spawn(extra=["--operating-model", str(model)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_args(), ["--name", "a1", "--agent", "r"])
        self.assertEqual(self.claude_prompt(), self.part() + "\n# Model\n")

    def test_every_runtimes_launch_line_stays_short_whatever_it_is_handed(self):
        # transport-spawn-bare: the terminal of a pane whose shell is not
        # reading cuts the launch line Herdr types into it at 4096 bytes, so a
        # part over that, from a clone holding one, the largest contract, and
        # a model as long reach the agent on a line far under it.
        clone = Path(self.tmp.name) / "clone"
        shutil.copytree(SPAWN.parent, clone / SPAWN.parent.relative_to(ROOT))
        shutil.copytree(STATE.parent, clone / STATE.parent.relative_to(ROOT))
        part = "Every role follows this rule.\n" * 200
        (clone / PART.relative_to(ROOT)).parent.mkdir(parents=True)
        (clone / PART.relative_to(ROOT)).write_text(part)
        contract = max((ROOT / "agents").glob("*.md"), key=lambda f: f.stat().st_size).read_text()
        agents = Path(self.env["HOME"]) / ".claude/agents"
        agents.mkdir(parents=True)
        (agents / "r.md").write_text(contract)
        text = "# Model\n" + "A repository's rule.\n" * 300
        model = self.model_in(self.cwd, text)
        self.dialog.write_text("none\n")
        self.root = clone
        for runtime in ("claude", "codex", "pi", "agy"):
            with self.subTest(runtime=runtime):
                r = self.spawn_as(runtime, ["--operating-model", str(model)])
                self.assertEqual(r.returncode, 0, r.stderr)
                argv = self.start_argv()
                self.assertLess(len(shlex.join([runtime, *argv[argv.index("--") + 1:]]).encode()), 2048)
        handed = part + "\n" + scratch_line(self.folder("a1")) + "\n\n" + text
        self.assertEqual(self.claude_prompt(), handed)
        self.assertEqual(tomllib.loads(self.codex_profile().read_text())["developer_instructions"],
                         handed + "\n" + contract)

    def test_a_codex_profile_goes_with_its_agent(self):
        # transport-spawn-bare: removed as AGY's file is, by a failed spawn, a
        # close of the agent's tab, and a replacement by another runtime.
        self.dialog.write_text("none\n")
        profile = self.codex_profile()
        self.assertNotEqual(self.spawn_codex(FAKE_START_FAIL_OTHER="1").returncode, 0)
        self.assertFalse(profile.exists(), "a failed spawn left its profile")
        self.assertEqual(self.spawn_codex().returncode, 0)
        self.assertTrue(profile.exists())
        space = f"w-{uuid.uuid4()}"
        agents = json.dumps({"result": {"agents": [{"name": "a1", "pane_id": f"{space}:p1", "tab_id": f"{space}:t1"}]}})
        subprocess.run([str(CLOSE), f"{space}:t1"], env={**self.env, "FAKE_AGENT_LIST": agents}, capture_output=True)
        self.assertFalse(profile.exists(), "a close left its agent's profile")
        a = self.agent_of("claude")
        self.assert_replaced(a, self.replace(a, "--", "codex"), "codex")
        profile = self.codex_profile(a.name)
        self.assertTrue(profile.exists(), "the replacement removed the new agent's profile")
        b = self.agent_of("codex")
        self.assert_replaced(b, self.replace(b, "--", "agy"), "agy")
        self.assertFalse(profile.exists(), "a replacement left the old agent's profile")
        self.assertTrue(b.file.exists(), "the replacement removed the new agent's file")

    def test_a_spawn_goes_on_without_trusting_codexs_hooks(self):
        # transport-spawn-fail: Codex 0.180.0 opens on a review of hooks it
        # does not trust. Enter takes the highlighted row at once, so none is
        # pressed until the row that trusts nothing is highlighted.
        for drawn in ("hooks1", "hooks2", "hooks3"):
            with self.subTest(drawn=drawn):
                self.dialog.write_text(drawn + "\n")
                r = self.spawn_codex()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertFalse(self.wrong.exists(), "confirmed a row other than going on without trust")
                self.assertEqual(self.dialog.read_text().strip(), "untrusted")

    def test_a_spawn_never_types_the_key_that_trusts_hooks(self):
        # transport-spawn-fail (ANN-2671): an older Codex's single-key trust,
        # and the screen Codex 0.180.0 draws behind "Review hooks".
        for drawn in ("hookskey", "hookslist"):
            with self.subTest(drawn=drawn):
                self.dialog.write_text(drawn + "\n")
                self.spawn_codex(HERDR_SPAWN_READY_RETRIES="2")
                self.assertNotRegex(self.calls(), r"(?m)^pane send-(text|keys) ")

    def test_a_hook_review_drawn_once_codex_has_loaded_is_answered_too(self):
        # Codex 0.180.0 loads for seconds, its status unknown to Herdr, before
        # it draws the review.
        r = self.spawn_codex(FAKE_LATE_DIALOG="hooks1", FAKE_LOADING="7", HERDR_SPAWN_SETTLE_READS="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.dialog.read_text().strip(), "untrusted", "the spawn returned with the review open")
        self.assertFalse(self.wrong.exists(), "confirmed a row other than going on without trust")

    def test_a_hook_review_with_no_way_on_without_trust_fails_the_spawn_naming_it(self):
        # transport-spawn-fail: a person answers it once; no key is pressed.
        self.dialog.write_text("hooksonly\n")
        r = self.spawn_codex(HERDR_SPAWN_READY_RETRIES="2")
        self.assertEqual(r.returncode, 69, r.stderr)
        self.assertIn("Codex's review of new or changed hooks", r.stderr)
        self.assertIn("Trust all and continue", r.stderr)
        self.assertNotIn("send-keys", self.calls())
        self.assertNotIn("send-text", self.calls())
        self.assertTrue(self.closed.exists())

    def test_the_operating_model_is_inherited_by_every_child(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model: a
        # lane owner started with a model, in a folder of no repository, spawns
        # a worker, which spawns a child. Each tab gets the model, handed in no
        # repository, and the caller's home in its env, so no caller passes the
        # flag.
        self.dialog.write_text("none\n")
        model = self.cwd / "AGENTS.md"
        model.write_text("# Model\n")
        r = self.spawn(extra=["--operating-model", str(model)])
        self.assertEqual(r.returncode, 0, r.stderr)
        for spawned in ("worker", "child"):
            with self.subTest(spawned=spawned):
                inherited = {var: self.tab_env(var) for var in ("HOME", *HANDED)}
                self.assertEqual(inherited, {"HOME": self.env["HOME"], "OCTO_LITE_OPERATING_MODEL": str(model.resolve()),
                                             "OCTO_LITE_OPERATING_MODEL_HANDED": f":{model.resolve()}"})
                self.log.unlink()
                r = self.spawn(**inherited)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.claude_prompt(), self.part() + "\n# Model\n")

    def box_with_onboarding(self):
        # set_operating_model, the one writer of each repository's model
        # (install.spec.html#install-operating-model), is this clone's.
        state = Path(self.env["XDG_STATE_HOME"]) / "octo-lite"
        state.mkdir(parents=True)
        onboarding = state / "onboarding.toml"
        setter = [str(ROOT / "scripts/install-octo-lite"), "--state-home", self.env["XDG_STATE_HOME"], "--operating-model"]
        onboarding.write_text(f'status = "done"\nset_operating_model = {json.dumps(setter)}\ncommit = ""\n\n'
                              '[aside]\nhost = "stub-mac"\n')
        return onboarding

    def clone(self, name, origin):
        # A clone of the repository at origin, its key derived from the origin
        # as configured (install.spec.html#install-operating-model).
        path = Path(self.tmp.name) / name
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "config", "remote.origin.url", origin], check=True)
        origin_of(Path(self.tmp.name), origin)
        return path

    # What a spawn that hands no operating model says of it, on stderr.
    NONE_HANDED = r"herdr-spawn: \S+ starts with no operating model; .*--operating-model FILE.*`.+ --operating-model FILE.*`\n"

    def main_checkout(self, text="# Old\n", **files):
        # A main checkout of o/lane whose AGENTS.md main held as text, and its
        # origin, a clone of which main_moves commits to.
        clone = self.clone("main", "git@github.com:o/lane.git")
        origin = origin_of(Path(self.tmp.name), "git@github.com:o/lane.git")
        git(clone, "fetch", "-q", str(origin), "+refs/heads/main:refs/remotes/origin/main")
        git(clone, "checkout", "-q", "-B", "main", "refs/remotes/origin/main")
        self.model_in(clone, text)
        for name, target in files.items():
            (clone / f"{name}.md").symlink_to(target)
        git(clone, "add", "-A")
        git(clone, "commit", "-qm", "model")
        git(clone, "push", "-q", str(origin), "main")
        git(clone, "update-ref", "refs/remotes/origin/main", "main")
        return clone, origin

    def main_moves(self, origin, text, commits=1):
        # Origin's main takes text as its AGENTS.md, commits commits on.
        work = Path(self.tmp.name) / "work"
        if not work.exists():
            subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True)
        for n in range(commits):
            (work / "AGENTS.md").write_text(text if n == commits - 1 else f"{n}\n")
            git(work, "commit", "-qam", f"move {n}")
        git(work, "push", "-q", "origin", "main")

    def test_an_agent_in_no_repository_starts_with_its_callers_model(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-scratch:
        # a lane owner, a box with no default, a reviewer in a scratch folder.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        lane = self.clone("lane", "git@github.com:o/lane.git")
        own = self.model_in(lane, "# Own\n")
        self.assertEqual(self.spawn(["--operating-model", str(own)], cwd=lane).returncode, 0)
        r = self.spawn(**{var: self.tab_env(var) for var in HANDED})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.claude_prompt(), self.part() + "\n# Own\n")
        self.assertEqual([self.tab_env(var) for var in HANDED], [str(own), f":{own}"])

    def test_a_spawn_that_hands_no_model_says_so_and_how_to_give_one(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-none-named:
        # in no repository, and in one never given a model; the command said
        # records one.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, rf"\A{self.NONE_HANDED}\Z")
        lane = self.clone("a lane", "git@github.com:o/lane.git")
        r = self.spawn(cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, rf"\A{self.NONE_HANDED}\Z")
        model = self.model_in(self.cwd, "# Model\n")
        command = shlex.split(re.search("`(.+)`", r.stderr)[1])
        command[command.index("FILE")] = str(model)
        self.assertEqual(subprocess.run(command, env=self.env, capture_output=True).returncode, 0)
        self.assertEqual(tomllib.loads(onboarding.read_text())["operating_models"], {"o/lane": str(model)})
        r = self.spawn(cwd=lane)
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_a_model_is_handed_as_its_repositorys_main_holds_it_now(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-current:
        # the model is a file of a main checkout behind main, named by itself
        # or through a link there; each runtime gets main's text, the file
        # stays its name, and the checkout keeps its files and commit.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        main, origin = self.main_checkout(CLAUDE="AGENTS.md")
        self.main_moves(origin, "# Now\n")
        head = git(main, "rev-parse", "HEAD")
        lane = self.clone("lane", "git@github.com:o/lane.git")
        for name in ("AGENTS.md", "CLAUDE.md"):
            for runtime in ("claude", "codex", "pi", "agy"):
                with self.subTest(name=name, runtime=runtime):
                    r = self.spawn_as(runtime, ["--operating-model", str(main / name)], cwd=lane)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertNotIn("main", r.stderr.replace(str(main), ""))
                    self.assertIn(f" operating_model={main / name}\n", r.stdout)
                    self.assertEqual(self.tab_env(HANDED[0]), str(main / name))
                    handed = "".join(self.start_argv())
                    if runtime == "claude":
                        handed = self.claude_prompt()
                    elif runtime == "codex":
                        handed = self.codex_instructions()
                    elif runtime == "pi":
                        handed = (self.folder("a1") / "operating-model.md").read_text()
                    elif runtime == "agy":
                        handed = next((Path(self.env["HOME"]) / ".gemini/config/agents").glob("*-a1.md")).read_text()
                    self.assertIn("# Now", handed)
                    self.assertNotIn("# Old", handed)
        self.assertEqual((main / "AGENTS.md").read_text(), "# Old\n")
        self.assertEqual((git(main, "status", "--porcelain"), git(main, "rev-parse", "HEAD")), ("", head))

    def test_a_model_its_clone_changed_is_handed_as_it_is(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-own-change:
        # a lane's worktree changed it, uncommitted, then committed, while main
        # moved on; once it is main's text again, nothing is said.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        main, origin = self.main_checkout()
        lane = Path(self.tmp.name) / "lane"
        git(main, "worktree", "add", "-q", "-b", "lane", str(lane))
        self.main_moves(origin, "# Now\n")
        mine = self.model_in(lane, "# Mine\n")
        for state in ("uncommitted", "committed"):
            with self.subTest(state=state):
                r = self.spawn(["--operating-model", str(mine)], cwd=lane)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.claude_prompt(), self.part() + "\n# Mine\n")
                self.assertRegex(r.stderr, rf"\A[^\n]*{re.escape(str(mine))} differs from origin's main[^\n]*\n\Z")
                git(lane, "commit", "-qam", "mine", "--allow-empty")
        mine.write_text("# Now\n")
        r = self.spawn(["--operating-model", str(mine)], cwd=lane)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.claude_prompt(), self.part() + "\n# Now\n")

    def test_a_model_main_does_not_hold_is_handed_as_it_is(self):
        # spec/domains/herdr-transport.spec.html#roles-operating-model
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        main, _ = self.main_checkout()
        lane = self.clone("lane", "git@github.com:o/lane.git")
        r = self.spawn(["--operating-model", str(self.model_in(main, "# Box's\n", "box.md"))], cwd=lane)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.claude_prompt(), self.part() + "\n# Box's\n")

    def test_a_spawn_whose_fetch_fails_says_so_and_goes_on(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-unfetched:
        # the origin is gone, then answers nothing, held open past the bound;
        # the agent, in the clone holding the model, gets main as last fetched,
        # and that clone is fetched, and named, once.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        main, origin = self.main_checkout()
        self.main_moves(origin, "# Fetched\n")
        git(main, "fetch", "-q", str(origin), "+refs/heads/main:refs/remotes/origin/main")
        self.main_moves(origin, "# Unfetched\n")
        shutil.rmtree(origin)
        silent = Path(self.tmp.name) / "silent"
        silent.write_text('#!/bin/sh\necho "$$" >>"$0.ran"\nexec sleep 600\n')
        silent.chmod(0o755)
        hung = {"GIT_ALLOW_PROTOCOL": "ssh", "GIT_SSH": str(silent), "GIT_CONFIG_COUNT": "0", "HERDR_SPAWN_FETCH_SECONDS": "1"}
        for state, env in (("gone", {}), ("silent", hung)):
            with self.subTest(state=state):
                r = self.spawn(["--operating-model", str(main / "AGENTS.md")], cwd=main, **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.claude_prompt(), self.part() + "\n# Fetched\n")
                self.assertEqual(r.stderr.count("main not fetched"), 1, r.stderr)
                self.assertIn(" lacks 1 of its origin's commits", r.stderr)
        [pid] = Path(f"{silent}.ran").read_text().split()
        self.assertFalse(alive(int(pid)), "the fetch outlived its bound")

    def test_a_spawn_in_a_main_checkout_behind_main_or_changed_names_it(self):
        # spec/domains/herdr-transport.spec.html#acceptance-spawn-stale-checkout,
        # #transport-spawn-stale: the command said gives the agent a current
        # checkout. One on another branch fetches nothing and is not named.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        main, origin = self.main_checkout()
        model = self.model_in(self.cwd, "# Model\n")
        spawn = lambda cwd=main: self.spawn(["--operating-model", str(model)], cwd=cwd)
        (main / "untracked").write_text("mine")
        r = spawn()
        self.assertEqual((r.returncode, r.stderr), (0, ""), "a current one")
        self.main_moves(origin, "# Now\n", commits=2)
        r = spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
        self.assertIn(f"{main}, on main, lacks 2 of its origin's commits, ", r.stderr)
        command = re.search("`(.+)`", r.stderr)[1]
        subprocess.run(["bash", "-c", command], check=True, capture_output=True, cwd=self.cwd,
                       env={**self.env, "PATH": f"{ROOT / 'scripts'}:{self.env['PATH']}"})
        current = Path(shlex.split(command)[-1])
        self.assertEqual((current / "AGENTS.md").read_text(), "# Now\n")
        git(main, "merge", "-q", "--ff-only", "refs/remotes/origin/main")
        (main / "AGENTS.md").write_text("# Changed\n")
        r = spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{main}, on main, lacks 0 of its origin's commits and holds uncommitted changes, ", r.stderr)
        git(main, "checkout", "-q", "-b", "other")
        shutil.rmtree(origin)
        r = spawn()
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def model_in(self, folder, text, name="AGENTS.md"):
        model = folder / name
        model.write_text(text)
        return model.resolve()

    def test_a_spawn_given_no_model_starts_with_its_repositorys(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-box:
        # a lane in a repository was once started with a model; an owner there
        # whose session started without one spawns a worker. Every clone of
        # the repository shares its entry, SSH or HTTPS, in any case.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        lane = self.clone("lane", "git@github.com:Owner/Repo.git")
        model = self.model_in(lane, "# Model\n")
        r = self.spawn(extra=["--operating-model", str(model)], cwd=lane)
        self.assertEqual(r.returncode, 0, r.stderr)
        for owner in (lane, self.clone("other-clone", "https://github.com/owner/repo")):
            self.log.unlink()
            r = self.spawn(cwd=owner)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.claude_prompt(), self.part() + "\n# Model\n")
            self.assertEqual([self.tab_env(var) for var in HANDED], [str(model), f"owner/repo:{model}"])
        state = tomllib.loads(onboarding.read_text())
        self.assertEqual(state["operating_models"], {"owner/repo": str(model)})
        self.assertNotIn("operating_model", state)
        self.assertEqual(state["aside"], {"host": "stub-mac"})

    def test_a_recorded_model_since_deleted_counts_as_none(self):
        # roles-operating-model: a lane worktree's model, kept as its
        # repository's, is deleted at teardown: every later spawn there given
        # none starts without one, names it, and none fails.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        lane = self.clone("lane", "git@github.com:owner/repo.git")
        model = self.model_in(lane, "# Model\n")
        self.assertEqual(self.spawn(extra=["--operating-model", str(model)], cwd=lane).returncode, 0)
        model.unlink()
        for runtime in ("claude", "codex"):
            self.log.unlink()
            r = self.spawn_as(runtime, cwd=lane)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(str(model), r.stderr)
            if runtime == "claude":
                self.assertEqual(self.claude_prompt(), self.part())
            self.assertNotIn("# Model", "".join(self.start_argv()))
            self.assertNotIn("OCTO_LITE_OPERATING_MODEL", self.log.read_text())
        self.assertEqual(self.spawn(extra=["--operating-model", str(model)], cwd=lane).returncode, 66,
                         "a given model that is missing still stops the spawn")

    def test_a_given_model_wins_over_its_repositorys_and_becomes_it(self):
        # spec/domains/herdr-transport.spec.html#roles-operating-model: an
        # inherited model naming no repository never stands in for the
        # repository's own, nor is kept.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        lane = self.clone("lane", "git@github.com:owner/repo.git")
        old, new, inherited = lane / "old.md", lane / "new.md", self.cwd / "inherited.md"
        for model in (old, new, inherited):
            model.write_text(f"# {model.stem}\n")
        self.assertEqual(self.spawn(cwd=lane).returncode, 0)
        self.assertEqual(self.claude_prompt(), self.part(), "a repository never given one")
        for given, env, model in ((old, None, old), (new, None, new), (None, None, new), (None, inherited, new)):
            r = self.spawn(["--operating-model", str(given)] if given else [], cwd=lane,
                           **({"OCTO_LITE_OPERATING_MODEL": str(inherited)} if env else {}))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.claude_prompt(), self.part() + "\n" + model.read_text())
        self.assertEqual(tomllib.loads(onboarding.read_text())["operating_models"], {"owner/repo": str(new.resolve())})

    def test_a_lane_started_in_another_repository_keeps_the_first_ones_model(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-repo
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        first, other = self.clone("first", "git@github.com:o/first.git"), self.clone("other", "git@github.com:o/other.git")
        models = {first: self.model_in(first, "# First\n"), other: self.model_in(other, "# Other\n")}
        for lane in (first, other):
            r = self.spawn(["--operating-model", str(models[lane])], cwd=lane)
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.spawn(cwd=first)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_prompt(), self.part() + "\n# First\n")

    def test_a_worker_starts_with_its_lanes_model_whatever_lane_its_repository_started_since(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-lane:
        # a lane in one repository started with its own file; a second lane
        # there is started with another repository's, then a third with
        # another file of its own, which becomes the repository's; the first
        # lane's owner, carrying what its tab was handed, spawns a worker
        # given none.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        first, other = self.clone("first", "git@github.com:o/first.git"), self.clone("other", "git@github.com:o/other.git")
        own = self.model_in(first, "# First\n")
        self.assertEqual(self.spawn(["--operating-model", str(own)], cwd=first).returncode, 0)
        owner = {var: self.tab_env(var) for var in HANDED}
        for since, kept in ((self.model_in(other, "# Other\n"), own), (self.model_in(first, "# Since\n", "since.md"), None)):
            with self.subTest(since=since):
                self.assertEqual(self.spawn(["--operating-model", str(since)], cwd=first).returncode, 0)
                self.assertEqual(tomllib.loads(onboarding.read_text())["operating_models"],
                                 {"o/first": str(kept or since)})
                r = self.spawn(cwd=first, **owner)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.claude_prompt(), self.part() + "\n# First\n")

    def test_a_lane_started_with_another_repositorys_file_keeps_none(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-other-file:
        # lanes in one repository started with its own file, then with another
        # repository's, or one from no clone; a lane there started with none
        # is handed the repository's own.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        nowhere = self.cwd
        self.cwd = self.clone("lane", "git@github.com:o/lane.git")
        own = self.model_in(self.cwd, "# Own\n")
        others = (self.model_in(self.clone("other", "git@github.com:o/other.git"), "# Other\n"),
                  self.model_in(nowhere, "# Nowhere\n"))
        for name, model in zip(("ann44", "ann45", "ann46"), (own, *others)):
            r = self.start("--name", name, "--operating-model", str(model))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex(r.stdout, rf" operating_model={re.escape(str(model))}\n$")
        r = self.start("--name", "ann47")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, rf" operating_model={re.escape(str(own))}\n$")

    def test_an_operators_model_never_reaches_a_lane_in_another_repository(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-operator:
        # the operator's session carries one repository's model, naming no
        # repository, as an older tab's does, or that one, or that one by the
        # name an older spawn handed it under, which hands none and names no
        # split (#roles-operating-model); a box with no default; a lane
        # started with none in a repository never given one.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        model = self.model_in(self.clone("operators", "git@github.com:o/ops.git"), "# Operator's\n")
        self.cwd = self.clone("lane", "git@github.com:o/lane.git")
        for stamp in ({}, {"OCTO_LITE_OPERATING_MODEL_HANDED": f"o/ops:{model}"},
                      {"OCTO_LITE_OPERATING_MODEL_REPO": "o/lane"}):
            with self.subTest(stamp=stamp):
                r = self.start("--name", "ann45", OCTO_LITE_OPERATING_MODEL=str(model), **stamp)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertRegex(r.stderr, rf"\A{self.NONE_HANDED}\Z")
                self.assertRegex(r.stdout, r" operating_model=none\n$")

    def test_a_shell_exported_model_never_replaces_the_one_a_spawn_handed(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-shell:
        # a lane in one repository started with its own file, then a lane
        # there with another file of its own, now the repository's, on a box
        # whose shell startup file exports another repository's into every
        # pane; the first lane's owner, its hand-over intact under the shell's
        # model, spawns a worker given none. A hand-over made in another
        # repository still hands none, under the shell's model or not.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        lane, other = self.clone("lane", "git@github.com:o/lane.git"), self.clone("other", "git@github.com:o/other.git")
        own, shells = self.model_in(lane, "# Own\n"), self.model_in(other, "# Shell's\n")
        for model in (own, self.model_in(lane, "# Since\n", "since.md")):
            self.assertEqual(self.spawn(["--operating-model", str(model)], cwd=lane).returncode, 0)
        r = self.spawn(cwd=lane, OCTO_LITE_OPERATING_MODEL=str(shells), OCTO_LITE_OPERATING_MODEL_HANDED=f"o/lane:{own}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_prompt(), self.part() + "\n# Own\n")
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
        for named in (str(shells), str(own), "install-octo-lite --check"):
            self.assertIn(named, r.stderr)
        self.cwd = self.clone("third", "git@github.com:o/third.git")
        for model in (own, shells):
            with self.subTest(model=model):
                r = self.start("--name", "ann45", OCTO_LITE_OPERATING_MODEL=str(model),
                               OCTO_LITE_OPERATING_MODEL_HANDED=f"o/lane:{own}")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertRegex(r.stdout, r" operating_model=none\n$")

    def test_a_hand_over_made_under_an_origin_holding_a_colon_reaches_its_agents(self):
        # spec/domains/herdr-transport.spec.html#roles-operating-model: a
        # repository whose key is its ssh:// origin as configured, keeping
        # another file since; its lane's owner spawns a worker there and a
        # reviewer in no repository.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        lane = self.clone("lane", "ssh://git@github.com/o/lane.git")
        own = self.model_in(lane, "# Own\n")
        self.assertEqual(self.spawn(["--operating-model", str(own)], cwd=lane).returncode, 0)
        owner = {var: self.tab_env(var) for var in HANDED}
        self.assertEqual(owner[HANDED[1]], f"ssh://git@github.com/o/lane.git:{own}")
        self.assertEqual(self.spawn(["--operating-model", str(self.model_in(lane, "# Since\n", "since.md"))], cwd=lane).returncode, 0)
        for cwd in (lane, self.cwd):
            with self.subTest(cwd=cwd):
                r = self.spawn(cwd=cwd, **owner)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                self.assertEqual(self.claude_prompt(), self.part() + "\n# Own\n")

    def test_setting_one_repositorys_model_never_changes_anothers(self):
        # Project rule spec/domains/herdr-transport.spec.html
        # #acceptance-operating-model-repo-rule: each feature that records an
        # operating model, the published setter, given --project or not, and a
        # spawn given one, records one for a repository, from that repository's
        # clone or, given --project, from the other's; a lane owner in the
        # other spawns a worker given none. A feature added that records a
        # model joins this list.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        setter = tomllib.loads(onboarding.read_text())["set_operating_model"]
        one, other = self.clone("one", "git@github.com:o/one.git"), self.clone("other", "https://github.com/o/other.git")
        own = self.model_in(other, "# Other\n")
        self.assertEqual(self.spawn(["--operating-model", str(own)], cwd=other).returncode, 0)
        set_model = lambda *args: subprocess.run([*setter, *args], capture_output=True, text=True, env=self.env)
        records = {
            "set_operating_model": (one, lambda model: set_model(str(model))),
            "set_operating_model --project": (other, lambda model: set_model(str(model), "--project", str(one))),
            "herdr-spawn": (one, lambda model: self.spawn(["--operating-model", str(model)], cwd=one)),
        }
        for feature, (clone, record) in records.items():
            with self.subTest(feature=feature):
                model = self.model_in(clone, "# One\n", f"{feature}.md")
                r = record(model)
                self.assertEqual(r.returncode, 0, r.stderr)
                r = self.spawn(cwd=other)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.claude_prompt(), self.part() + "\n# Other\n")
                self.assertEqual(tomllib.loads(onboarding.read_text())["operating_models"],
                                 {"o/other": str(own), "o/one": str(model)})

    def test_a_resumed_owner_starts_with_its_own_repositorys_model(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-resume:
        # the operator's session started with one repository's model; a parked
        # owner of a lane in another, started with that one's own, is sent a
        # message.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        operators, lane = self.clone("operators", "git@github.com:o/ops.git"), self.clone("lane", "git@github.com:o/lane.git")
        operator_model, own = self.model_in(operators, "# Operator's\n"), self.model_in(lane, "# Own\n")
        for repo, model in ((operators, operator_model), (lane, own)):
            self.assertEqual(self.spawn(["--operating-model", str(model)], cwd=repo).returncode, 0)
        self.parked_line("ann45", pane="w9:p2", cwd=str(lane))
        self.gone_file.write_text("w9:p2\nann45\n")
        r = self.say("w9:p2", "what are you waiting on?", OCTO_LITE_OPERATING_MODEL=str(operator_model))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_prompt(), self.part("ann45") + "\n# Own\n")

    def test_a_parked_owner_resumes_with_the_operating_model_its_lane_was_started_with(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-parked:
        # the lane's repository keeps model A; the owner's lane was started
        # with B, a file of another repository's clone, which its parked line
        # names; the operator sends the parked owner a message while Herdr
        # still has its pane, and again once its tab is gone.
        self.dialog.write_text("none\n")
        onboarding = self.box_with_onboarding()
        lane, other = self.clone("lane", "git@github.com:o/lane.git"), self.clone("other", "git@github.com:o/other.git")
        a, b = self.model_in(lane, "# A\n"), self.model_in(other, "# B\n")
        self.assertEqual(self.spawn(["--operating-model", str(a)], cwd=lane).returncode, 0)
        self.panes.write_text("w9:p2\n")
        for at, parked, resumed in (("2026-10-14T10:00:00Z", "w9:p2", "w9:p2"), ("2026-10-14T11:00:00Z", "w9:p3", "w1:p1")):
            with self.subTest(parked=parked):
                self.parked_line("ann45", at=at, pane=parked, cwd=str(lane), operating_model=str(b))
                self.gone_file.write_text(f"{parked}\nann45\n")
                self.log.unlink()
                r = self.say(parked, "what are you waiting on?")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, f"pane={resumed} model=default\n")
                self.assertEqual(self.claude_prompt(), self.part("ann45") + "\n# B\n")
                handed = self.exported_in(resumed) if parked == resumed else self.tab_env(HANDED[0])
                self.assertEqual(handed, str(b))
        self.assertEqual(tomllib.loads(onboarding.read_text())["operating_models"], {"o/lane": str(a)},
                         "another repository's file is kept for none")

    def test_a_lane_start_names_the_model_it_handed_its_owner(self):
        # spec/domains/herdr-transport.spec.html#acceptance-operating-model-shown:
        # a repository's lanes were once started with a model; a lane there is
        # started with none.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        self.cwd = self.clone("lane", "git@github.com:o/lane.git")
        model = self.model_in(self.cwd, "# Model\n")
        self.assertEqual(self.start("--name", "ann44", "--operating-model", str(model)).returncode, 0)
        r = self.start("--name", "ann45")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, rf"^workspace=w2 name=ann45 .* operating_model={re.escape(str(model))}\n$")
        self.cwd = Path(self.tmp.name) / "worktree"
        r = self.start("--name", "ann46")
        self.assertRegex(r.stdout, r" operating_model=none\n$", "a folder of no repository, never given one")

    def test_a_box_without_an_onboarding_file_keeps_no_model(self):
        self.dialog.write_text("none\n")
        model = self.cwd / "AGENTS.md"
        model.write_text("# Model\n")
        self.assertEqual(self.spawn(extra=["--operating-model", str(model)]).returncode, 0)
        self.assertEqual(self.spawn().returncode, 0)
        self.assertEqual(self.claude_prompt(), self.part())
        self.assertFalse((Path(self.env["XDG_STATE_HOME"]) / "octo-lite/onboarding.toml").exists())

    def test_pi_appends_the_operating_model_then_its_contract(self):
        # pi has no --agent: both files go in as appended system prompt, model first.
        self.dialog.write_text("none\n")
        agents = Path(self.env["HOME"]) / ".claude/agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "r.md").write_text("# Role\n")
        model = self.cwd / "AGENTS.md"
        model.write_text("# Model\n")
        r = self.spawn_as("pi", extra=["--operating-model", str(model)])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("contract=appended-system-prompt", r.stdout)
        argv = self.start_argv()
        self.assertEqual(argv[argv.index("--kind") + 1], "pi")
        self.assertEqual(argv[argv.index("--") + 1:],
                         ["--append-system-prompt", str(PART),
                          "--append-system-prompt", scratch_line(self.folder("a1")),
                          "--append-system-prompt", str(self.folder("a1") / "operating-model.md"),
                          "--append-system-prompt", str(agents / "r.md")])
        self.assertEqual((self.folder("a1") / "operating-model.md").read_text(), "# Model\n")

    def test_claude_starts_under_its_name_with_its_role(self):
        # spec/domains/herdr-transport.spec.html#acceptance-lane-claude-names,
        # transport-claude-name: Claude's own session list names the agent by
        # its Herdr name.
        self.dialog.write_text("none\n")
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_args(), ["--name", "a1", "--agent", "r"])

    def test_a_resumed_claude_keeps_its_name_role_and_session(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-claude-name,
        # transport-resume: a resumed agent too.
        self.dialog.write_text("none\n")
        r = self.spawn(extra=["--resume", "s-1"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_args(), ["--name", "a1", "--agent", "r", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])

    def test_a_resume_starts_claude_in_the_pane_it_was_parked_from(self):
        # spec/domains/herdr-transport.spec.html#transport-resume,
        # acceptance-pane-for-life-rule: no tab is created, so the pane keeps
        # its id; once Claude reports its status its screen shows the
        # resumed conversation, which no dialog is read from
        # (transport-spawn-fail).
        self.dialog.write_text("no\n")
        r = subprocess.run([str(SPAWN), "--pane", "w3:p7", "--name", "implementer-ann-1", "--role", "implementer",
                            "--resume", "s-1", "--", "claude"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(" pane=w3:p7 ", r.stdout)
        self.assertNotIn("tab create", self.calls())
        self.assertNotIn("send-keys", self.calls())
        argv = self.start_argv()
        self.assertEqual(argv[:6], ["agent", "start", "implementer-ann-1", "--kind", "claude", "--pane"])
        self.assertEqual(argv[6:8], ["w3:p7", "--"])
        self.assertEqual(self.claude_args(),
                         ["--name", "implementer-ann-1", "--agent", "implementer", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])

    def exported_in(self, pane, var=HANDED[0]):
        # The value of var, of what the spawn exports of what it handed, its
        # scratch folder and operating model, pane's shell holds once it has
        # run, as typed, each command the spawn ran there before the agent's
        # start there; none, "".
        calls = self.calls().splitlines()
        start = next(i for i, c in enumerate(calls)
                     if re.match(rf"agent start \S+ --kind \S+ --pane {re.escape(pane)} ", c))
        ran = [m[1] for c in calls[:start] if (m := re.fullmatch(rf"pane run {re.escape(pane)} (.*)", c))]
        env = {k: v for k, v in os.environ.items() if k not in (*HANDED, "TMPDIR", "TERM")}
        return subprocess.run(["bash", "-c", "".join(f"{c}\n" for c in ran) + f'printf %s "${{{var}-}}"'],
                              capture_output=True, text=True, env=env, check=True).stdout

    def test_a_resume_in_its_pane_exports_the_model_it_hands_into_the_panes_shell(self):
        # spec/domains/herdr-transport.spec.html#roles-operating-model: an
        # agent started in an existing pane carries the model it was handed in
        # its env, with the repository it was handed in, as one in a new tab
        # does, so the box's model check sees it and the agent's spawns
        # inherit it; handed none, none. Each resumes in a pane of its own, as
        # a pane its first resume still holds refuses a second.
        self.dialog.write_text("none\n")
        lane = self.clone("a lane", "git@github.com:o/lane.git")
        model = self.model_in(lane, "# Model\n")
        for pane, given in (("w3:p7", []), ("w3:p8", ["--operating-model", str(model)])):
            with self.subTest(given=given):
                self.log.unlink(missing_ok=True)
                r = subprocess.run([str(SPAWN), "--pane", pane, "--name", "a1", "--role", "r", "--resume", "s-1",
                                    "--cwd", str(lane), *given, "--", "claude"], capture_output=True, text=True,
                                   env=self.env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual([self.exported_in(pane, var) for var in HANDED],
                                 [str(model), f"o/lane:{model}"] if given else ["", ""])

    def test_a_resume_naming_no_role_starts_claude_with_no_agent(self):
        # transport-resume, acceptance-park-no-role: a parked line naming no
        # role resumes with none, in its pane or a new tab.
        self.dialog.write_text("none\n")
        for place in (["--pane", "w3:p7"], ["--workspace", "w1", "--label", "L"]):
            r = subprocess.run([str(SPAWN), *place, "--name", "implementer-ann-1", "--resume", "s-1", "--", "claude"],
                               capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.claude_args(), ["--name", "implementer-ann-1", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])

    def test_resume_is_claude_only_and_refused_before_any_tab(self):
        for runtime in ("codex", "pi"):
            r = self.spawn_as(runtime, extra=["--resume", "s-1"])
            self.assertEqual(r.returncode, 64, r.stderr)
            self.assertFalse(self.log.exists(), "no tab may be created")

    def test_an_inline_prompt_is_rejected_before_any_tab(self):
        # herdr agent start times out waiting for readiness with an inline prompt.
        for runtime in ("claude", "codex", "pi"):
            r = subprocess.run(
                [str(SPAWN), "--workspace", "w1", "--name", "a1", "--label", "L",
                 "--cwd", str(self.cwd), "--role", "r", "--", runtime, "do the ticket"],
                capture_output=True, text=True, env=self.env,
            )
            self.assertEqual(r.returncode, 64, r.stderr)
            self.assertIn("herdr-say", r.stderr)
            self.assertFalse(self.log.exists(), "no tab may be created")

    def test_no_operating_model_changes_nothing(self):
        self.dialog.write_text("none\n")
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_prompt(), self.part())
        self.assertNotIn("OCTO_LITE_OPERATING_MODEL", self.log.read_text())

    def test_the_callers_home_is_forwarded_to_the_tab(self):
        # A tab starts with the Herdr server's env; the caller's HOME goes with
        # it, on both runtimes.
        self.dialog.write_text("none\n")
        for runtime in ("claude", "codex", "pi"):
            r = self.spawn_as(runtime)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"--env HOME={self.env['HOME']}", self.log.read_text())
            self.log.unlink()

    def test_the_home_is_inherited_by_every_child(self):
        # A spawn from inside that tab runs with the forwarded HOME and so
        # forwards the same one again.
        self.dialog.write_text("none\n")
        home = self.cwd / "lane-home"
        home.mkdir()
        r = self.spawn(HOME=str(home))
        self.assertEqual(r.returncode, 0, r.stderr)
        exported = f"--env HOME={home}"
        log = self.log.read_text()
        self.assertIn(exported, log)
        self.log.unlink()
        forwarded = log.split("--env HOME=", 1)[1].split(" --", 1)[0]
        r = self.spawn(HOME=forwarded)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(exported, self.log.read_text())

    def test_a_missing_operating_model_stops_before_any_tab(self):
        r = self.spawn(extra=["--operating-model", str(self.cwd / "nope.md")])
        self.assertEqual(r.returncode, 66)
        self.assertFalse(self.log.exists())

    def test_codex_spawn_never_starts_a_daemon(self):
        # Regression: a thread on the shared app-server outlived its tab.
        self.dialog.write_text("none\n")
        r = self.spawn_codex()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.codex_calls.exists(), self.codex_calls.read_text()
                         if self.codex_calls.exists() else "")
        self.assertIn("--no-daemon", self.start_argv())
        self.assertIn("contract=not-found", r.stdout)

    def test_a_claude_agent_loads_its_own_contract(self):
        self.dialog.write_text("none\n")
        r = self.spawn()
        self.assertIn("contract=loaded-by-agent-flag", r.stdout)

    def test_reports_the_resolved_provider_session(self):
        self.dialog.write_text("none\n")
        r = self.spawn()
        self.assertIn("provider_session_id=sess-123", r.stdout)

    def test_a_host_that_resolves_no_session_still_spawns(self):
        # Herdr resolves a provider session on some hosts and not others. A
        # missing session is not a broken agent, so long as it reports status.
        self.dialog.write_text("none\n")
        r = self.spawn(FAKE_NO_SESSION="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("provider_session_id=herdr:a1", r.stdout)

    # --- out-of-memory score ---------------------------------------------

    def score_file(self):
        # The pane's shell's out-of-memory score adjustment.
        return Path(f"/proc/{self.env['FAKE_SHELL_PID']}/oom_score_adj")

    def protect_pane(self):
        # The pane's shell as a box that protects its Herdr server starts
        # every pane's, at -900: root sets that, as only root may lower a score.
        r = subprocess.run(["sudo", "-n", "tee", str(self.score_file())], input="-900",
                           capture_output=True, text=True)
        if r.returncode:
            self.skipTest(f"posing a protected pane needs root: {r.stderr.strip()}")

    def started_score(self):
        # The score the agent started at, its pane's shell's then.
        return Path(self.env["FAKE_START_ARGV"] + ".score").read_text().strip()

    def test_a_spawn_and_a_resume_raise_a_protected_panes_score_to_zero_before_the_agent_starts(self):
        # spec/domains/memory.spec.html#score-agent, boundary-memory-score,
        # acceptance-memory-score-agent, acceptance-memory-score-resume: a
        # spawn into a new tab and a resume into its pane raise the pane's
        # shell, which the agent and every process it starts inherit.
        self.dialog.write_text("none\n")
        resume = [str(SPAWN), "--pane", "w3:p7", "--name", "implementer-ann-1", "--resume", "s-1", "--", "claude"]
        for start in (self.spawn, lambda: subprocess.run(resume, capture_output=True, text=True, env=self.env)):
            self.protect_pane()
            r = start()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.started_score(), "0")

    def test_a_reload_raises_a_protected_panes_score_to_zero_before_the_fresh_agent_starts(self):
        # memory.spec.html#score-agent, score-old: an agent started before its
        # box had this runs unprotected from its next start in its pane.
        self.protect_pane()
        self.reloaded({})
        self.assertEqual(self.started_score(), "0")

    def test_a_pane_at_zero_or_higher_keeps_its_score(self):
        # memory.spec.html#score-agent: a score is raised, never lowered.
        self.dialog.write_text("none\n")
        self.score_file().write_text("500")
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.started_score(), "500")

    def test_a_pane_whose_shell_herdr_does_not_name_fails_the_spawn_and_closes_its_tab(self):
        # transport-spawn-fail: no agent starts protected, and no tab is left.
        r = self.spawn(FAKE_SHELL_PID="null")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("out-of-memory score", r.stderr)
        self.assertEqual(self.closed.read_text(), "CLOSED\n")
        self.assertNotIn("agent start", self.calls())

    # --- close -----------------------------------------------------------

    def tagged(self, tab, space="w-none", cwd=None, **env):
        # setsid, like a detached command child that survives its tab
        p = subprocess.Popen(["sleep", "600"], start_new_session=True, cwd=cwd,
                             env={**self.env, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": space, **env})
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def gone(self, p, state="the process survived"):
        # p ended: ending takes a moment of processor time, and one left
        # sleeping on makes none, so a stall fails it, naming state.
        progress.ended(p, state)

    def closed_line(self, out):
        # The one closed hand-off line herdr-close printed, its at checked and
        # dropped: json.loads fails on any second line.
        line = json.loads(out)
        self.assertRegex(line.pop("at"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        return line

    def test_close_ends_every_process_tagged_with_the_tab(self):
        # acceptance-lane-log-close: what it prints, appended to the lane's
        # hand-off log, is one closed line naming the tab.
        tab = f"w1:t-{uuid.uuid4()}"
        mine, other = self.tagged(tab), self.tagged(f"w1:t-{uuid.uuid4()}")
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"tab close {tab}", self.log.read_text())
        self.gone(mine, "a tab-tagged process survived herdr-close")
        self.assertEqual(mine.returncode, -signal.SIGTERM)
        self.assertIsNone(other.poll(), "killed a process from another tab")
        self.assertEqual(self.closed_line(r.stdout),
                         {"kind": "closed", "tab": tab, "close_rc": 0, "killed": 1, "removed": [], "kept": []})
        self.assertEqual(r.stderr, "", "unreadable /proc entries must be silent")

    def test_close_of_a_space_ends_every_process_started_in_it(self):
        space = f"w-{uuid.uuid4()}"
        owner, worker = self.tagged(f"{space}:t1", space), self.tagged(f"{space}:t2", space)
        other = self.tagged("w-other:t1", f"w-other-{uuid.uuid4()}")
        r = subprocess.run([str(CLOSE), space], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"workspace close {space}", self.log.read_text())
        self.assertNotIn("tab close", self.log.read_text())
        for ended in (owner, worker):
            self.gone(ended, "a space process survived herdr-close")
        self.assertIsNone(other.poll(), "killed a process from another space")
        self.assertEqual(self.closed_line(r.stdout),
                         {"kind": "closed", "space": space, "close_rc": 0, "killed": 2, "removed": [], "kept": []})

    def test_close_stops_only_processes_of_the_callers_session(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-close:
        # another session repeats the space id; the caller's is the default
        # one, which no process names.
        self.default_session()
        space, other = f"w-{uuid.uuid4()}", f"s-{uuid.uuid4()}"
        here = self.tagged(f"{space}:t1", space)
        there = self.tagged(f"{space}:t1", space, HERDR_SESSION=other)
        r = subprocess.run([str(CLOSE), space], capture_output=True, text=True, env=self.env)
        self.assertEqual(json.loads(r.stdout)["killed"], 1)
        self.gone(here, "a space process survived herdr-close")
        self.assertIsNone(there.poll(), "closed a lane of another session")
        r = subprocess.run([str(CLOSE), space], capture_output=True, text=True,
                           env={**self.env, "HERDR_SESSION": other})
        self.assertEqual(json.loads(r.stdout)["killed"], 1)
        self.gone(there, "a named session's process survived herdr-close")

    def waiting(self, target, pane="w5:p2", **env):
        # A herdr-await of caller pane `pane` on target, held on as Herdr 0.9.0
        # holds a wait on an agent whose tab closes: its tab once its Herdr
        # wait runs.
        r = self.awaits(target, HERDR_PANE_ID=pane, FAKE_WAIT_GATE=str(Path(self.tmp.name) / "never"), **env)
        self.progressing(r.tab, lambda: self.tagged_pids(r.tab, "agent wait"), "the wait never ran")
        return r.tab

    def progressing(self, of, check, state):
        # check's first true value, waited on while a process of `of`, a tab's
        # tagged ones or one process and those under it, makes progress.
        return progress.progressing(f"HERDR_TAB_ID={of}" if isinstance(of, str) else of, check, state)

    def until(self, check, state):
        # The same, while any process the test started does.
        return progress.progressing(self.mark, check, state)

    def test_close_ends_its_callers_own_waits_on_an_agent_it_closes_whole(self):
        # spec/domains/herdr-transport.spec.html#transport-close-waits,
        # acceptance-worker-closed-no-wait: a herdr-await of the caller's pane
        # on an agent in what it closes, by name or pane id, ends with its Herdr
        # wait, so no wait on that agent runs; another pane's or session's wait
        # on it is left to end as gone at its bound, one on an agent still open
        # to run.
        other = f"s-{uuid.uuid4()}"
        for close in ("tab", "space"):
            space, n = f"w-{uuid.uuid4()}", f"-{close}"
            tab = f"{space}:t1"
            agents = [("implementer-ann-1" + n, f"{space}:p1", tab, space),
                      (None, f"{space}:p2", tab, space),  # unnamed, waited on by pane id
                      ("implementer-ann-3" + n, f"{space}:p3", f"{space}:t3", space),
                      ("implementer-ann-2" + n, "w-open:p1", "w-open:t1", "w-open")]
            listed = json.dumps({"result": {"agents": [
                {"name": a, "pane_id": p, "tab_id": t, "workspace_id": w} for a, p, t, w in agents]}})
            in_tab = [self.waiting("implementer-ann-1" + n), self.waiting(f"{space}:p1"),
                      self.waiting(f"{space}:p2")]
            in_space = [self.waiting("implementer-ann-3" + n), self.waiting(f"{space}:p3")]
            kept = [self.waiting("implementer-ann-2" + n), self.waiting("w-open:p1")]
            # killed= counts only the caller's own, so these are left to end.
            self.waiting("implementer-ann-1" + n, pane="w5:p9")
            self.waiting("implementer-ann-1" + n, HERDR_SESSION=other)
            ended = in_tab if close == "tab" else in_tab + in_space
            kept += in_space if close == "tab" else []
            r = subprocess.run([str(CLOSE), tab if close == "tab" else space], capture_output=True, text=True,
                               env={**self.env, "HERDR_PANE_ID": "w5:p2", "FAKE_AGENT_LIST": listed})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["killed"], len(ended))
            for t in ended:
                self.progressing(t, lambda: not self.tagged_pids(t),
                                 f"a wait of the caller on an agent of the closed {close} survived")
            for t in kept:
                self.assertTrue(self.tagged_pids(t, "herdr-await"), "ended a wait on an agent still open")
                self.reap(t)

    def test_close_rejects_an_option_as_a_tab(self):
        for arg in ("--help", "-h"):
            r = subprocess.run([str(CLOSE), arg], capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 64, r.stdout)
            self.assertFalse(self.log.exists(), "an option reached herdr tab close")

    # --- park ------------------------------------------------------------

    def claude(self, pane, tab, space, sid, replies=(), stale=False, sidechain=None, agent="implementer",
               name=None, cmd=("sleep", "600"), stdin=None, shell=False, job=False, entrypoint=None,
               kind="interactive", **env):
        # A detached stand-in for an agent's Claude process in a pane, with
        # Claude's own session file for its pid unless sid is None, recording
        # the process start time, or another one when stale: an ended Claude's
        # record at a pid a process of the pane reuses, with the status a Claude
        # at its prompt records. replies are the timestamps of the replies in
        # its transcript; none, no transcript yet.
        # sidechain is the timestamp of a subagent's assistant record after them.
        # agent is the role the record names; None, it names none. name is
        # the session name it records; cmd and stdin, what the stand-in runs.
        # entrypoint is the one it records, "sdk-cli" for a claude -p run;
        # kind, "bg" for a background session.
        # Given shell, it runs under a stand-in for the pane's shell, which
        # leads its own session as Herdr starts it, reaps what ends under it,
        # and is what returns, its Claude's pid as .claude. Given job, that
        # shell is the pane's interactive bash in a terminal and cmd its
        # foreground job.
        if shell and not job:
            cmd = (sys.executable, "-c", "import os, signal, sys\n"
                   "signal.signal(signal.SIGCHLD, signal.SIG_IGN)\n"
                   "print(os.posix_spawnp(sys.argv[1], sys.argv[1:], os.environ, setsigdef=[signal.SIGCHLD],"
                   " file_actions=[(os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0)]), flush=True)\n"
                   "signal.pause()", *cmd)
        env = {**self.env, "HERDR_PANE_ID": pane, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": space, **env}
        if job:
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            p = subprocess.Popen(["bash", "--norc", "--noprofile", "-i"], start_new_session=True, cwd=self.cwd,
                                 stdin=slave, stdout=slave, stderr=slave, env=env)
            os.close(slave)
            os.write(master, (shlex.join(cmd) + "\n").encode())
            children = Path(f"/proc/{p.pid}/task/{p.pid}/children")
            self.progressing(p, lambda: children.read_text().split(), "the job never started")
            p.claude = int(children.read_text().split()[0])
        else:
            p = subprocess.Popen(list(cmd), start_new_session=True, stdin=stdin, cwd=self.cwd,
                                 stdout=subprocess.PIPE if shell else None, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        pid = p.pid
        if shell:
            if not job:
                p.claude = int(p.stdout.readline())
                p.stdout.close()
            pid = p.claude
            self.addCleanup(lambda: self.running(pid) and os.kill(pid, signal.SIGKILL))
        if sid:
            home = Path(self.env["HOME"])
            sessions = home / ".claude/sessions"
            sessions.mkdir(parents=True, exist_ok=True)
            start = int(Path(f"/proc/{pid}/stat").read_text().split()[21]) + stale
            (sessions / f"{pid}.json").write_text(json.dumps({
                "pid": pid, "sessionId": sid, "cwd": str(self.cwd), "procStart": str(start), "status": "idle",
                "kind": kind,
                **({"agent": agent} if agent else {}), **({"name": name} if name else {}),
                **({"entrypoint": entrypoint} if entrypoint else {})}))
            if replies:
                project = home / ".claude/projects" / f"-p-{sid}"
                project.mkdir(parents=True, exist_ok=True)
                (project / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for at in replies for r in (
                    {"type": "user", "isSidechain": False, "timestamp": at},
                    {"type": "assistant", "isSidechain": False, "timestamp": at})) + "".join(
                    json.dumps({"type": "assistant", "isSidechain": True, "timestamp": sidechain}) + "\n"
                    for _ in [sidechain] if sidechain))
        return p

    def running(self, pid):
        # True while process pid runs: a zombie has exited.
        try:
            return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False

    def ended(self, pid, state="the parked agent's Claude survived"):
        self.progressing(pid, lambda: not self.running(pid), state)

    def park(self, status="idle", session=True, name="implementer-ann-1", twin=None, replies=(), beside=(),
             agent="implementer", space=None, cmd=("sleep", "600"), job=False, ready=lambda: True, hold=0, **env):
        # The idle agent name in pane p1 of space, its Claude running cmd under
        # the pane's shell, a job of its interactive bash given job, is parked
        # once ready() holds. twin names another
        # Herdr session holding an agent under the same ids, under a shell of
        # its own, which Herdr in that session reports; beside holds (session
        # id, claude kwargs) of more Claude records in the pane. Herdr finds
        # the agent hold reads more once its Claude has exited.
        space = space or f"w-{uuid.uuid4()}"
        tab, pane = f"{space}:t1", f"{space}:p1"
        for sid, kw in beside:
            self.claude(pane, tab, space, sid, **kw)
        p = self.claude(pane, tab, space, "s-1" if session else None, replies, agent=agent, cmd=cmd, shell=True,
                        job=job)
        shell = p
        if twin:
            self.twin = self.claude(pane, tab, space, "s-twin", shell=True, HERDR_SESSION=twin)
            shell = self.twin if env.get("HERDR_SESSION") == twin else p
        self.until(ready, "the agent never got going")
        agent = {"result": {"agent": {"name": name, "pane_id": pane, "tab_id": tab,
                                      "workspace_id": space, "agent_status": status}}}
        r = subprocess.run([str(CLOSE), "--park", pane], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_GET": json.dumps(agent),
                                "FAKE_SHELL_PID": str(shell.pid), **self.herdr_of(shell.claude, hold), **env})
        return p, r, pane, tab, space

    def herdr_of(self, claude, hold=0):
        # Herdr's agent while Claude pid claude runs and hold reads more.
        return {"FAKE_AGENT_CLAUDE": str(claude), "FAKE_HOLD": str(hold),
                "FAKE_HELD": str(Path(self.tmp.name) / f"held-{claude}")}

    def calls(self):
        return self.log.read_text() if self.log.exists() else ""

    def test_parking_keeps_the_pane_and_prints_only_its_parked_line(self):
        # acceptance-park-owner, acceptance-pane-for-life-rule,
        # spec/domains/herdr-transport.spec.html#transport-park,
        # transport-close-line: a worker and a lane owner alone in its space,
        # idle or, as Herdr 0.9.0 reports one at its prompt, done; their Claude
        # ends, nothing closes, the pane's shell stays at its prompt, and the
        # one line on either stream is the parked line, naming the operating
        # model the agent's running record does: the owner's, the worker with
        # no record none (octo-lite.spec.html#handoff-kind-parked).
        model = self.model_in(self.cwd, "# Model\n")
        for name, agent, status, handed in (("implementer-ann-1", "implementer", "idle", None),
                                            ("ann45", "orchestrator", "done", model)):
            space = f"w-{uuid.uuid4()}"
            if handed:
                self.record(f"{space}:p1", name, agent, "s-1", model=handed)
            p, r, pane, tab, space = self.park(name=name, agent=agent, status=status, space=space)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertNotRegex(self.calls(), r"(tab|workspace) close", "the park closed its tab or space")
            self.ended(p.claude)
            self.assertIsNone(p.poll(), "the park ended the pane's shell")
            line = json.loads(r.stdout)
            self.assertRegex(line.pop("at"), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            self.assertEqual(line, {"kind": "parked", "pane": pane, "name": name, "role": agent,
                                    "cwd": str(self.cwd), "session": "s-1",
                                    **({"operating_model": str(handed)} if handed else {})})

    def test_parking_ends_what_the_agent_ran_in_its_terminal_and_keeps_its_shell_and_server(self):
        # acceptance-park-owner-free, acceptance-park-prototype,
        # acceptance-disk-park-server, transport-park, park-own: the owner's
        # Claude, a task it runs, and its own wait, run as Claude runs one
        # once its session record is there, end; its shell and the prototype
        # it started apart from its terminal, as the every-role part starts a
        # server, run on,
        # and the lane worktree that server works in keeps its packages.
        tree = self.cwd = self.lane(self.checkout())
        before = self.tree(tree)
        space = f"w-{uuid.uuid4()}"
        tab, pane = f"{space}:t1", f"{space}:p1"
        server = subprocess.Popen(["sleep", "600"], cwd=tree / "web", start_new_session=True, env={
            **self.env, "HERDR_PANE_ID": pane, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": space})
        self.addCleanup(lambda: (server.kill(), server.wait()))
        self.env["FAKE_WAIT_GATE"] = str(Path(self.tmp.name) / "never")
        stand_in = ('until [ -e "$HOME/.claude/sessions/$$.json" ]; do sleep 0.05; done; '
                    '"$0" implementer-ann-9 & sleep 600 & wait')
        p, r, *_ = self.park(name="ann45", agent="orchestrator", space=space, cmd=("bash", "-c", stand_in, str(AWAIT)),
                             ready=lambda: self.tagged_pids(tab, "agent wait implementer-ann-9"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.progressing(tab, lambda: sorted(self.tagged_pids(tab)) == sorted([p.pid, server.pid]),
                         lambda: f"left running: {self.tagged_pids(tab)}, shell {p.pid}, server {server.pid}")
        self.assertEqual(self.tree(tree), before)

    def test_park_takes_the_role_its_spawn_name_carries_when_the_record_names_none(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-role-from-name:
        # a worker's spawn name is <role>-<ticket>.
        p, r, *_ = self.park(name="code-reviewer-ann-7", agent=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["role"], "code-reviewer")

    def test_park_drops_the_number_a_numbered_spawn_name_carries(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-role-numbered,
        # transport-spawn-name: one of several workers of a role on one issue
        # is <role><n>-<ticket>; its role is the role with the number dropped.
        for name, role in (("scientist1-ann-64", "scientist"), ("scientist12-ann-64", "scientist"),
                           ("code-reviewer2-ann-7", "code-reviewer")):
            p, r, *_ = self.park(name=name, agent=None)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["role"], role, name)

    def test_park_takes_no_role_from_a_name_not_of_spawn_form(self):
        # spec/domains/herdr-transport.spec.html#transport-spawn-name: a name
        # not <role>-<ticket> carries no role.
        p, r, *_ = self.park(name="ann45", agent=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(json.loads(r.stdout)["role"])

    def test_parking_ends_its_callers_own_waits_on_the_parked_agent(self):
        # spec/domains/herdr-transport.spec.html#transport-close-waits: parking
        # included. Herdr finds no agent once its Claude has exited.
        mine, other = self.waiting("implementer-ann-1"), self.waiting("implementer-ann-1", pane="w5:p9")
        still = self.waiting("implementer-ann-2")
        p, r, pane, *_ = self.park(name="implementer-ann-1", HERDR_PANE_ID="w5:p2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone_file.write_text(f"implementer-ann-1\n{pane}\n")
        self.progressing(mine, lambda: not self.tagged_pids(mine), "the parker's wait on the parked agent survived")
        self.assertEqual(self.woken(other, pane="w5:p9"), "herdr-await: implementer-ann-1 stop=gone (agent_not_found)",
                         "ended another pane's wait")
        self.assertIsNone(self.delivered("w5:p2"), "the parker's own park woke it")
        self.assertTrue(self.tagged_pids(still, "herdr-await"), "ended a wait on an agent still open")

    def test_park_refuses_a_working_blocked_or_codex_agent(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-refuse: nothing
        # ended, the agent keeps running.
        for kw, code in (({"status": "working"}, 75), ({"status": "blocked"}, 75),
                         ({"session": False}, 65)):
            p, r, *_ = self.park(**kw)
            self.assertEqual(r.returncode, code, r.stderr)
            self.assertEqual(r.stdout, "")
            self.assertNotIn("close", self.calls())
            self.assertTrue(self.running(p.claude), "a refused park stopped the agent")

    def test_park_names_the_conversation_of_its_own_sessions_agent(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-park:
        # another session repeats the pane id.
        other = f"s-{uuid.uuid4()}"
        for caller, sid in (({}, "s-1"), ({"HERDR_SESSION": other}, "s-twin")):
            p, r, *_ = self.park(twin=other, **caller)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["session"], sid)
            mine, theirs = (p, self.twin) if not caller else (self.twin, p)
            self.ended(mine.claude)
            self.assertTrue(self.running(theirs.claude), "parking stopped another session's agent")

    def test_park_never_reads_a_record_left_at_a_reused_pid(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-stale-record:
        # the ended Claude's record holds the pane's newest reply, but its pid
        # now runs another process of the pane.
        p, r, *_ = self.park(replies=["2026-10-21T09:00:00.000Z"],
                             beside=[("s-ended", {"stale": True, "replies": ["2026-10-21T10:00:00.000Z"]})])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["session"], "s-1")

    def test_park_names_the_conversation_held_in_the_pane(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-claimed-spare:
        # beside the idle worker's Claude, a background session that carries
        # its pane id and answered after it, as one a Claude in that pane left
        # running before background sessions were off: the park names the
        # worker's own conversation, the one its resume by name answers from.
        # transport-claude-session: of the records that count, the one holding
        # the latest reply is the pane's, whichever started first; a
        # subagent's (sidechain) is none.
        for kind, mine, sid in (("bg", "2026-10-21T08:00:00.000Z", "s-1"),
                                ("interactive", "2026-10-21T09:00:00.000Z", "s-1"),
                                ("interactive", "2026-10-21T07:00:00.000Z", "s-beside")):
            p, r, *_ = self.park(replies=[mine], beside=[("s-beside", {
                "replies": ["2026-10-21T08:30:00.000Z"], "sidechain": "2026-10-21T11:00:00.000Z", "kind": kind})])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["session"], sid, kind)

    def stopping_claude(self):
        # The command of a Claude as STOPPING_CLAUDE stands in for one, and
        # the check that it is ready.
        script, ready = self.file("claude.py"), self.file("claude.ready")
        script.write_text(STOPPING_CLAUDE)
        return (sys.executable, str(script), str(ready)), ready.exists

    def test_park_ends_a_claude_whose_shell_took_its_terminal_back(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-claude-ended,
        # transport-park: a Claude run as a foreground job of the pane's
        # interactive bash, one Herdr restores after a reboot among them.
        # Stopped, it gives bash the terminal back; continued in the
        # background, its touch of the terminal stops it again, its TERM
        # unheeded, so it kept its memory while Herdr listed no agent, and a
        # resume would start a copy beside it (ANN-2512). The park ends it
        # all the same, the pane's shell kept.
        cmd, ready = self.stopping_claude()
        p, r, pane, *_ = self.park(cmd=cmd, job=True, ready=ready)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.ended(p.claude, "the parked agent's Claude survived, stopped")
        self.assertIsNone(p.poll(), "the park ended the pane's shell")
        self.assertEqual(json.loads(r.stdout)["kind"], "parked")

    def test_park_fails_naming_the_pane_when_its_claude_outlives_its_kill(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-claude-survives:
        # the induced failure is a ps on the PATH reporting the agent's Claude
        # stopped once it has gone, as no process can be made to outlive a
        # kill. The park fails naming the pane, with no parked line to
        # append, so no resume starts a copy beside a Claude holding its memory.
        bindir = self.file("unkillable")
        bindir.mkdir()
        (bindir / "ps").write_text('#!/usr/bin/env bash\n'
                                   '[[ " $* " == *" $FAKE_AGENT_CLAUDE "* && ! -e /proc/$FAKE_AGENT_CLAUDE ]] || '
                                   f'exec {shutil.which("ps")} "$@"\necho T\n')
        (bindir / "ps").chmod(0o755)
        p, r, pane, *_ = self.park(PATH=f"{bindir}:{self.env['PATH']}")
        self.assertNotEqual(r.returncode, 0, "the park passed with its Claude alive")
        self.assertIn(pane, r.stderr)
        self.assertEqual(r.stdout, "", "the park printed a parked line with its Claude alive")

    # --- replace -----------------------------------------------------------

    def agent_of(self, runtime, name="ann45", role="orchestrator", model=None, stopped=False, record=True, runs=""):
        # Agent name on runtime in a pane of its own, working in self.cwd,
        # with a process it runs of its own, under the pane's shell, and the
        # test runs, by_recipe("suite", until_end("suite")), when given; with
        # its running record, and AGY's agent file, unless not record. Stopped,
        # it is a foreground job of the pane's interactive bash that a TSTP
        # stopped, as Herdr then lists it no more.
        space = f"w-{uuid.uuid4()}"
        tab, pane = f"{space}:t1", f"{space}:p1"
        binary = self.file("bin") / f"{runtime}-agent/{runtime}"
        binary.parent.mkdir(exist_ok=True)
        if not binary.exists():
            binary.symlink_to(shutil.which("bash"))
        p = self.claude(pane, tab, space, "s-1" if runtime == "claude" else None, agent=role, shell=True, job=stopped,
                        stdin=subprocess.DEVNULL, cmd=(str(binary), "-c", f"{runs and runs + ' & '}sleep 600; :"))
        self.until(self.file("suite.ran").exists if runs else lambda: len(self.tagged_pids(tab)) == 3,
                   "the agent never got going")
        if stopped:
            os.killpg(p.claude, signal.SIGTSTP)
            self.until(lambda: self.stat(p.claude)[0] == "T", "the agent never stopped")
        if record:
            self.record(pane, name, role, "s-1", model=model)
        a = types.SimpleNamespace(p=p, tab=tab, pane=pane, name=name, runtime=runtime)
        a.file = Path(self.env["HOME"]) / f".gemini/config/agents/octo-lite-{self.env['HERDR_SESSION']}-{name}.md"
        if runtime == "agy":
            a.file.parent.mkdir(parents=True, exist_ok=True)
            a.file.write_text("old")
        self.dialog.write_text("none\n")
        return a

    def replace(self, a, *argv, status="idle", **env):
        agent = {"name": a.name, "pane_id": a.pane, "agent": a.runtime, "agent_status": status, "cwd": str(self.cwd)}
        self.log.unlink(missing_ok=True)
        return subprocess.run([str(CLOSE), "--replace", a.pane, *argv], capture_output=True, text=True, env={
            **self.env, "FAKE_AGENT_GET": json.dumps({"result": {"agent": agent}}),
            "FAKE_PANE_LIST": json.dumps({"result": {"panes": [agent]}}), "FAKE_SHELL_PID": str(a.p.pid),
            **self.herdr_of(a.p.claude), **env})

    def owned(self, a, runtime=""):
        # The lane record whose owner a is.
        lanes = self.session_dir() / "lanes"
        lanes.mkdir(parents=True, exist_ok=True)
        (lanes / f"{a.name}.toml").write_text(f'owner = "{a.pane}"\n{runtime}issue = "ANN-45"\npr = 7\n')
        return lanes / f"{a.name}.toml"

    def assert_replaced(self, a, r, runtime):
        # The old agent and all it ran are gone, the pane's shell stays, and
        # the new one started in the pane under the old name.
        self.assertEqual(r.returncode, 0, r.stderr)
        self.progressing(a.tab, lambda: self.tagged_pids(a.tab) == [a.p.pid], lambda: f"left: {self.tagged_pids(a.tab)}")
        self.assertRegex(self.calls(), rf"(?m)^agent start {a.name} --kind {runtime} --pane {a.pane} ")
        self.assertNotRegex(self.calls(), r"(tab|workspace) close")
        self.assertIn(f"name={a.name} role=orchestrator tab= pane={a.pane} cwd={self.cwd.resolve()} ", r.stdout)

    def test_replace_moves_a_claude_owner_to_agy_keeping_its_worktree_and_lane_record(self):
        # acceptance-replace, acceptance-replace-worktree, transport-replace:
        # uncommitted work and ignored packages included, under the operating
        # model its record names, never its caller's.
        tree = self.cwd = self.lane(self.checkout())
        before = self.tree(tree)
        model, callers = self.model_in(self.cwd.parent, "# Its\n", "its.md"), self.model_in(self.cwd.parent, "# My\n", "my.md")
        a = self.agent_of("claude", model=model)
        lane = self.owned(a)
        r = self.replace(a, "--", "agy", **dict(zip(HANDED, (str(callers), f":{callers}"))))
        self.assert_replaced(a, r, "agy")
        self.assertEqual(self.tree(tree), before)
        self.assertIn(f"operating_model={model}", r.stdout)
        self.assertEqual(self.records()[a.pane]["kind"], "agy")
        self.assertEqual(tomllib.loads(lane.read_text()),
                         {"owner": a.pane, "issue": "ANN-45", "pr": 7, "runtime": "agy"})

    def test_replace_keeps_a_model_handed_under_an_origin_holding_a_colon(self):
        # transport-replace: an agent with no record, its model the one its
        # process was handed in a repository of an ssh:// origin.
        model = self.model_in(self.cwd, "# Its\n")
        self.env.update(zip(HANDED, (str(model), f"ssh://git@github.com/o/lane.git:{model}")))
        a = self.agent_of("claude", record=False)
        for var in HANDED:
            del self.env[var]
        r = self.replace(a, "--name", a.name, "--role", "orchestrator", "--", "agy")
        self.assert_replaced(a, r, "agy")
        self.assertIn(f"operating_model={model}", r.stdout)

    def test_replace_moves_an_agy_owner_to_claude_and_drops_its_agent_file(self):
        a = self.agent_of("agy")
        lane = self.owned(a, 'runtime = "agy"\n')
        self.assert_replaced(a, self.replace(a, "--", "claude"), "claude")
        self.assertFalse(a.file.exists())
        self.assertEqual((self.records()[a.pane].get("kind"), self.records()[a.pane]["session"]), (None, "s-new"))
        self.assertEqual(tomllib.loads(lane.read_text()),
                         {"owner": a.pane, "runtime": "claude", "issue": "ANN-45", "pr": 7})

    def test_replace_by_a_runtime_kept_no_record_of_drops_the_old_record(self):
        a = self.agent_of("claude")
        self.assert_replaced(a, self.replace(a, "--", "codex"), "codex")
        self.assertEqual(self.records(), {})

    def test_replace_starts_the_same_runtime_on_another_model(self):
        # acceptance-replace-model.
        a = self.agent_of("agy")
        self.assert_replaced(a, self.replace(a, "--agy-model", "gemini-4-hydrogen-high", "--", "agy"), "agy")
        argv = self.start_argv()
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-hydrogen-high")
        self.assertNotEqual(a.file.read_text(), "old")

    def test_replace_ends_a_stopped_agent_and_all_it_ran(self):
        # acceptance-replace-down: Herdr lists it no more; a Codex, which
        # herdr-spawn keeps no record of, goes by its lane's record.
        for runtime, record, to in (("claude", True, "agy"), ("agy", True, "claude"), ("codex", False, "claude")):
            with self.subTest(runtime):
                a = self.agent_of(runtime, stopped=True, record=record)
                self.owned(a)
                self.assert_replaced(a, self.replace(a, "--", to), to)

    def test_replace_refuses_with_nothing_ended(self):
        # acceptance-replace-working, transport-replace: a working agent, the
        # caller's own pane, and one Herdr is too loaded to report.
        busy = '{"error":{"code":"server_unavailable","message":"server unavailable"}}'
        a = self.agent_of("claude")
        for code, said, env in ((75, "is working", {"status": "working"}), (65, "own pane", {"HERDR_PANE_ID": a.pane}),
                                (1, "server_unavailable", {"FAKE_AGENT_GET_ERROR": busy})):
            r = self.replace(a, "--", "agy", **env)
            self.assertEqual(r.returncode, code, r.stderr)
            self.assertIn(said, r.stderr)
            self.assertEqual(len(self.tagged_pids(a.tab)), 3, "a refused replacement ended something")
            self.assertNotEqual(self.stat(a.p.claude)[0], "T")
            self.assertNotIn("agent start", self.calls())
        self.assertIn(a.pane, self.records())

    def test_replace_refuses_a_name_herdr_would_not_take_with_nothing_ended(self):
        # transport-replace: not a name of Herdr's form, or another agent's.
        a = self.agent_of("claude")
        others = json.dumps({"result": {"agents": [{"name": "ann46", "pane_id": "w9:p9"}]}})
        for name in ("Lane 45", "ann46"):
            r = self.replace(a, "--name", name, "--", "agy", FAKE_AGENT_LIST=others)
            self.assertEqual(r.returncode, 65, r.stderr)
            self.assertIn(f"no agent named {name} in {a.pane}", r.stderr)
            self.assertEqual(len(self.tagged_pids(a.tab)), 3, "a refused replacement ended something")
            self.assertNotIn("agent start", self.calls())

    def test_replace_of_a_pane_with_no_agent_on_record_needs_one_named(self):
        a = types.SimpleNamespace(p=self.tagged("w7:t1", "w7"), tab="w7:t1", pane="w7:p1", name="ann45", runtime="agy")
        a.p.claude = a.p.pid
        self.dialog.write_text("none\n")
        self.gone_file.write_text("w7:p1\n")
        r = self.replace(a, "--", "agy")
        self.assertEqual(r.returncode, 65, r.stderr)
        self.assertNotIn("agent start", self.calls())
        r = self.replace(a, "--name", "ann45", "--role", "orchestrator", "--cwd", str(self.cwd), "--", "agy")
        self.assert_replaced(a, r, "agy")

    def test_replace_whose_start_fails_keeps_the_record_so_it_runs_again(self):
        a = self.agent_of("claude")
        lane, before = self.owned(a), self.records()
        r = self.replace(a, "--", "agy", FAKE_START_FAIL_OTHER="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(a.pane, r.stderr)
        self.assertEqual(self.records(), before)
        self.assertNotIn("runtime", lane.read_text())
        self.assertIsNone(a.p.poll(), "the failed replacement ended the pane's shell")
        self.gone_file.write_text(f"{a.pane}\n")
        self.assert_replaced(a, self.replace(a, "--", "agy"), "agy")

    def test_replace_ends_an_agent_that_starts_but_never_gets_ready_so_it_runs_again(self):
        # transport-replace: the pane is left at its shell prompt, the old
        # agent's recorded test running on, the records as they were.
        tree = self.cwd = self.lane(self.checkout())
        self.addCleanup(self.file("suite.end").touch)
        a = self.agent_of("agy", runs=by_recipe("suite", f'sh -c "{self.until_end("suite")}"'))
        test = int((Path(self.git(tree, "rev-parse", "--absolute-git-dir").strip()) / "pids/suite").read_text())
        self.addCleanup(lambda: alive(test) and os.killpg(test, signal.SIGKILL))
        lane, before = self.owned(a, 'runtime = "agy"\n'), self.records()
        r = self.replace(a, "--", "claude", FAKE_CLAUDE_BOOT="99", HERDR_SPAWN_READY_RETRIES="1")
        self.assertEqual(r.returncode, 69, r.stderr)
        self.assertIn(a.pane, r.stderr)
        (new,) = map(int, Path(self.env["FAKE_CLAUDES"]).read_text().split())
        self.assertFalse(self.running(new), "the agent that never got ready runs on in the pane")
        self.assertIsNone(a.p.poll(), "the failed replacement ended the pane's shell")
        self.assertFalse(self.running(a.p.claude))
        self.assertTrue(alive(test), "the failed replacement ended a recorded test")
        self.assertEqual(self.records(), before)
        self.assertEqual(tomllib.loads(lane.read_text())["runtime"], "agy")
        self.file("suite.end").touch()
        self.gone_file.write_text(f"{a.pane}\n{a.name}\n")
        self.assert_replaced(a, self.replace(a, "--", "claude"), "claude")

    def stat(self, pid):
        # Process pid's /proc stat from its state on: state, ppid, pgrp,
        # session, tty_nr, tpgid, and on.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()

    def stopped(self, pane):
        # A Claude in pane stopped after its pane's shell took the terminal
        # back, as a park before ANN-2512 left one (STOP, TERM, CONT, no
        # KILL): the shell, its Claude's pid as .claude.
        cmd, ready = self.stopping_claude()
        space = pane.split(":")[0]
        p = self.claude(pane, f"{space}:t1", space, "s-1", cmd=cmd, shell=True, job=True)
        self.until(ready, "the Claude never got going")
        os.kill(p.claude, signal.SIGSTOP)
        self.until(lambda: self.stat(p.pid)[5] == self.stat(p.pid)[2], "its shell never took the terminal back")
        os.kill(p.claude, signal.SIGCONT)
        self.until(lambda: self.stat(p.claude)[0] == "T", "it never stopped again")
        return p

    def test_a_send_to_a_worker_whose_claude_is_stopped_fails_naming_it_and_starts_none(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-stopped,
        # transport-wake-parked, transport-resume (octo-lite #491): Herdr
        # reports the worker not ready, then finds no agent for it while a
        # parked line names it, so its resume would start a second Claude
        # beside the stopped one. Each send fails, never as a rate limit or a
        # retry, naming the worker, its pane, its Claude's process, that it is
        # stopped, and what ends it; no Claude starts. A pane holding a
        # running Claude is refused too.
        pane = f"w-{uuid.uuid4()}:p1"
        p = self.stopped(pane)
        held = f"Claude {p.claude}, stopped (kill -KILL {p.claude} ends it)"
        agent = {"result": {"agent": {"name": "implementer-ann-1", "pane_id": pane, "agent_status": "idle"}}}
        r = self.say("implementer-ann-1", "hi", FAKE_PROMPT_NOT_READY="1", FAKE_AGENT_GET=json.dumps(agent))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1], f"herdr-say: implementer-ann-1: not ready; {pane} holds {held}; not sent")
        self.parked_line("ann45", pane=pane, name="implementer-ann-1", role="implementer")
        self.gone_file.write_text(f"{pane}\nimplementer-ann-1\n")
        self.panes.write_text(f"{pane}\n")
        r = self.say("implementer-ann-1", "hi")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-2:], [f"herdr-spawn: {pane} still holds {held}; not started",
                                                      "herdr-say: implementer-ann-1: its resume failed; not sent"])
        self.assertNotIn("agent start", self.calls(), "a second Claude started beside the stopped one")
        self.assertEqual(self.stat(p.claude)[0], "T")
        running = f"w-{uuid.uuid4()}:p1"
        q = self.claude(running, "w-r:t1", "w-r", "s-2")
        r = subprocess.run([str(SPAWN), "--pane", running, "--name", "implementer-ann-2", "--resume", "s-2", "--", "claude"],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stderr), (1, f"herdr-spawn: {running} still holds Claude {q.pid}, running; not started\n"))
        self.assertNotIn("agent start", self.calls())

    # --- a park's kept tests ----------------------------------------------

    def box(self):
        # This checkout's box lock on the PATH, on a box of 4 CPUs, 62 GB of
        # its 64 GB free, as tests/test_box_lock.py fakes one.
        d = Path(self.tmp.name)
        (d / "box.py").write_text(BOX)
        (d / "meminfo").write_text(f"MemTotal: {64 * 10**9 // 1024} kB\nMemFree: 1024 kB\n"
                                   f"MemAvailable: {62 * 10**9 // 1024} kB\n")
        lock = d / "bin/octo-lite-lock"
        lock.write_text(f'#!/bin/sh\nexec {shlex.join([sys.executable, "-B", str(d / "box.py"), str(LOCK), "4", str(d / "meminfo")])} "$@"\n')
        lock.chmod(0o755)
        self.env.pop("BOX_HEAVY_CORES", None)  # no outer job here

    def file(self, name):
        # File name in the test's folder.
        return Path(self.tmp.name) / name

    def text(self, name):
        # The text of file name in the test's folder, empty while there is none.
        return self.file(name).read_text() if self.file(name).exists() else ""

    def until_end(self, name):
        # A command that marks name.ran, runs until the test makes name.end,
        # then marks name.finished.
        ran, end, finished = (self.file(f"{name}.{mark}") for mark in ("ran", "end", "finished"))
        return f"touch {ran}; until [ -e {end} ]; do sleep 0.05; done; touch {finished}"

    def job(self, name):
        # A heavy job of the box's 4 CPUs, run apart from any agent, its output
        # in name.out, until the test ends it (until_end), else stopped as
        # the test ends.
        with open(self.file(f"{name}.out"), "w") as out:
            p = subprocess.Popen(["octo-lite-lock", "sh", "-c", self.until_end(name)], cwd=self.tmp.name,
                                 env=self.env, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
        self.addCleanup(lambda: (p.terminate(), progress.ended(p, f"job {name} outlived its stop")))

    def hold(self):
        # The box held whole by a job of all its CPUs.
        self.job("hold")
        self.until(self.file("hold.ran").exists, "the job holding the box never ran")

    def behind(self, later):
        # Once the suite waits first in line, a job lines up behind it.
        if not later:
            later.append(self.job("later"))
        return "place 2 in line" in self.text("later.out")

    def kept_park(self, heavy=False, line=False, behind=lambda: True):
        # The idle lane owner ann45, in its lane worktree, parked while its
        # Claude, one that ends as Claude does, runs as a background task a
        # plain process and its suite, by the every-role recipe, heavy under
        # the box lock, until the test ends it (until_end). Parked once the
        # suite runs, or when line, waits first in the lock's line, and
        # behind() holds.
        tree = self.cwd = self.lane(self.checkout())
        record = Path(self.git(tree, "rev-parse", "--absolute-git-dir").strip()) / "pids/suite"
        out, noticed = self.file("task.out"), self.file("noticed")
        suite = by_recipe("suite", f'sh -c "{self.until_end("suite")}"', heavy)
        waits = lambda: "place 1 in line" in self.text("task.out") if line else self.file("suite.ran").exists()
        self.addCleanup(self.file("suite.end").touch)
        before = self.tree(tree)
        p, r, pane, tab, space = self.park(
            name="ann45", agent="orchestrator",
            cmd=("bash", "-c", ENDING_CLAUDE, f"sleep 600 & {suite}", str(out), str(noticed)),
            ready=lambda: record.exists() and waits() and behind())
        test = int(record.read_text())
        self.addCleanup(lambda: alive(test) and os.killpg(test, signal.SIGKILL))
        return types.SimpleNamespace(test=test, tree=tree, before=before, out=out, noticed=noticed,
                                     p=p, r=r, pane=pane, tab=tab, space=space)

    def told(self, k):
        # The messages delivered to the parked owner's pane.
        return re.findall(rf"^delivered {re.escape(k.pane)} (.*)$", self.calls(), re.M)

    def parked_owner(self, k):
        # The owner's parked line appended to its lane's log, as the operator
        # does, its pane still Herdr's with no agent in it.
        self.assertEqual((k.r.returncode, k.r.stderr), (0, ""))
        lanes = self.session_dir() / "lanes"
        lanes.mkdir(parents=True, exist_ok=True)
        (lanes / "ann45.handoffs.jsonl").write_text(k.r.stdout)
        self.dialog.write_text("none\n")
        self.panes.write_text(f"{k.pane}\n")
        self.gone_file.write_text(f"{k.pane}\nann45\n")

    def test_parking_keeps_the_tests_the_agent_ran_by_their_record_and_ends_the_rest(self):
        # acceptance-park-owner-free, transport-park, park-own: the owner's
        # Claude, which ends every process under it as it ends, its task's
        # shell, and a plain process it ran end; its suite runs on, every
        # process of it, its Claude never seeing its task end; nothing else of
        # its tab runs but the pane's shell and what tells the suite's end; and
        # the lane worktree the suite runs in keeps its packages.
        k = self.kept_park()
        self.assertEqual((k.r.returncode, k.r.stderr), (0, ""))
        self.assertEqual(json.loads(k.r.stdout)["session"], "s-1")
        self.ended(k.p.claude)

        def rest():
            left = []
            for pid in self.tagged_pids(k.tab):
                try:
                    env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                    sid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[3])
                except OSError:
                    continue
                if sid != k.test and b"HERDR_CLOSE_KEPT=1" not in env:
                    left.append(pid)
            return sorted(left)
        self.until(lambda: rest() == [k.p.pid], lambda: f"left running: {rest()}, shell {k.p.pid}")
        self.assertTrue(alive(k.test) and len(session(k.test)) >= 2, "the park ended the suite")
        self.assertFalse(k.noticed.exists(), "the parked Claude saw its task end")
        self.assertEqual(self.tree(k.tree), k.before)

    def test_park_keeps_its_suite_in_the_box_lock_line_at_its_place(self):
        # acceptance-park-test-line: the box held whole, the owner's suite
        # first in line, a job behind it; once parked and the box frees, the
        # suite runs in its turn, the job behind it waiting on.
        self.box()
        self.hold()
        later = []
        k = self.kept_park(heavy=True, line=True, behind=lambda: self.behind(later))
        self.assertEqual((k.r.returncode, k.r.stderr), (0, ""))
        self.ended(k.p.claude)
        self.assertTrue(alive(k.test), "the park ended the suite waiting in line")
        self.file("hold.end").touch()
        self.until(lambda: self.file("suite.ran").exists(), "the suite never ran")
        self.assertFalse(self.file("later.ran").exists(), "the job behind the suite ran first")
        self.file("suite.end").touch()
        self.until(lambda: self.file("later.ran").exists(), "the job behind never ran")

    def test_park_keeps_its_suite_running_under_the_box_lock_to_its_end(self):
        # acceptance-park-test-runs
        self.box()
        k = self.kept_park(heavy=True)
        self.assertEqual((k.r.returncode, k.r.stderr), (0, ""))
        self.ended(k.p.claude)
        self.file("suite.end").touch()
        self.until(lambda: self.file("suite.finished").exists(), "the suite never ended")

    def test_a_kept_suites_end_resumes_its_parked_owner_in_its_pane_naming_it(self):
        # acceptance-park-test-wake, transport-park-test: the suite waits in
        # line as its owner parks; once it has run and ended, the owner is
        # resumed in its pane under the lane's name and role, and gets one
        # message naming the suite's command, its folder, and its output file.
        self.box()
        self.hold()
        k = self.kept_park(heavy=True, line=True)
        self.parked_owner(k)
        self.file("hold.end").touch()
        self.file("suite.end").touch()
        self.until(lambda: self.told(k), lambda: f"never told: {self.calls()}")
        [message] = self.told(k)
        self.assertIn(f"timeout -k 10s 600 sh -c {self.until_end('suite')}, run in {k.tree}; ", message)
        self.assertIn(str(k.out), message)
        argv = self.start_argv()
        self.assertEqual(argv[2:7], ["ann45", "--kind", "claude", "--pane", k.pane])
        self.assertEqual(self.claude_args(),
                         ["--name", "ann45", "--agent", "orchestrator", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertNotRegex(self.calls(), r"(tab|workspace) create")

    def test_a_kept_suites_end_goes_to_its_owner_resumed_already_as_its_next_message(self):
        # acceptance-park-test-resumed: the operator's message resumes the
        # owner first; the suite's end then reaches it as a message of its
        # own, and no second agent starts.
        self.box()
        self.hold()
        k = self.kept_park(heavy=True, line=True)
        self.parked_owner(k)
        r = self.say(k.pane, "what are you waiting on?")
        self.assertEqual((r.returncode, r.stdout), (0, f"pane={k.pane} model=default\n"), r.stderr)
        self.file("hold.end").touch()
        self.file("suite.end").touch()
        self.until(lambda: len(self.told(k)) == 2, lambda: f"never told: {self.calls()}")
        self.assertIn(str(k.out), self.told(k)[1])
        self.assertEqual(Path(self.env["FAKE_START_COUNT"]).read_text().strip(), "1")

    def test_closing_a_parked_owners_tab_ends_its_kept_suite_and_starts_no_agent(self):
        # acceptance-park-test-close: the owner parked while its suite waits
        # in line, a job behind it; its tab's close ends the suite, so the job
        # behind it moves up, and sends nothing, so no agent starts again.
        self.box()
        self.hold()
        later = []
        k = self.kept_park(heavy=True, line=True, behind=lambda: self.behind(later))
        self.parked_owner(k)
        self.until(lambda: self.tagged_pids(k.tab, "herdr-close"), "nothing waits to tell the suite's end")
        r = subprocess.run([str(CLOSE), k.tab], capture_output=True, text=True, env={**self.env, "FAKE_PANE_LIST": json.dumps(
            {"result": {"panes": [{"pane_id": k.pane, "tab_id": k.tab, "workspace_id": k.space}]}})})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.until(lambda: not alive(k.test), "the suite outlived its tab")
        self.until(lambda: "place 1 in line" in self.text("later.out"), "the line still holds the suite")
        # nor what tells the suite's end, run in the tab
        self.progressing(k.tab, lambda: not self.tagged_pids(k.tab), "a process outlived its tab")
        self.assertEqual(self.told(k), [])
        self.assertFalse(Path(self.env["FAKE_START_COUNT"]).exists(), "an agent started again")

    HEAD = "9be60f6" + "0" * 33

    def parked_merging(self, checks, code):
        # The idle lane owner ann45 parked while its merge of PR 529, set to
        # run once checks passes by the GitHub skill's command as written,
        # waits on them, gh a stand-in that logs each call; the checks, the
        # PR's or the box's suite, then end with exit code.
        self.box()
        tree = self.cwd = self.lane(self.checkout())
        suite, out = self.file("suite.sh"), self.file("task.out")
        suite.write_text(f"{self.until_end('suite')}; exit {code}\n")
        gh = self.file("bin/gh")
        gh.write_text(f'#!/bin/sh\necho "$*" >>{self.file("gh.log")}\n[ "$2" != checks ] || exec sh {suite}\n')
        gh.chmod(0o755)
        merge = merge_set(checks)
        for slot, value in {"<pr>": "529", "<head sha>": self.HEAD, "<limit>": "600", "[asks] ": "",
                            "SUITE": f"sh {suite}"}.items():
            merge = merge.replace(slot, value)
        self.assertNotRegex(merge, r"<[a-z ]+>")
        self.addCleanup(self.file("suite.end").touch)
        p, r, pane, tab, space = self.park(
            name="ann45", agent="orchestrator", cmd=("bash", "-c", ENDING_CLAUDE, merge, str(out), str(self.file("noticed"))),
            ready=self.file("suite.ran").exists)
        self.ended(p.claude)
        k = types.SimpleNamespace(r=r, pane=pane, tree=tree, out=out)
        self.parked_owner(k)
        self.file("suite.end").touch()
        return k

    MERGE_WAITS = ("gh pr checks <pr> --watch --fail-fast", "SUITE")

    def test_a_merge_set_to_run_once_checks_pass_merges_while_its_owner_is_parked(self):
        # acceptance-park-merge, gates-merge-check: the merge runs pinned to
        # its head once the target's CI, or the box's suite, passes, and its
        # end resumes the owner, naming the merge.
        for checks in self.MERGE_WAITS:
            with self.subTest(checks=checks):
                self.setUp()
                k = self.parked_merging(checks, 0)
                pinned = f"pr merge 529 --merge --match-head-commit {self.HEAD}"
                self.until(lambda: pinned in self.text("gh.log").splitlines(),
                           lambda: f"never merged: {self.text('gh.log')}")
                self.until(lambda: self.told(k), lambda: f"never told: {self.calls()}")
                [message] = self.told(k)
                self.assertTrue(message.startswith("Your run, kept through your park, has ended: "), message)
                for named in (f"gh {pinned}, run in {k.tree}; ", str(k.out)):
                    self.assertIn(named, message)

    def test_a_merge_set_to_run_once_checks_pass_never_merges_when_they_fail(self):
        # gates-merge-check: its end is told all the same.
        for checks in self.MERGE_WAITS:
            with self.subTest(checks=checks):
                self.setUp()
                k = self.parked_merging(checks, 1)
                self.until(lambda: self.told(k), lambda: f"never told: {self.calls()}")
                self.assertNotIn("pr merge", self.text("gh.log"))

    def test_the_owners_contract_shows_the_merge_commands_the_github_skill_gives(self):
        owner = (ROOT / "agents/orchestrator.md").read_text(encoding="utf-8")
        for checks in self.MERGE_WAITS:
            self.assertIn(merge_set(checks), owner)

    # --- reload --------------------------------------------------------

    def reloaded(self, events, goal_end=None, **env):
        # The fleet operator's Claude in its pane, a bash stand-in run as Claude
        # runs a Bash tool command, its stdin the pane's terminal: it reloads
        # itself as its turn's last step, and on TERM logs `ended` and ends its
        # whole process group, as an ending Claude ends its tasks, Herdr holding
        # its name three reads more. As on the box, its record names no role
        # and its Herdr agent no name; its transcript's latest agent-setting
        # names its role, and its latest goal_status holds its goal, ended as
        # goal_end names (met, failed) or not; the box has an after-pull step to
        # run, which logs `after-pull`. It stays idle, with Claude's own
        # suggestion in its prompt, but for events, at the minute each names:
        # the human types into its prompt (type), or clears it (clear), or the
        # agent works and stops again (work), as on a message it is sent. sleep
        # is a stand-in that records each wait and holds the first quiet minute
        # till the test has seen the reload return to its caller. env poses
        # Herdr further. Returns the stand-in, its pane, Herdr's calls once the
        # reload ends, and what the pane's terminal shows.
        d = Path(self.tmp.name)
        space = f"w-{uuid.uuid4()}"
        pane, tab = f"{space}:p2N1", f"{space}:t1"
        self.addCleanup(self.reap, tab)
        gate, rc, prompt, agent = d / "gate", d / "reload.rc", d / "prompt", d / "agent.json"
        self.addCleanup(gate.touch)
        for seq in (42, 44):
            (d / f"agent{seq}.json").write_text(json.dumps({"result": {"agent": {
                "pane_id": pane, "tab_id": tab, "workspace_id": space, "agent_status": "done",
                "state_change_seq": seq}}}))
        (d / "suggested").write_text("❯\u00a0\x1b[0m\x1b[2mstatus of the lanes?\x1b[0m\r\n")
        (d / "typed").write_text("❯\u00a0what is in fl\r\n")
        (d / "agent42.json").replace(agent)
        prompt.write_bytes((d / "suggested").read_bytes())
        real = shutil.which("sleep")
        bindir = d / "sleepbin"
        bindir.mkdir()
        acts = {"type": ("typed", prompt), "clear": ("suggested", prompt), "work": ("agent44.json", agent)}
        (bindir / "sleep").write_text(
            f'#!/bin/sh\necho "sleep $1" >>"{self.log}"\n[ "$1" = 60 ] || exit 0\n'
            f'case $(grep -c "^sleep 60$" "{self.log}") in\n'
            f'  1) until [ -e "{gate}" ]; do {real} 0.05; done ;;\n'
            + "".join(f'  {m}) cp "{d}/{acts[e][0]}" "{acts[e][1]}" ;;\n' for m, e in events.items())
            + 'esac\n')
        (bindir / "sleep").chmod(0o755)
        step = d / "after-pull"
        step.write_text('#!/bin/sh\necho after-pull >>"$FAKE_LOG"\n')
        step.chmod(0o755)
        state = Path(self.env["XDG_STATE_HOME"]) / "octo-lite"
        state.mkdir(parents=True, exist_ok=True)
        (state / "onboarding.toml").write_text(f'commit = "old"\nafter_pull = ["{step}"]\n')
        master, terminal = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, terminal)
        script = ('trap \'echo ended >>"$FAKE_LOG"; echo 3 >"$FAKE_HELD"; trap - TERM; kill 0\' TERM; '
                  'read -r _; "$0" --reload "$@" >/dev/null; echo $? >"$RELOAD_RC"; "$REAL_SLEEP" 600 & wait')
        p = self.claude(pane, tab, space, "s-op", agent=None, name="ops-10", stdin=terminal,
                        cmd=("bash", "-c", script, str(SPAWN), pane, "write your brief",
                             "contract changed: read your brief"),
                        PATH=f"{bindir}:{self.env['PATH']}", FAKE_AGENT_GET_FILE=str(agent),
                        FAKE_PROMPT=str(prompt), RELOAD_RC=str(rc), REAL_SLEEP=real,
                        FAKE_HELD=str(d / "held"), **env)
        project = Path(self.env["HOME"]) / ".claude/projects/-home-admin-ops"
        project.mkdir(parents=True)
        goal = lambda condition, end: {"type": "attachment", "isSidechain": False, "attachment": {
            "type": "goal_status", "met": end == "met", "condition": condition,
            **({"failed": True} if end == "failed" else {})}}
        # compact, as Claude writes it
        (project / "s-op.jsonl").write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in (
            {"type": "agent-setting", "agentSetting": "orchestrator", "sessionId": "s-op"},
            goal("an older goal", None),
            {"type": "agent-setting", "agentSetting": "meta-operator", "sessionId": "s-op"},
            goal("keep every lane advancing", goal_end),
            {"type": "user", "isSidechain": False, "message": {"content": '"type":"goal_status" quoted'}})))
        os.write(master, b"\n")
        self.until(rc.exists, "the reload never returned to its caller")
        self.assertEqual(rc.read_text(), "0\n")
        self.assertNotIn("agent prompt", self.calls(), "it sent before the agent went quiet")
        gate.touch()
        self.reload_over(tab)
        os.set_blocking(master, False)
        shown = b""
        while True:
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            shown += chunk
        return p, pane, self.calls().splitlines(), shown.decode(errors="replace")

    def reload_over(self, tab):
        # Waits out the reload left running apart in tab: first for the agent
        # start every reload tries, none logged before it runs apart, then for
        # its end. While a process execs its environment reads empty, so a
        # reload not seen in tab may be one that has yet to begin.
        self.until(lambda: re.search(r"^agent start ", self.calls(), re.M), "the reload started no agent")
        self.until(lambda: not self.tagged_pids(tab, "--reload"), "the reload never ended")

    def test_reload_replaces_a_quiet_claude_in_its_own_pane_under_its_name_role_and_goal(self):
        # spec/domains/herdr-transport.spec.html#transport-reload: it returns
        # at once and outlives its caller; it sends the last message only once
        # the agent has stayed idle ten minutes with nothing typed, the human's
        # typing and message starting them again; then it ends the agent at
        # once, nothing but reads after its last quiet check, and once Herdr
        # has freed its name and the box is current, starts Claude fresh in
        # that same pane, no new tab, and sends the first message, then the
        # goal.
        # The human sends a message at the third minute and types the next
        # from the ninth, but clears it at the eleventh: quiet from there.
        p, pane, calls, _ = self.reloaded({3: "work", 9: "type", 11: "clear"})
        self.gone(p, "the old Claude was not ended")
        at = lambda pattern: next(i for i, c in enumerate(calls) if re.fullmatch(pattern, c))
        handover = at(rf"agent prompt {pane} write your brief --wait .*")
        self.assertEqual(calls[:handover].count("sleep 60"), 11 + 10)
        after_pull, ended, free = at("after-pull"), at("ended"), at(f"free {pane}")
        checked = max(i for i, c in enumerate(calls[:ended]) if c.startswith(f"pane read {pane} "))
        self.assertEqual([c for c in calls[checked + 1:ended] if c not in (f"agent get {pane}", "sleep 1")], [],
                         "something ran between its last quiet check and the end")
        start = at(rf"agent start ops-10 --kind claude --pane {pane} -- .*")
        self.assertEqual(self.claude_args(), ["--name", "ops-10", "--agent", "meta-operator"])
        first = at(rf"agent prompt {pane} contract changed: read your brief --wait .*")
        goal = at(rf"agent prompt {pane} /goal keep every lane advancing --wait .*")
        order = [handover, ended, free, after_pull, start, first, goal]
        self.assertEqual(sorted(order), order)
        self.assertEqual(len([c for c in calls if c.startswith("agent start ")]), 1, "it started twice")
        self.assertFalse([c for c in calls if c.startswith(("tab ", "workspace "))], "it opened or closed a tab")

    def reloaded_past(self, *records):
        # A reload whose agent's transcript holds records after the hand-over
        # it asked for first; the hand-over sends, and Herdr's calls.
        d = Path(self.tmp.name)
        (d / "late").write_text("".join(json.dumps({"isSidechain": False, "timestamp": "2099-01-01T00:00:00.000Z", **r}) + "\n"
                                        for r in records))
        (d / "replies").write_text("ok\n" * 9)
        _, pane, calls, _ = self.reloaded({}, FAKE_LATE=str(d / "late"), FAKE_REPLIES=str(d / "replies"),
                                          FAKE_TRANSCRIPT=f"{self.env['HOME']}/.claude/projects/-home-admin-ops/s-op.jsonl")
        self.at(calls, rf"delivered {pane} contract changed: read your brief")
        return [i for i, c in enumerate(calls) if c == f"delivered {pane} write your brief"], calls

    def test_reload_asks_for_the_hand_over_again_after_anything_taken_in_since(self):
        # acceptance-operator-reset-late, transport-reload (ANN-1917): a
        # message after the hand-over's turn ended, one taken in during that
        # turn, Herdr showing no idle between, a peer's, and a background
        # task's notice. The agent ends only on a hand-over nothing follows.
        reply = {"type": "assistant", "message": {"content": [{"type": "text", "text": "on it"}]}}
        said = {"type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": "ANN-9 too"}}
        peer = {**said, "isMeta": True, "origin": {"kind": "peer"}}
        queued = {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "ANN-9 too"}}
        notice = {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "task-notification",
                                                       "prompt": "<task-notification>done</task-notification>"}}
        image = {**said, "message": {"role": "user", "content": [{"type": "image"}, {"type": "text", "text": "see"}]}}
        for n, records in enumerate(((said, reply), (queued, reply), (notice, reply), (peer, reply), (image,))):
            with self.subTest(records=records):
                if n:
                    self.doCleanups()
                    self.setUp()
                sent, calls = self.reloaded_past(*records)
                self.assertEqual(len(sent), 2, "the late message was lost" if len(sent) < 2 else "asked again for nothing")
                self.assertLess(sent[1], calls.index("ended"))

    def test_reload_asks_for_the_hand_over_once_when_nothing_was_taken_in_since(self):
        # What Claude writes itself is no message: a tool's result, a skill's
        # text or a hook's, and a compaction's summary.
        user = lambda content, **r: {"type": "user", "message": {"role": "user", "content": content}, **r}
        sent, _ = self.reloaded_past(
            user([{"type": "tool_result", "content": "done"}]), user("Stop hook feedback: go on", isMeta=True),
            user("This session is being continued", isCompactSummary=True))
        self.assertEqual(len(sent), 1)

    def test_reload_of_an_agy_agent_asks_again_once_it_worked_after_its_hand_over(self):
        # AGY keeps no transcript: Herdr's number of its state's last change
        # was 42 as the hand-over's turn ended, and 44 once it stood idle.
        self.operator("w5:p2")
        a = self.agent_of("agy")
        a.file.write_text('description: "octo-lite orchestrator agent"\n')
        agent = {"name": a.name, "pane_id": a.pane, "agent_status": "idle", "state_change_seq": 44}
        env = self.reset_env(f"w-shell:t-{uuid.uuid4()}", FAKE_AGENT_GET=json.dumps({"result": {"agent": agent}}),
                             FAKE_WORKS_AFTER_WAIT="1", **self.herdr_of(a.p.claude))
        r = subprocess.run([str(SPAWN), "--reload", "--now", a.pane, "write your brief", "read your brief"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.reload_over(env["HERDR_TAB_ID"])
        calls = self.calls().splitlines()
        self.assertEqual(calls.count(f"delivered {a.pane} write your brief"), 2)
        self.at(calls, rf"agent start ann45 --kind agy --pane {a.pane} .*")

    def test_reload_of_an_agy_agent_asks_again_after_a_message_queued_during_its_hand_over(self):
        # transport-reload (ANN-1917): taken in during the hand-over's turn, it
        # shows Herdr no idle between, only AGY's queue. Herdr may read the
        # agent as done while one is queued. The hand-over itself queued, or
        # nothing, is asked for once.
        self.operator("w5:p2")
        for n, (above, running, asks) in enumerate((
                ((AGY_QUEUED.format("ANN-9 too"),), True, 2), ((AGY_QUEUED.format("ANN-9 too"),), False, 2),
                ((AGY_QUEUED.format("write your b…"),), True, 1), ((), True, 1))):
            with self.subTest(above=above, running=running):
                self.log.unlink(missing_ok=True)
                a = self.agent_of("agy", name=f"ann{n}")
                self.addCleanup(self.reap, a.tab)  # its child outlives its TERM
                a.file.write_text('description: "octo-lite orchestrator agent"\n')
                agent = {"agent": "agy", "name": a.name, "pane_id": a.pane, "agent_status": "idle", "state_change_seq": 42}
                gate = Path(self.tmp.name) / f"turn-ends-{n}"
                env = self.reset_env(f"w-shell:t-{uuid.uuid4()}", FAKE_AGENT_GET=json.dumps({"result": {"agent": agent}}),
                                     FAKE_PROMPT=str(self.screen(agy_screen(">", above=above))),
                                     **({"FAKE_WAIT_GATE": str(gate)} if running else {}), **self.herdr_of(a.p.claude))
                self.addCleanup(gate.touch)
                r = subprocess.run([str(SPAWN), "--reload", "--now", a.pane, "write your brief", "read your brief"],
                                   capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.until(lambda: self.calls().count("agent wait ") > 1, "it never waited")
                self.screen(agy_screen(">"))  # AGY takes in what it queued
                gate.touch()
                self.reload_over(env["HERDR_TAB_ID"])
                calls = self.calls().splitlines()
                self.assertEqual(calls.count(f"delivered {a.pane} write your brief"), asks)
                self.at(calls, rf"agent start {a.name} --kind agy --pane {a.pane} .*")

    def test_reload_carries_no_goal_once_met(self):
        # Sent a message at the seventh minute, between two reads, it is quiet
        # from there; a goal met is none.
        p, pane, calls, _ = self.reloaded({7: "work"}, goal_end="met")
        handover = calls.index(f"delivered {pane} write your brief")
        self.assertEqual(calls[:handover].count("sleep 60"), 7 + 10)
        self.assertIn(f"delivered {pane} contract changed: read your brief", calls)
        self.assertFalse([c for c in calls if "/goal" in c], "it carried a goal already met")

    def test_reload_carries_no_goal_that_failed(self):
        # Claude ends a goal unmet as failed: that is none either.
        p, pane, calls, _ = self.reloaded({}, goal_end="failed")
        self.assertIn(f"delivered {pane} contract changed: read your brief", calls)
        self.assertFalse([c for c in calls if "/goal" in c], "it carried a goal that failed")

    def test_reload_whose_fresh_start_fails_resumes_the_old_conversation_and_tells_it_why(self):
        # transport-reload: under the same name and role, told once, then its
        # goal back, as every resumed agent gets it; no tab closed.
        p, pane, calls, shown = self.reloaded({}, FAKE_START_FAIL_FRESH="1")
        self.gone(p, "the old Claude was not ended")
        self.assertEqual(self.claude_args(), ["--name", "ops-10", "--agent", "meta-operator", "--resume", "s-op",
                                              "--model", "default", "--system-prompt-snapshot", "off"])
        told = self.at(calls, rf"delivered {pane} Your reload failed, .*no pane.*herdr-spawn: agent start failed")
        self.assertLess(told, self.at(calls, rf"delivered {pane} /goal keep every lane advancing"))
        self.assertNotIn("closing tab", shown + "".join(calls), "a reload closes no tab")
        self.assertNotIn(f"delivered {pane} contract changed: read your brief", calls)
        self.assertFalse([c for c in calls if c.startswith("notification ")], "it told someone else too")

    def test_reload_whose_old_conversation_came_up_though_its_resume_failed_tells_it_and_gives_it_its_goal(self):
        # transport-reload: the pane decides. The resume gives up on a Claude
        # slow to boot, which then takes input: told once, then its goal, no
        # one told that no agent runs there.
        self.operator("w5:p2")
        p, pane, calls, shown = self.reloaded({}, FAKE_START_FAIL_FRESH="1", FAKE_CLAUDE_BOOT="3", HERDR_SPAWN_READY_RETRIES="1")
        self.gone(p, "the old Claude was not ended")
        told = self.at(calls, rf"delivered {pane} Your reload failed, .*no pane.*herdr-spawn: agent start failed")
        self.assertLess(told, self.at(calls, rf"delivered {pane} /goal keep every lane advancing"))
        self.assertNotIn("no agent runs there", shown + "".join(calls))
        self.assertFalse([c for c in calls if c.startswith(("notification ", "agent prompt w5:p2 "))], "it told someone else too")

    def test_reload_whose_old_conversation_came_up_but_takes_no_message_says_it_was_not_told(self):
        # The same resume, its Claude never taking input.
        self.operator("w5:p2")
        p, pane, calls, shown = self.reloaded({}, FAKE_START_FAIL_FRESH="1", FAKE_CLAUDE_BOOT="99999", HERDR_SPAWN_READY_RETRIES="1")
        self.gone(p, "the old Claude was not ended")
        self.at(calls, rf"agent prompt w5:p2 The reload of ops-10 \({pane}\) failed: .*no pane.*;"
                       r" its old conversation resumed but was not told: .*never taken in.*")
        self.assertNotIn("no agent runs there", shown + "".join(calls))

    def test_reload_that_leaves_no_agent_tells_the_operator_else_the_human(self):
        # acceptance-reload-refused-twice: neither the fresh agent nor the old
        # conversation starts. The operator's own pane, a session with no
        # operator, or an operator not reached: a Herdr notification.
        for n, (operator, blocked) in enumerate((("w5:p2", ""), ("w5:p2", "w5:p2\n"), (None, ""))):
            with self.subTest(operator=operator, blocked=blocked):
                if n:
                    self.doCleanups()
                    self.setUp()
                if operator:
                    self.operator(operator)
                self.blocked_file.write_text(blocked)
                p, pane, calls, shown = self.reloaded({}, FAKE_START_FAIL_OTHER="1")
                self.gone(p, "the old Claude was not ended")
                said = rf"The reload of ops-10 \({pane}\) failed: .*no pane.*did not resume, so no agent runs there: .*"
                self.assertRegex(shown, said)
                notified = [c for c in calls if c.startswith("notification ")]
                if operator and not blocked:
                    self.at(calls, rf"delivered {operator} {said}")
                    self.assertEqual(notified, [])
                else:
                    self.assertRegex("\n".join(notified), rf"^notification show Reload of ops-10 failed --body {said}$")

    def test_reload_whose_fresh_agent_never_gets_ready_reports_it_and_starts_none_beside_it(self):
        self.operator("w5:p2")
        p, pane, calls, _ = self.reloaded({}, FAKE_CLAUDE_BOOT="99999", HERDR_SPAWN_READY_RETRIES="1")
        self.at(calls, rf"agent prompt w5:p2 The reload of ops-10 \({pane}\) failed: .*not ready for prompts;"
                       r" an agent still holds the pane .*")
        self.assertEqual(len([c for c in calls if c.startswith("agent start ")]), 1, "it started one beside it")

    def test_reload_of_an_agy_agent_that_does_not_start_tells_the_operator(self):
        # An AGY agent has no session to resume.
        self.operator("w5:p2")
        a = self.agent_of("agy")
        a.file.write_text('description: "octo-lite orchestrator agent"\n')
        agent = {"name": a.name, "pane_id": a.pane, "agent_status": "idle", "state_change_seq": 42}
        env = self.reset_env(f"w-shell:t-{uuid.uuid4()}", FAKE_AGENT_GET=json.dumps({"result": {"agent": agent}}),
                             FAKE_START_FAIL_OTHER="1", **self.herdr_of(a.p.claude))
        r = subprocess.run([str(SPAWN), "--reload", "--now", a.pane, "write your brief", "read your brief"],
                           capture_output=True, text=True, env=env)
        self.assertEqual((r.returncode, r.stdout), (0, f"reload name=ann45 pane={a.pane}\n"), r.stderr)
        self.reload_over(env["HERDR_TAB_ID"])
        calls = self.calls().splitlines()
        self.at(calls, rf"agent start ann45 --kind agy --pane {a.pane} .*")
        self.at(calls, rf"delivered w5:p2 The reload of ann45 \({a.pane}\) failed: .*no pane.*; no agent runs there")

    def test_reload_refuses_with_nothing_ended_when_herdr_gives_no_name(self):
        # transport-reload: the name is settled before the old agent ends.
        p, pane, space, env = self.live_operator()
        r = subprocess.run([str(SPAWN), "--reload", "--now", pane, "write your brief", "read your brief"],
                           capture_output=True, text=True, env={**self.env, **env, "FAKE_RENAME_FAIL": "1"})
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("not reloaded", r.stderr)
        self.assertNotIn("agent prompt", self.calls())
        self.assertIsNone(p.poll(), "a refused reload ended the agent")

    def test_the_name_an_agent_starts_under(self):
        # transport-reload, transport-spawn-name: Herdr's own, else operator
        # in the operator's pane, else the title made valid, else one of the
        # pane's own; never one another pane's agent holds.
        self.operator("w5:p2")
        def named(pane, title, own=None, held=()):
            agents = [{"name": n, "pane_id": "w9:p9"} for n in held] + [{"name": own, "pane_id": pane}]
            return subprocess.run(["bash", "-c", '. "$1"; name_for "$2" "$3"', "bash", str(SESSION), pane, title], capture_output=True,
                                  text=True, env={**self.env, "FAKE_AGENT_GET": json.dumps({"result": {"agent": agents[-1]}}),
                                                  "FAKE_AGENT_LIST": json.dumps({"result": {"agents": agents}})}).stdout.strip()
        self.assertEqual(named("w5:p2", "Operator role", own="ops-10"), "ops-10")
        self.assertEqual(named("w5:p2", "Operator role"), "operator")
        self.assertEqual(named("w5:p2", "Operator role", held=["operator"]), "operator-role")
        self.assertEqual(named("w1:p1", "2. Fix \u00c9t\u00e9: the FLAKY\ntests, all of them, now"), "fix-t-the-flaky-tests-all-of-t")
        self.assertEqual(named("w1:p1", "ann_45-b"), "ann_45-b")
        own = {named("w1:p1", "\u4fee\u590d"), named("w1:p2", ""), named("w1:p3", "Taken", held=["taken"])}
        self.assertEqual(len(own), 3)
        for name in own:
            self.assertRegex(name, r"^agent-[0-9a-f]{12}$")

    def test_a_resume_under_a_stored_title_goes_by_a_name_herdr_accepts(self):
        # Else a parked line or record naming a title is refused for ever.
        self.dialog.write_text("none\n")
        r = subprocess.run([str(SPAWN), "--pane", "w3:p7", "--name", "Fix the flaky tests", "--resume", "s-1", "--cwd",
                            str(self.cwd), "--", "claude"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("name=fix-the-flaky-tests ", r.stdout)
        self.assertEqual(self.records()["w3:p7"]["name"], "fix-the-flaky-tests")

    def test_parking_an_agent_herdr_knows_by_no_name_names_one_its_resume_can_take(self):
        p, r, *_ = self.park(name=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(json.loads(r.stdout)["name"], r"^agent-[0-9a-f]{12}$")

    def test_reload_exports_the_model_it_hands_into_the_panes_shell(self):
        # spec/domains/herdr-transport.spec.html#roles-operating-model,
        # transport-reload: the fresh Claude carries the model in its env too,
        # inherited from the old one's, handed in no repository as its own.
        model = self.model_in(self.cwd, "# Model\n")
        _, pane, _, _ = self.reloaded({}, OCTO_LITE_OPERATING_MODEL=str(model), OCTO_LITE_OPERATING_MODEL_HANDED=f":{model}")
        self.assertEqual(self.exported_in(pane), str(model))

    def test_reload_refuses_a_pane_with_no_claude_session_ending_nothing(self):
        # spec/domains/herdr-transport.spec.html#transport-reload: a Codex or
        # pi agent keeps no Claude session to end.
        space = f"w-{uuid.uuid4()}"
        p = self.claude(f"{space}:p1", f"{space}:t1", space, None)
        r = subprocess.run([str(SPAWN), "--reload", f"{space}:p1", "write your brief", "read your brief"],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 65, r.stderr)
        self.assertIn("Claude only", r.stderr)
        self.assertEqual(self.calls(), "")
        self.assertIsNone(p.poll(), "a refused reload ended the agent")

    def test_claude_session_prints_the_panes_record_and_its_transcript(self):
        # The lookup herdr-say and herdr-close --park share.
        space = f"w-{uuid.uuid4()}"
        p = self.claude(f"{space}:p1", f"{space}:t1", space, "s-1", ["2026-10-21T09:00:00.000Z"])
        fresh = self.claude(f"{space}:p2", f"{space}:t2", space, "s-2")
        run = lambda pane: subprocess.run([str(SESSION), pane], capture_output=True, text=True, env=self.env)
        r = run(f"{space}:p1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.splitlines()), 1, r.stdout)
        record = json.loads(r.stdout)
        self.assertEqual((record["pid"], record["sessionId"], record["agent"]), (p.pid, "s-1", "implementer"))
        self.assertEqual(record["transcript"], f"{self.env['HOME']}/.claude/projects/-p-s-1/s-1.jsonl")
        r = run(f"{space}:p2")
        self.assertEqual((r.returncode, json.loads(r.stdout)["transcript"]), (0, None), r.stderr)
        r = run(f"{space}:p3")
        self.assertEqual((r.returncode, r.stdout), (1, ""), r.stderr)

    def test_claude_session_never_counts_a_one_shot_claude_in_the_pane(self):
        # spec/domains/herdr-transport.spec.html#transport-claude-session,
        # #acceptance-native-judge: a QA capture the owner runs starts its judge
        # by claude -p, which carries the owner's pane id and, judging, replies
        # after the owner's last reply, so a report reached the judge (octo-lite #302).
        space = f"w-{uuid.uuid4()}"
        pane, tab = f"{space}:p1", f"{space}:t1"
        self.claude(pane, tab, space, "s-owner", ["2026-10-21T09:00:00.000Z"], entrypoint="cli")
        self.claude(pane, tab, space, "s-judge", ["2026-10-21T09:05:00.000Z"], agent=None, entrypoint="sdk-cli")
        r = subprocess.run([str(SESSION), pane], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["sessionId"], "s-owner")

    def test_claude_session_never_counts_a_background_session(self):
        # spec/domains/herdr-transport.spec.html#transport-claude-session,
        # acceptance-in-pane-stray: a background session a Claude in the
        # owner's pane left running before background sessions were off carries
        # the owner's pane id and replies after the owner, yet a worker's report
        # addressed by the lookup reaches the owner.
        space = f"w-{uuid.uuid4()}"
        pane, tab = f"{space}:p1", f"{space}:t1"
        self.claude(pane, tab, space, "s-owner", ["2026-10-21T09:00:00.000Z"], agent="orchestrator")
        self.claude(pane, tab, space, "s-bg", ["2026-10-21T09:05:00.000Z"], agent=None, kind="bg")
        r = subprocess.run([str(SESSION), pane], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["sessionId"], "s-owner")

    def test_claude_session_cost_does_not_grow_with_the_transcript(self):
        # The operator's transcript grows past 200MB; a whole read took 7s, so
        # every herdr-say paid it and a wake outlived Spec Chat's 10s bound.
        # Beside another record whose reply is older, the pane's session holds ~110MB
        # of earlier turns and its latest reply near its end. The bound is this
        # machine's own whole jq read of that transcript, so it holds at any
        # machine speed: a whole read costs that, a read from the end a sliver.
        space = f"w-{uuid.uuid4()}"
        pane, tab = f"{space}:p1", f"{space}:t1"
        self.claude(pane, tab, space, "s-spare", ["2026-10-21T09:00:00.000Z"])
        self.claude(pane, tab, space, "s-1")
        turn = lambda kind, at: json.dumps({"type": kind, "isSidechain": False, "timestamp": at, "message": {
            "content": [{"type": "text", "text": "word " * 4, "n": n} for n in range(40)]}}) + "\n"
        transcript = Path(self.env["HOME"]) / ".claude/projects/-p-s-1/s-1.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text((turn("user", "2026-10-21T08:00:00.000Z") + turn(
            "assistant", "2026-10-21T08:00:00.000Z")) * 25000 + turn(
            "assistant", "2026-10-21T10:00:00.000Z") + turn("user", "2026-10-21T10:00:01.000Z"))
        spent = lambda: sum(os.times()[2:4])  # processor time of the commands run, which no load on the box adds to
        start = spent()
        subprocess.run(["jq", "empty", str(transcript)], check=True)
        whole = spent() - start
        start = spent()
        r = subprocess.run([str(SESSION), pane], capture_output=True, text=True, env=self.env)
        read = spent() - start
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["sessionId"], "s-1")
        self.assertLess(read, whole / 2)

    # --- say -------------------------------------------------------------

    def test_say_delivers_through_the_native_prompt_and_waits(self):
        r = self.say("a1", "hello")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = [l for l in self.log.read_text().splitlines() if l.startswith("agent prompt")][0]
        self.assertIn("--wait", line)
        self.assertIn("--until", line)

    def test_say_maps_a_blocked_target_to_exit_75(self):
        # herdr-wake treats 75 as "retry later" and anything else
        # as a transport failure.
        r = self.say("a1", "hello", FAKE_PROMPT_BLOCKED="1")
        self.assertEqual(r.returncode, 75, r.stderr)

    def test_say_does_not_mask_other_failures_as_deferred(self):
        r = self.say("a1", "hello", FAKE_PROMPT_NOT_FOUND="1")
        self.assertNotIn(r.returncode, (0, 75))

    def test_say_accepts_the_caller_compatibility_flags(self):
        r = self.say("--kind", "command", "--artifact", "x.spec.html", "a1", "hello")
        self.assertEqual(r.returncode, 0, r.stderr)

    def replying(self, *replies, pane="w1:p1", on_wait="", parked=False):
        # The env posing a Claude agent in pane whose reply to each send is the
        # next of replies; its transcript starts once the first message lands.
        # Given parked, its Claude is parked, so none runs in pane until its
        # resume starts one. sleep is a stand-in that records each wait, lands
        # the next line a working agent writes later, then runs on_wait.
        space = pane.split(":")[0]
        if not parked:
            self.claude(pane, f"{space}:t1", space, "s-1")
        d = Path(self.tmp.name)
        (d / "replies").write_text("".join(f"{r}\n" for r in replies))
        bindir = d / "sleepbin"
        bindir.mkdir(exist_ok=True)
        self.waits = d / "waits"
        transcript = f"{self.env['HOME']}/.claude/projects/-p-s-1/s-1.jsonl"
        (bindir / "sleep").write_text(
            f'#!/bin/sh\necho "$1" >>"{self.waits}"\n'
            f'[ ! -s "{transcript}.later" ] || {{ head -1 "{transcript}.later" | grep . >>"{transcript}"; '
            f'sed -i 1d "{transcript}.later"; }}\n{on_wait}\n')
        (bindir / "sleep").chmod(0o755)
        return {"PATH": f"{bindir}:{self.env['PATH']}", "FAKE_REPLIES": str(d / "replies"),
                "FAKE_TRANSCRIPT": transcript}

    def say_to_claude(self, *replies, target="implementer-ann-1", pane="w1:p1", on_wait="",
                      message="review ANN-1", parked=False, status="idle", **env):
        # A Claude agent in pane, under the name target, replying replies;
        # given parked, parked. Its prompt is read where env gives FAKE_PROMPT,
        # a whole screen (screen).
        agent = {"result": {"agent": {"name": target, "pane_id": pane, "agent_status": status}}}
        if "FAKE_PROMPT" in env and env.get("FAKE_PROMPT_STALLED") != "typed":
            agent["result"]["agent"]["agent"] = "claude"
        return self.say(target, message, **self.replying(*replies, pane=pane, on_wait=on_wait, parked=parked),
                        FAKE_AGENT_GET=json.dumps(agent), **env)

    def sends(self, target, message="review ANN-1"):
        return self.calls().count(f"agent prompt {target} {message} ")

    def sends_to(self, pane):
        return self.calls().count(f"agent prompt {pane} hand-off ready ")

    def slept(self):
        return [float(w) for w in self.waits.read_text().split()] if self.waits.exists() else []

    def test_say_resends_a_message_its_turn_died_on_a_rate_limit_until_processed(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-rate-limit,
        # -confirmed: the first two turns die on a 429, the third is a reply;
        # each wait is longer than the last.
        r = self.say_to_claude("rate_limit", "rate_limit", "ok")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.sends("implementer-ann-1"), 3)
        waits = self.slept()
        self.assertEqual(len(waits), 2, waits)
        self.assertGreaterEqual(waits[0], 30)
        self.assertGreater(waits[1], waits[0])

    def test_say_exits_69_when_every_turn_dies_on_a_rate_limit(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-rate-limit-persistent:
        # about two hours, then not processed.
        r = self.say_to_claude(*["rate_limit"] * 20)
        self.assertEqual(r.returncode, 69, r.stderr)
        n = self.sends("implementer-ann-1")
        waits = self.slept()
        self.assertEqual(len(waits), n - 1, waits)
        self.assertEqual(waits, sorted(waits))
        self.assertTrue(5400 <= sum(waits) <= 9000, waits)
        self.assertIn("implementer-ann-1", r.stderr)
        self.assertIn(f"{n} sends", r.stderr)
        self.assertIn("API Error: Request rejected (429)", r.stderr)
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)

    def test_say_is_done_at_a_reply_or_none_within_a_few_seconds(self):
        # The message is processed unless its first reply is a rate-limit error.
        for reply in ("ok", "none"):
            r = self.say_to_claude(reply, "rate_limit", pane=f"w-{reply}:p1")
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            self.assertEqual(self.sends("implementer-ann-1"), 1)
            self.assertLessEqual(sum(self.slept()), 10)
            self.log.unlink()
            self.waits.unlink(missing_ok=True)

    def test_say_resends_a_message_queued_behind_a_running_turn_whose_own_turn_died(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-rate-limit-queued:
        # the running turn's ok lands inside the reply window; the message,
        # taken in past it, dies on a 429.
        r = self.say_to_claude("ok rate_limit", "ok", "rate_limit")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.sends("implementer-ann-1"), 2)
        self.assertEqual([w for w in self.slept() if w >= 30], [60])

    def test_say_judges_a_message_queued_behind_a_turn_dying_on_a_rate_limit_by_its_own_reply(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-running-turn-limited:
        # the running turn's 429 is not this message's; its own reply is ok, so
        # it is sent once.
        r = self.say_to_claude("rate_limit ok", "rate_limit")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.sends("implementer-ann-1"), 1)
        self.assertEqual([w for w in self.slept() if w >= 30], [])

    def test_say_fails_a_queued_message_never_taken_in(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-never-taken-in:
        # the running turn ends, or the agent's Claude exits (Herdr finds no
        # agent), before taking the message in.
        for end in ("ended", "exited"):
            pane = f"w-{end}:p1"
            later = f"{self.env['HOME']}/.claude/projects/-p-s-1/s-1.jsonl.later"
            exit = f'[ -s "{later}" ] || echo {pane} >"{self.gone_file}"' if end == "exited" else ""
            r = self.say_to_claude("ok exit", pane=pane, on_wait=exit)
            self.assertNotIn(r.returncode, (0, 69, 75), end)
            self.assertRegex(r.stderr, r"^herdr-say: implementer-ann-1: message never taken in\b[^\n]*\n$")
            self.assertEqual(self.sends("implementer-ann-1"), 1)
            self.log.unlink()

    def test_say_counts_a_stalled_prompt_its_transcript_shows_taken_in_delivered(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-stalled-taken-in:
        # Herdr sees no turn start though the worker took the message in, its
        # reply landed or still to come, so no key is pressed; its reply
        # decides it as any send's, a rate limit sent again.
        for i, replies in enumerate((("ok",), ("none",), ("rate_limit", "ok"))):
            r = self.say_to_claude(*replies, pane=f"w{i}:p1", FAKE_PROMPT_STALLED="taken")
            self.assertEqual((r.returncode, r.stderr), (0, ""), replies)
            self.assertEqual(self.sends("implementer-ann-1"), len(replies))
            self.assertNotIn("send-keys", self.calls())
            self.log.unlink()

    def test_say_submits_a_stalled_prompt_left_typed_with_one_enter(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-stalled-unsent:
        # the message sits typed in the worker's input; one Enter, typing no
        # text, submits it, and the worker takes it in once and replies.
        typed = Path(self.tmp.name) / "input"
        r = self.say_to_claude("ok", FAKE_PROMPT_STALLED="typed", FAKE_PROMPT=str(typed))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.sends("implementer-ann-1"), 1)
        self.assertEqual(self.calls().count("send-keys"), 1)
        self.assertIn("agent send-keys implementer-ann-1 enter\n", self.calls())
        self.assertEqual(typed.read_text(), "")
        transcript = Path(f"{self.env['HOME']}/.claude/projects/-p-s-1/s-1.jsonl")
        records = [json.loads(line) for line in transcript.read_text().splitlines()]
        self.assertEqual([(x["type"], x.get("message", {}).get("content")) for x in records],
                         [("user", "review ANN-1"), ("assistant", [{"type": "text", "text": "on it"}])])

    def test_say_fails_a_stalled_prompt_enter_does_not_submit(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-stalled-never:
        # the worker's input never submits what is typed into it, so after one
        # Enter its transcript still holds no record of the message.
        r = self.say_to_claude("ok", FAKE_PROMPT_STALLED="1")
        self.assertEqual(r.returncode, 1)
        self.assertRegex(r.stderr, r"^herdr-say: implementer-ann-1: message never taken in\b[^\n]*\n$")
        self.assertEqual(self.sends("implementer-ann-1"), 1)
        self.assertEqual(self.calls().count("send-keys"), 1)
        self.assertIn("agent send-keys implementer-ann-1 enter\n", self.calls())

    def screen(self, text, name="screen"):
        # A file holding an agent's screen, for FAKE_PROMPT.
        path = Path(self.tmp.name) / name
        path.write_text(text)
        return path

    def say_at(self, cli, text, status="idle", **env):
        # herdr-say to an agent on cli whose screen is text, holding its
        # message for three reads of the prompt, no clock run.
        agent = {"result": {"agent": {"agent": cli, "pane_id": "w1:p1", "agent_status": status}}}
        self.log.unlink(missing_ok=True)
        self.waits = Path(self.tmp.name) / "waits"
        self.waits.unlink(missing_ok=True)
        return self.say("a1", "review ANN-1", **{
            **self.replying(parked=True), "FAKE_REPLIES": "", "FAKE_AGENT_GET": json.dumps(agent),
            "FAKE_PROMPT": str(self.screen(text)), "HERDR_SAY_HOLD_READS": "3", **env})

    def test_say_types_nothing_into_a_prompt_that_holds_unsent_text(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-human-typing,
        # transport-say-typing: on each CLI, working or not, one line or more,
        # and in Claude's shell mode though empty.
        for name, cli, text in (
                ("line", "claude", claude_screen("❯\u00a0what is in fl")),
                ("colored marker", "claude", claude_screen(f"{GRAY}❯\u00a0{OFF}what is in fl")),
                ("first line blank", "claude", claude_screen("❯\u00a0", "  and then", "", "  the rest")),
                ("typed before a completion", "claude", claude_screen(f"❯\u00a0/com{DIM}pact{OFF}")),
                ("shell mode", "claude", claude_screen("!\u00a0")),
                ("cursor on its only character", "claude", claude_screen(f"❯\u00a0{under_cursor('x')}")),
                ("cursor in its middle", "claude", claude_screen(f"❯\u00a0what {under_cursor('i')}s in fl")),
                ("line", "codex", codex_screen("what is in fl")),
                ("first line blank", "codex", codex_screen("", "  and then")),
                ("bordered", "codex", codex_bordered_screen(f"{OFF}\x1b[1m›{OFF} what is in fl")),
                ("bordered, first line blank", "codex", codex_bordered_screen(f"{OFF}\x1b[1m›{OFF}", "  second row")),
                ("bordered, blank lines", "codex", codex_bordered_screen(f"{OFF}\x1b[1m›{OFF}", " ", "  third row")),
                ("line", "agy", agy_screen("> what is in fl"))):
            for status in ("idle", "working"):
                with self.subTest(cli=cli, prompt=name, status=status):
                    r = self.say_at(cli, text, status)
                    self.assertEqual(r.returncode, 75, r.stderr)
                    self.assertNotRegex(self.calls(), "agent prompt|send-keys")

    def test_say_types_at_once_into_a_prompt_that_holds_no_unsent_text(self):
        # spec/domains/herdr-transport.spec.html#transport-say-typing: what the
        # CLI itself shows in its prompt is none, nor what its transcript or
        # footer shows; a pi agent's prompt is not read.
        for name, cli, text in (
                ("empty", "claude", claude_screen("❯\u00a0")),
                ("suggestion", "claude", claude_screen(f"❯\u00a0{OFF}{DIM}status of the lanes?{OFF}")),
                ("focused placeholder", "claude", claude_screen(
                    f'❯\u00a0{under_cursor("T")}{DIM}ry "create a util..."{OFF}')),
                ("focused queue placeholder", "claude", claude_screen(
                    f"❯\u00a0{under_cursor('P')}{DIM}ress up to edit queued messages{OFF}")),
                ("old message above", "claude", BORDER + "\n❯ old message\n\n" + claude_screen("❯\u00a0")),
                ("placeholder", "codex", codex_screen(f"{DIM}Ask Codex to do anything{OFF}")),
                ("starfield", "codex", codex_screen(f"{DIM}Ask Codex{OFF}{CODEX_BG} \u2802\u2840{DIM}\u2801")),
                ("bordered, placeholder", "codex", codex_bordered_screen(
                    f"{OFF}\x1b[1m›{OFF} {OFF}{DIM}Ask Codex to do anything{OFF}")),
                ("bordered, empty", "codex", codex_bordered_screen(f"{OFF}\x1b[1m›{OFF}")),
                ("empty", "agy", agy_screen(">")),
                ("old message above", "agy", BORDER + "\n> old message\n\n● Done.\n\n" + agy_screen(">")),
                ("unread", "pi", claude_screen("❯\u00a0what is in fl"))):
            with self.subTest(cli=cli, prompt=name):
                r = self.say_at(cli, text)
                self.assertEqual((r.returncode, r.stderr), (0, ""))
                self.assertIn("delivered a1 review ANN-1\n", self.calls())
                self.assertEqual(self.slept(), [])

    def test_say_sends_a_held_message_once_the_prompt_is_clear(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-human-typing-cleared:
        # the human submits the line at the second wait; the message then goes
        # in once, on its own.
        typed = self.screen(claude_screen("❯\u00a0what is in fl"))
        clear = self.screen(claude_screen("❯\u00a0"), "clear")
        r = self.say_to_claude("ok", FAKE_PROMPT=str(typed), on_wait=(
            f'echo wait >>"{self.log}"; [ "$(grep -c "^wait$" "{self.log}")" != 2 ] || cp "{clear}" "{typed}"'))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "herdr-say: implementer-ann-1: its prompt holds unsent text; message held until it is clear\n")
        steps = re.findall(r"^wait$|^agent prompt|^delivered|send-keys", self.calls(), re.M)
        self.assertEqual(steps, ["wait", "wait", "agent prompt", "delivered"])

    def test_say_reports_a_message_held_to_its_bound_not_delivered(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-human-typing-kept:
        # the line stays unsent, so the send ends 75, naming the agent and why,
        # never the text itself.
        r = self.say_at("claude", claude_screen("❯\u00a0what is in fl"))
        self.assertEqual(r.returncode, 75)
        self.assertEqual(r.stderr, "herdr-say: a1: its prompt holds unsent text; message held until it is clear\n"
                                   "herdr-say: a1: its prompt still holds unsent text; not delivered, retry once it is clear\n")
        self.assertEqual(len(self.slept()), 3)
        self.assertNotIn("agent prompt", self.calls())

    def test_say_holds_a_resend_too_while_the_prompt_holds_unsent_text(self):
        # spec/domains/herdr-transport.spec.html#transport-say-typing: the human
        # starts typing while the send waits out a rate limit.
        screen = self.screen(claude_screen("❯\u00a0"))
        clear = self.screen(claude_screen("❯\u00a0"), "clear")
        typed = self.screen(claude_screen("❯\u00a0what is in fl"), "typed")
        r = self.say_to_claude("rate_limit", "ok", FAKE_PROMPT=str(screen), on_wait=(
            f'echo "wait $1" >>"{self.log}"; case $1 in 60) cp "{typed}" "{screen}" ;; 2) cp "{clear}" "{screen}" ;; esac'))
        self.assertEqual(r.returncode, 0, r.stderr)
        steps = re.findall(r"^wait (?:60|2)$|^delivered", self.calls(), re.M)
        self.assertEqual(steps, ["delivered", "wait 60", "wait 2", "delivered"])

    def test_say_to_an_agent_blocked_on_a_dialog_is_not_held_as_unsent_text(self):
        # spec/domains/herdr-transport.spec.html#transport-say-typing: its
        # dialog's choice stands where a prompt would, and Herdr refuses the send.
        for cli, text in (("claude", claude_screen("❯\u00a01. Yes", "  2. No")), ("codex", codex_screen("1. Yes", "  2. No"))):
            r = self.say_at(cli, text, "blocked", FAKE_PROMPT_BLOCKED="1")
            self.assertEqual((r.returncode, r.stderr), (75, "herdr-say: a1 is blocked on interactive input; not delivered\n"))
            self.assertEqual(self.slept(), [])

    def test_say_presses_enter_on_a_stalled_prompt_only_when_it_holds_the_message(self):
        # spec/domains/herdr-transport.spec.html#transport-say-typing: a human's
        # text there would be submitted. The message itself may show wrapped,
        # or, pasted long, as Claude's placeholder.
        for i, (held, keys) in enumerate((
                (["❯\u00a0what is in fl"], 0), (["❯\u00a0review ANN-1 and al"], 0),
                (["❯\u00a0review", "  ANN-1"], 1), (["❯\u00a0[Pasted text #1 +20 lines]"], 1))):
            with self.subTest(held=held):
                screen = self.screen(claude_screen("❯\u00a0"))
                self.screen(claude_screen(*held), "screen.after")
                r = self.say_to_claude("ok", pane=f"w{i}:p1", FAKE_PROMPT_STALLED="screen", FAKE_PROMPT=str(screen))
                self.assertEqual(r.returncode, 1)
                self.assertRegex(r.stderr, r"^herdr-say: implementer-ann-1: message never taken in\b[^\n]*\n$")
                self.assertEqual(self.calls().count("send-keys"), keys)
                self.log.unlink()

    def test_say_counts_a_stalled_prompt_an_agy_agent_shows_queued_delivered(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-stalled-agy-queued:
        # Herdr reads a working AGY agent as done once it queues the message.
        # Its row may show the message cut; a stall whose message is not
        # queued, its transcript alone quoting it, still fails.
        for above, rc in (((AGY_QUEUED.format("review ANN-1"),), 0), ((AGY_QUEUED.format("review A…"),), 0),
                          (("▸ review", "  ANN-1 (alt+m to send immediately)"), 0),
                          ((AGY_QUEUED.format("another message"),), 1), ((AGY_QUEUED.format("review ANN-1"), ""), 1), ((), 1)):
            with self.subTest(above=above):
                self.screen(agy_screen(">", above=above), "screen.after")
                r = self.say_at("agy", agy_screen(">"), "done", FAKE_PROMPT_STALLED="screen")
                self.assertEqual(r.returncode, rc, r.stderr)
                self.assertEqual("agent_prompt_stalled" in r.stderr, rc == 1)
                self.assertEqual(self.calls().count("agent prompt"), 1)

    def test_say_judges_a_slash_command_by_the_record_claude_makes_of_it(self):
        # Claude records /goal ARGS as its name and args in tags, so a /goal
        # whose turn dies on a rate limit is sent again like any message.
        r = self.say_to_claude("rate_limit", "ok", message="/goal ship ANN-1")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(self.sends("implementer-ann-1", "/goal ship ANN-1"), 2)

    def test_say_resends_to_a_resumed_worker_whose_turn_died_on_a_rate_limit(self):
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        r = self.say_to_claude("rate_limit", "ok", target="w1:p7", HERDR_WORKSPACE_ID="w1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        self.assertEqual(self.sends("w1:p1"), 2)

    def test_say_resends_through_the_resume_to_a_worker_parked_during_its_wait(self):
        # spec/domains/herdr-transport.spec.html#acceptance-say-rate-limit-parked:
        # the worker is parked while the send waits out a rate limit, so the
        # re-send resumes it, in its pane, as a first send to a parked worker
        # does. The park ends the worker's Claude, the one session record's.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w1:p1", name="implementer-ann-1", role="implementer")
        self.panes.write_text("w1:p1\n")
        log = self.session_dir() / "lanes/ann45.handoffs.jsonl"
        held = log.rename(log.with_suffix(".held"))
        park = (f'[ ! -e "{held}" ] || {{ mv "{held}" "{log}"; echo implementer-ann-1 >"{self.gone_file}"; '
                'c=$(jq -r .pid "$HOME"/.claude/sessions/*.json); kill -KILL $c; '
                'while ps -o stat= -p $c | grep -qv Z; do :; done; }')
        r = self.say_to_claude("rate_limit", "ok", on_wait=park, HERDR_WORKSPACE_ID="w1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        argv = self.start_argv()
        self.assertEqual(argv[2:7], ["implementer-ann-1", "--kind", "claude", "--pane", "w1:p1"])
        self.assertEqual(argv[-8:], ["--agent", "implementer", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertNotIn("tab create", self.calls())
        self.assertEqual((self.sends("implementer-ann-1"), self.sends("w1:p1")), (2, 1))

    def session_dir(self, session=None):
        # octo-lite's state dir of Herdr session session, else the caller's.
        session = session or self.env.get("HERDR_SESSION")
        state = Path(self.env["XDG_STATE_HOME"]) / "octo-lite"
        return state / "sessions" / session if session else state

    def parked_line(self, lane, at="2026-10-14T10:00:00Z", session=None, **fields):
        lanes = self.session_dir(session) / "lanes"
        lanes.mkdir(parents=True, exist_ok=True)
        line = {"at": at, "kind": "parked", "cwd": str(self.cwd), "session": "s-1", **fields}
        with open(lanes / f"{lane}.handoffs.jsonl", "a") as f:
            f.write(json.dumps(line) + "\n")

    def lane_lines(self, lane):
        log = self.session_dir(None) / "lanes" / f"{lane}.handoffs.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()]

    def assert_resumed_line(self, lane, name, pane):
        # acceptance-park-wake-line: one resumed line, the last of the log its
        # parked line is in (octo-lite.spec.html#handoff-kind-resumed).
        lines = self.lane_lines(lane)
        self.assertEqual([line["kind"] for line in lines].count("resumed"), 1)
        self.assertRegex(lines[-1].pop("at"), r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
        self.assertEqual(lines[-1], {"kind": "resumed", "pane": pane, "name": name})

    def test_say_resumes_a_parked_worker_in_the_callers_space(self):
        self.dialog.write_text("none\n")
        self.parked_line("ann45", at="2026-10-14T09:00:00Z", pane="w1:p7",
                         name="implementer-ann-1", role="implementer", session="s-old")
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        r = self.say("w1:p7", "hi", HERDR_WORKSPACE_ID="w3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        argv = self.start_argv()
        self.assertEqual(argv[2], "implementer-ann-1")
        self.assertEqual(argv[-8:], ["--agent", "implementer", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertIn("tab create --workspace w3 ", self.calls())
        self.assertIn("agent prompt w1:p1 hi", self.calls())
        self.assert_resumed_line("ann45", "implementer-ann-1", "w1:p1")

    def test_a_resume_runs_on_the_box_model_setting_and_its_lines_name_it(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-resume-model,
        # transport-resume (ANN-2591): the parked worker's session last ran on
        # sonnet, and Claude given no model resumes a session on that one.
        # The box's settings name opus, then name no model, then are gone:
        # the resume passes the setting's model, else Claude's default, and
        # herdr-spawn's line and herdr-say's name it.
        settings = Path(self.env["HOME"]) / ".claude/settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        project = Path(self.env["HOME"]) / ".claude/projects/-p-s-1"
        project.mkdir(parents=True, exist_ok=True)
        for text, model in (('{"model": "opus"}', "opus"), ('{"theme": "dark"}', "default"), (None, "default")):
            with self.subTest(settings=text):
                settings.write_text(text) if text else settings.unlink()
                self.log.unlink(missing_ok=True)
                self.dialog.write_text("none\n")
                self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
                self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
                (project / "s-1.jsonl").write_text(json.dumps({
                    "type": "assistant", "isSidechain": False, "timestamp": "2026-12-16T21:00:00.000Z",
                    "message": {"model": "claude-sonnet-4-5", "content": [{"type": "text", "text": "done"}]}}) + "\n")
                r = self.say_to_claude("ok", target="w1:p7", message="hi", HERDR_WORKSPACE_ID="w1")
                self.assertEqual((r.returncode, r.stdout), (0, f"pane=w1:p1 model={model}\n"), r.stderr)
                args = self.claude_args()
                self.assertEqual(args[args.index("--resume"):],
                                 ["--resume", "s-1", "--model", model, "--system-prompt-snapshot", "off"])
                r = self.spawn(("--resume", "s-1"))
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertRegex(r.stdout, rf" operating_model=none model={model}\n$")

    def test_say_resumes_a_parked_worker_past_lines_that_are_not_json(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-bad-line,
        # acceptance-park-bad-line-named: another lane's log holds lines that
        # are not one JSON object, each skipped and named once by its log and
        # number; the worker still resumes.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.parked_line("ann46", pane="w2:p3", name="implementer-ann-2", role="implementer")
        bad = self.session_dir() / "lanes/ann46.handoffs.jsonl"
        with open(bad, "a") as f:
            f.write("tab=w2:t3 tab_close_rc=0 killed=1\n[]\n")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        r = self.say("implementer-ann-1", "hi", HERDR_WORKSPACE_ID="w1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        skipped = "".join(f"herdr-say: {bad}: line {n} is not a JSON object; skipped\n" for n in (2, 3))
        self.assertRegex(r.stderr, rf"\A{re.escape(skipped)}{self.NONE_HANDED}\Z")
        argv = self.start_argv()
        self.assertEqual(argv[2], "implementer-ann-1")
        self.assertEqual(argv[-8:], ["--agent", "implementer", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])

    def test_parked_lookup_numbers_a_cut_off_last_line_in_its_own_log(self):
        # handoff-lines-json: a log's last line cut off before its newline is
        # named by its own number, and hides no line of the next log.
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        cut = self.session_dir() / "lanes/ann45.handoffs.jsonl"
        with open(cut, "a") as f:
            f.write('{"at": "2026-10-14T11')
        named = f"herdr-say: {cut}: line 2 is not a JSON object; skipped\n"
        r = self.say("--parked", "implementer-ann-1")
        self.assertEqual((r.returncode, json.loads(r.stdout)["pane"], r.stderr), (0, "w1:p7", named))
        self.parked_line("ann46", pane="w2:p3", name="implementer-ann-2", role="implementer")
        r = self.say("--parked", "implementer-ann-2")
        self.assertEqual((r.returncode, json.loads(r.stdout)["pane"], r.stderr), (0, "w2:p3", named))

    def test_a_parked_line_appended_after_a_cut_off_one_is_read_whole(self):
        # spec/domains/octo-lite.spec.html#handoff-lines-json: the line after a
        # cut-off one lands on it. The piece cut off is named once, and a line
        # that lacked only its newline loses nothing, nor does a line quoting
        # another's start.
        log = self.session_dir() / "lanes/ann45.handoffs.jsonl"
        log.parent.mkdir(parents=True)
        before = '{"at": "2026-10-14T09:00:00Z", "kind": "note"}\n'
        named = f"herdr-say: {log}: line 2 is not a JSON object; skipped\n"
        whole = json.dumps({"at": "2026-10-14T09:30:00Z", "kind": "parked", "pane": "w1:p9", "name": "helper-ann-1"})
        for cut, said in (('{"at": "2026-10-14T09', named), ('{"kind": "gate", "why": "cut {\\"at\\": o', named), (whole, "")):
            with self.subTest(cut=cut):
                log.write_text(before + cut)
                self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role='a role quoting {"at": 1}')
                r = self.say("--parked", "implementer-ann-1")
                self.assertEqual((r.returncode, r.stderr), (0, said))
                self.assertEqual((json.loads(r.stdout)["pane"], json.loads(r.stdout)["role"]), ("w1:p7", 'a role quoting {"at": 1}'))
        r = self.say("--parked", "helper-ann-1")
        self.assertEqual((r.returncode, json.loads(r.stdout)["pane"]), (0, "w1:p9"))

    def test_say_resumes_a_parked_worker_whose_line_names_no_role(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-no-role,
        # transport-resume (ANN-1347): the line's role is the only one, none
        # here, so Claude resumes with no --agent; its pane is gone.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w1:p7", name="code-reviewer-ann-1")
        self.gone_file.write_text("w1:p7\ncode-reviewer-ann-1\n")
        r = self.say("w1:p7", "hi", HERDR_WORKSPACE_ID="w1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        self.assertEqual(self.claude_args(), ["--name", "code-reviewer-ann-1", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])

    def test_say_resumes_a_parked_agent_in_the_pane_herdr_still_has(self):
        # acceptance-pane-for-life-rule, acceptance-park-wake,
        # acceptance-park-worker, acceptance-park-wake-record,
        # transport-wake-parked: a worker by its name and an owner by its
        # pane, each resumed in the pane it was parked from, under its name and
        # the line's role; no tab or space is created.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w3:p7", name="implementer-ann-1", role="implementer")
        self.parked_line("ann46", pane="w9:p2", role="orchestrator")
        self.panes.write_text("w3:p7\nw9:p2\n")
        self.gone_file.write_text("w3:p7\nimplementer-ann-1\nw9:p2\nann46\n")
        for lane, target, name, pane, role in (("ann45", "implementer-ann-1", "implementer-ann-1", "w3:p7", "implementer"),
                                               ("ann46", "w9:p2", "ann46", "w9:p2", "orchestrator")):
            r = self.say(target, "what are you waiting on?", HERDR_WORKSPACE_ID="w1")
            self.assertEqual((r.returncode, r.stdout), (0, f"pane={pane} model=default\n"), r.stderr)
            argv = self.start_argv()
            self.assertEqual(argv[2:7], [name, "--kind", "claude", "--pane", pane])
            self.assertEqual(self.claude_args(), ["--name", name, "--agent", role, "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
            self.assertIn(f"agent prompt {pane} what are you waiting on?", self.calls())
            self.assert_resumed_line(lane, name, pane)
        self.assertNotRegex(self.calls(), r"(tab|workspace) create")

    def test_say_writes_the_resumed_line_before_the_message_goes(self):
        # transport-wake-parked: the resumed agent refuses the message, which
        # ends the send there, its line written already.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        self.blocked_file.write_text("w1:p1 hi\n")
        r = self.say("w9:p2", "hi")
        self.assertEqual((r.returncode, r.stdout), (75, "pane=w1:p1 model=default\n"), r.stderr)
        self.assert_resumed_line("ann45", "ann45", "w1:p1")

    def test_a_resumed_line_it_cannot_write_is_named_and_holds_no_message_back(self):
        # transport-wake-parked.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        log = self.session_dir(None) / "lanes/ann45.handoffs.jsonl"
        log.chmod(0o444)
        r = self.say("w9:p2", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"herdr-say: w9:p2: its resumed line was not written to {log}\n", r.stderr)
        self.assertIn("agent prompt w1:p1 hi", self.calls())
        self.assertEqual([line["kind"] for line in self.lane_lines("ann45")], ["parked"])

    def test_a_failed_resume_fails_the_send_naming_it_never_as_a_rate_limit(self):
        # acceptance-park-resume-fails (ANN-1975): the resumed Claude never
        # becomes ready, which herdr-spawn ends with 69; the send exits 1,
        # so its sender sends it again.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w3:p7", name="implementer-ann-1", role="implementer")
        self.panes.write_text("w3:p7\n")
        self.gone_file.write_text("w3:p7\nimplementer-ann-1\n")
        r = self.say("implementer-ann-1", "hi", FAKE_NEVER_READY="1", HERDR_SPAWN_READY_RETRIES="1")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-1], "herdr-say: implementer-ann-1: its resume failed; not sent")
        self.assertEqual(self.calls().count("agent prompt "), 1, "it sent past the failed resume")
        self.assertEqual([line["kind"] for line in self.lane_lines("ann45")], ["parked"])

    def test_say_resumes_a_parked_owner_in_a_new_lane_space(self):
        # A line without name is the owner under the lane's name.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        r = self.say("w9:p2", "what are you waiting on?")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "pane=w1:p1 model=default\n")
        self.assertIn(f"workspace create --label ann45 --cwd {self.cwd} --no-focus", self.calls())
        argv = self.start_argv()
        self.assertEqual(argv[2], "ann45")
        self.assertEqual(argv[-8:], ["--agent", "orchestrator", "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertIn("agent prompt w1:p1 what are you waiting on?", self.calls())
        self.assert_resumed_line("ann45", "ann45", "w1:p1")

    def test_say_sends_to_a_resumed_owner_once_its_claude_takes_input(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-wake (ANN-1946):
        # Herdr reports a resumed Claude idle while it still boots, and a
        # message typed then stays in its prompt unsubmitted. The send waits
        # until the Claude takes input, and the owner processes the message.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        replies = Path(self.tmp.name) / "replies"
        replies.write_text("ok\n")
        r = self.say("w9:p2", "PR merged: close out", FAKE_CLAUDE_BOOT="2", FAKE_REPLIES=str(replies),
                     FAKE_TRANSCRIPT=f"{self.env['HOME']}/.claude/projects/-p-s-1/s-1.jsonl")
        self.assertEqual((r.returncode, r.stdout), (0, "pane=w1:p1 model=default\n"), r.stderr)
        self.assertRegex(r.stderr, rf"\A{self.NONE_HANDED}\Z")
        self.assertEqual(self.calls().count("delivered w1:p1 PR merged: close out"), 1)

    def say_to_resumed(self, *goals):
        # herdr-say hi to a worker parked from pane w1:p7, which Herdr no longer
        # has, so it resumes in pane w1:p1, replying ok to each send. Its
        # session's transcript holds a goal_status for each of goals,
        # (condition, end), the last its latest, ended as end names (met,
        # failed) or not, compact as Claude writes it. Returns each message
        # sent to w1:p1, in order, and herdr-say's stderr.
        self.log.unlink(missing_ok=True)
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        project = Path(self.env["HOME"]) / ".claude/projects/-p-s-1"
        project.mkdir(parents=True, exist_ok=True)
        (project / "s-1.jsonl").write_text("".join(json.dumps({
            "type": "attachment", "isSidechain": False, "attachment": {
                "type": "goal_status", "met": end == "met", "condition": condition,
                **({"failed": True} if end == "failed" else {})}}, separators=(",", ":")) + "\n"
            for condition, end in goals))
        r = self.say_to_claude("ok", "ok", target="w1:p7", message="hi", HERDR_WORKSPACE_ID="w1")
        self.assertEqual((r.returncode, r.stdout), (0, "pane=w1:p1 model=default\n"), r.stderr)
        return re.findall(r"^agent prompt w1:p1 (.*) --wait ", self.calls(), re.M), r.stderr

    def test_say_gives_a_resumed_agent_its_latest_goal_after_the_message_met_or_not(self):
        # spec/domains/herdr-transport.spec.html#acceptance-goal-resume,
        # transport-wake-parked: a goal its wait met is its outcome still.
        for end in (None, "met"):
            with self.subTest(end=end):
                prompts, _ = self.say_to_resumed(("an older goal", "failed"), ("ship ANN-1", end))
                self.assertEqual(prompts, ["hi", "/goal ship ANN-1"])

    def test_say_resumes_an_agent_with_no_goal_when_claude_judged_its_goal_failed_or_it_had_none(self):
        # spec/domains/herdr-transport.spec.html#acceptance-goal-resume-failed.
        for goals in ([("an older goal", None), ("ship ANN-1", "failed")], []):
            with self.subTest(goals=goals):
                self.assertEqual(self.say_to_resumed(*goals)[0], ["hi"])

    def test_say_exits_0_on_a_delivered_message_when_its_goal_send_fails(self):
        # spec/domains/herdr-transport.spec.html#transport-wake-parked: the
        # message is delivered, so no sender sends it again; the resumed agent
        # refuses only its goal.
        self.blocked_file.write_text("w1:p1 /goal ship ANN-1\n")
        prompts, err = self.say_to_resumed(("ship ANN-1", None))
        self.assertEqual(prompts, ["hi", "/goal ship ANN-1"])
        self.assertIn("goal send to w1:p1 failed", err)

    def test_a_second_message_to_a_resumed_owner_starts_no_second_copy(self):
        # spec/domains/herdr-transport.spec.html#acceptance-park-wake-once: the
        # old pane is gone, its name is live.
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\n")
        r = self.say("w9:p2", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("agent start", self.calls())
        self.assertIn("agent prompt ann45 hi", self.calls())

    def archive_box(self, link=True):
        # An installed box whose spawn and say run from a clone holding the
        # archive stand-ins, its archive a folder it links when link. Returns
        # the archive.
        clone = Path(self.tmp.name) / "clone"
        for part in (SPAWN.parent, STATE.parent, PART.parent):
            shutil.copytree(part, clone / part.relative_to(ROOT))
        for name, text in (("octo-lite-archive", FAKE_ARCHIVE), ("octo-lite-lock", FAKE_LOCK)):
            (clone / "scripts" / name).write_text(text)
            (clone / "scripts" / name).chmod(0o755)
        self.root = clone
        self.env["ARCHIVE_RUNS"] = str(Path(self.tmp.name) / "archive-runs")
        self.addCleanup(end_claudes, Path(self.env["ARCHIVE_RUNS"]))
        self.box_with_onboarding()
        archive = Path(self.tmp.name) / "bucket"
        archive.mkdir()
        if link:
            (Path(self.env["XDG_STATE_HOME"]) / "octo-lite/archive").symlink_to(archive)
        self.dialog.write_text("none\n")
        return archive

    def archive_runs(self, started=0):
        # The runs so far, once at least `started` have listed their pids and
        # no process names the archive run in its argv, as one does from its
        # start till it has listed its own. The end alone tells nothing: while
        # a run execs its environment reads empty, so it may not be seen.
        file = Path(self.env["ARCHIVE_RUNS"])
        runs = lambda: file.read_text().split() if file.exists() else []
        if started:
            self.until(lambda: len(runs()) >= started, "a run never started")
            self.until(lambda: not progress.tagged(self.mark, "octo-lite-archive"), "a run never listed its pid")
        return runs()

    def test_spawns_start_the_archive_run_once_a_day_apart_from_them(self):
        # spec/domains/disk.spec.html#acceptance-disk-archive-daily,
        # archive-run, herdr-transport.spec.html#transport-spawn-current: lane
        # owners spawn four agents at once on a box whose archive log is
        # missing, then one more that day, then one a day later. One run starts
        # each day, under the box lock on one CPU; running on for minutes, it
        # keeps no spawn waiting, nor one queued on the onboarding file's lock.
        self.archive_box()
        log = Path(self.env["XDG_STATE_HOME"]) / "octo-lite/archive.log"
        spawns = [subprocess.Popen(
            [str(self.root / SPAWN.relative_to(ROOT)), "--workspace", "w1", "--name", f"a{n}", "--label", "L",
             "--cwd", str(self.cwd), "--role", "r", "--", "claude"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env) for n in range(4)]
        for p in spawns:
            self.addCleanup(p.kill)
            progress.ended(p, "a spawn never ended")
            self.assertEqual(p.returncode, 0, p.communicate()[1])
        self.assertEqual(len(self.archive_runs(started=1)), 1)
        lock = re.findall(r"^octo-lite-lock (.*)$", self.calls(), re.M)
        self.assertEqual(len(lock), 1, lock)
        self.assertRegex(lock[0], r"^--cores 1 \S*/scripts/octo-lite-archive$")
        for a_day_later, runs in ((False, 1), (True, 2)):
            if a_day_later:
                os.utime(log, (time.time() - 25 * 3600,) * 2)
            r = self.spawn()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(self.archive_runs(started=runs)), runs, "one run a day")

    def test_a_box_without_an_archive_starts_no_run_and_restores_nothing(self):
        # spec/domains/disk.spec.html#acceptance-disk-archive-none,
        # install.spec.html#acceptance-update-keeps-box: a box set up before
        # the archive spawns a worker and resumes one whose transcript it no
        # longer holds; each starts as before, and no run or restore starts.
        self.archive_box(link=False)
        for extra in ([], ["--resume", "s-1"]):
            r = self.spawn(extra)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_args(), ["--name", "a1", "--agent", "r", "--resume", "s-1",
                                              "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertNotRegex(self.calls(), r"octo-lite-lock|restore")
        self.assertFalse((Path(self.env["XDG_STATE_HOME"]) / "octo-lite/archive.log").exists())
        self.assertEqual(self.archive_runs(), [])

    def test_a_parked_worker_resumes_in_its_pane_with_the_transcript_its_archive_holds(self):
        # spec/domains/disk.spec.html#acceptance-disk-archive-resume,
        # archive-restore, archive-rules (herdr-transport.spec.html
        # #acceptance-in-pane-rule, acceptance-pane-for-life-rule,
        # acceptance-goal-wait-rule): the archive run moved a parked worker's
        # transcript; its owner's message restores it before Claude starts in
        # the worker's pane, with its whole conversation and its goal, and is
        # delivered.
        archived = self.archive_box() / ".claude/projects/-p-s-1/s-1.jsonl"
        archived.parent.mkdir(parents=True)
        conversation = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in (
            {"type": "user", "isSidechain": False, "message": {"role": "user", "content": "take ANN-1"}},
            {"type": "attachment", "isSidechain": False,
             "attachment": {"type": "goal_status", "met": False, "condition": "ship ANN-1"}}))
        archived.write_text(conversation)
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.panes.write_text("w1:p7\n")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        r = self.say_to_claude("ok", "ok", pane="w1:p7", message="hi", parked=True)
        self.assertEqual((r.returncode, r.stdout), (0, "pane=w1:p7 model=default\n"), r.stderr)
        calls = self.calls()
        self.assertLess(calls.index("restore s-1\n"), calls.index("agent start "))
        self.assertNotRegex(calls, r"(tab|workspace) create")
        self.assertEqual(self.claude_args(), ["--name", "implementer-ann-1", "--agent", "implementer",
                                              "--resume", "s-1", "--model", "default", "--system-prompt-snapshot", "off"])
        self.assertEqual(re.findall(r"^agent prompt w1:p7 (.*) --wait ", calls, re.M), ["hi", "/goal ship ANN-1"])

    def test_a_resume_in_neither_place_fails_the_send_leaving_nothing(self):
        # spec/domains/disk.spec.html#acceptance-disk-archive-resume-gone,
        # archive-restore: a parked worker's transcript is deleted from the box
        # and the archive; its owner's message fails, its error naming the
        # session and the worker, that its transcript is in neither place, as
        # the restore says, that its restore and its resume failed, and the
        # spawn made nothing.
        self.archive_box()
        self.parked_line("ann45", pane="w1:p7", name="implementer-ann-1", role="implementer")
        self.gone_file.write_text("w1:p7\nimplementer-ann-1\n")
        r = self.say("implementer-ann-1", "hi", HERDR_WORKSPACE_ID="w1")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.splitlines()[-3:],
                         ["octo-lite-archive: s-1 is neither on the box nor in the archive",
                          "herdr-spawn: session s-1: its restore from the archive failed; not resumed",
                          "herdr-say: implementer-ann-1: its resume failed; not sent"])
        self.assertNotRegex(self.calls(), r"(tab|workspace) create|agent start")
        self.assertFalse(self.scratch.exists())

    def test_a_resume_after_a_run_stopped_mid_move_gets_the_whole_transcript(self):
        # spec/domains/disk.spec.html#acceptance-disk-archive-stopped,
        # archive-check: a run killed mid-move left a transcript copied to the
        # archive and still on the box, or moved there with its folder still
        # on the box. Each resume gets the whole transcript, restored only
        # where the box holds no file of it.
        archive = self.archive_box()
        projects = Path(self.env["HOME"]) / ".claude/projects/-p"
        for sid, on_box in (("s-copied", True), ("s-moved", False)):
            with self.subTest(sid=sid):
                self.log.unlink(missing_ok=True)
                (archive / ".claude/projects/-p").mkdir(parents=True, exist_ok=True)
                (archive / f".claude/projects/-p/{sid}.jsonl").write_text(f'{{"sessionId":"{sid}"}}\n')
                (projects / sid / "subagents").mkdir(parents=True)
                if on_box:
                    (projects / f"{sid}.jsonl").write_text(f'{{"sessionId":"{sid}"}}\n')
                r = self.spawn(["--resume", sid])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(f"restore {sid}" in self.calls(), not on_box)

    def test_a_resume_that_starts_the_run_keeps_its_transcript_on_the_box(self):
        # spec/domains/disk.spec.html#archive-transcripts, archive-run: a
        # resume of a session parked 6 days, its transcript on the box, starts
        # the day's run, the real one, which ends before Claude starts and
        # writes its session record. The run leaves the transcript Claude
        # resumes from.
        self.archive_box(link=False)
        shutil.copy(ROOT / "scripts/octo-lite-archive", self.root / "scripts/octo-lite-archive")
        mount = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(mount.cleanup)
        state = Path(self.env["XDG_STATE_HOME"]) / "octo-lite"
        (state / "archive").symlink_to(mount.name)
        transcript = Path(self.env["HOME"]) / ".claude/projects/-p/s-1.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{"sessionId":"s-1"}\n')
        os.utime(transcript, (time.time() - 6 * 86400,) * 2)
        gate = Path(self.tmp.name) / "gate"
        spawn = subprocess.Popen(
            [str(self.root / SPAWN.relative_to(ROOT)), "--workspace", "w1", "--name", "a1", "--label", "L",
             "--cwd", str(self.cwd), "--role", "r", "--resume", "s-1", "--", "claude"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**self.env, "FAKE_START_GATE": str(gate)})
        self.addCleanup(spawn.kill)
        log = state / "archive.log"
        self.until(lambda: log.exists() and "moved" in log.read_text(), "the run never ended")
        gate.touch()
        progress.ended(spawn, "the resume never ended")
        self.assertEqual(spawn.returncode, 0, spawn.communicate()[1])
        self.assertTrue(transcript.is_file())
        self.assertIn("moved the transcripts of 0 sessions", log.read_text())

    def test_say_never_resumes_a_lane_parked_in_another_session(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-wake: the
        # parked owner is in the caller's session.
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        r = self.say("w9:p2", "hi", HERDR_SESSION="s2")
        self.assertNotIn(r.returncode, (0, 75))
        self.assertNotIn("agent start", self.calls())
        self.assertNotIn("workspace create", self.calls())
        self.assertEqual(self.say("--parked", "w9:p2").returncode, 0)
        self.parked_line("ann46", pane="w8:p1", session="s2")
        self.assertEqual(self.say("--parked", "w8:p1").returncode, 1)
        self.assertEqual(self.say("--parked", "w8:p1", HERDR_SESSION="s2").returncode, 0)

    # --- ask -------------------------------------------------------------
    # spec/domains/herdr-transport.spec.html#transport-ask, octo-lite
    # #handoff-kind-gate, #acceptance-gate-asked-sent-only: herdr-ask sends a
    # lane's ask to the operator pane and appends its asked gate line from the
    # same call, so the line records only a send that went out.

    FIELDS = {"gate": "spec review", "link": "https://review.example.net/ann1/", "verb": "Review",
              "why": "The spec is shaped.", "evidence": "Checks passed: https://ci.example.net/1",
              "answers": [{"answer": "Accept spec", "line": "Accepts the spec and starts the build."}]}
    MESSAGE = "Spec review: https://review.example.net/ann1/ (Review)"

    def ask(self, *args, **env):
        return subprocess.run(
            [str(self.root / ASK.relative_to(ROOT)), *args], capture_output=True, text=True, env={**self.env, **env}
        )

    def asked(self, lane="ann1"):
        # The lane's hand-off log of the caller's session, where herdr-ask appends.
        self.operator("w5:p2")
        log = self.session_dir() / "lanes" / f"{lane}.handoffs.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        return log

    def test_ask_whose_send_fails_appends_no_line_and_names_the_ask_not_sent(self):
        # varelaseb/octo-lite#463: an ask held or refused before it went out
        # left an asked line the board showed as needing the human. The send
        # that fails leaves the log as it was, a missing log uncreated, and
        # exits as herdr-say does, naming the ask as not sent.
        log = self.asked()
        fields = json.dumps(self.FIELDS)
        r = self.ask("ann1", fields, self.MESSAGE, FAKE_PROMPT_BLOCKED="1")
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertIn("not sent", r.stderr)
        self.assertFalse(log.exists())
        r = self.ask("ann1", fields, self.MESSAGE, FAKE_PROMPT_NOT_FOUND="1")
        self.assertEqual(r.returncode, self.say("w5:p2", self.MESSAGE, FAKE_PROMPT_NOT_FOUND="1").returncode)
        self.assertNotIn(r.returncode, (0, 75))
        self.assertIn("not sent", r.stderr)
        self.assertFalse(log.exists())
        before = '{"at": "2026-12-10T18:00:00Z", "kind": "integration", "commit": "abc"}\n'
        log.write_text(before)
        r = self.ask("ann1", fields, self.MESSAGE, FAKE_PROMPT_BLOCKED="1")
        self.assertEqual(r.returncode, 75, r.stderr)
        self.assertEqual(log.read_text(), before)

    def test_ask_sent_by_herdr_say_appends_one_line_naming_the_send(self):
        log = self.asked()
        r = self.ask("ann1", json.dumps(self.FIELDS), self.MESSAGE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"agent prompt w5:p2 {self.MESSAGE} ", self.log.read_text())
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        line = json.loads(lines[0])
        self.assertRegex(line.pop("at"), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(line.pop("sent"), "herdr-say w5:p2")
        self.assertEqual(line, {**self.FIELDS, "kind": "gate", "event": "asked"})

    def test_ask_sent_natively_appends_the_line_and_prompts_nothing(self):
        log = self.asked()
        log.write_text('{"at": "2026-12-10T18:00:00Z", "kind": "integration", "commit": "abc"}\n')
        r = self.ask("--sent", "ann1", json.dumps(self.FIELDS))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.log.exists(), "nothing may be prompted")
        lines = [json.loads(l) for l in log.read_text().splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["sent"], "native w5:p2")
        self.assertEqual((lines[1]["kind"], lines[1]["event"], lines[1]["gate"]), ("gate", "asked", "spec review"))

    def test_ask_gives_each_question_an_id_of_its_own_and_no_other_gate_one(self):
        # transport-ask, acceptance-gate-answer-own-ask: both forms, however
        # close together, unless the fields carry a question's id already.
        log = self.asked()
        question = {**self.FIELDS, "gate": "answer", "verb": "Answer"}
        for fields in (question, {**question, "ask": "q1"}, self.FIELDS, {**self.FIELDS, "gate": "merge"}):
            for args in (("ann1", json.dumps(fields), self.MESSAGE), ("--sent", "ann1", json.dumps(fields))):
                r = self.ask(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
        asks = [json.loads(line).get("ask") for line in log.read_text().splitlines()]
        for ask in asks[:2]:
            self.assertRegex(ask or "", r"^[0-9a-f]{8}$")
        self.assertNotEqual(asks[0], asks[1])
        self.assertEqual(asks[2:], ["q1", "q1", None, None, None, None])

    def test_ask_after_a_line_cut_off_before_its_end_starts_a_line_of_its_own(self):
        # handoff-lines-json: so every reader sees the ask.
        log = self.asked()
        log.write_text('{"at": "2026-12-10T18:00:00Z", "kind": "integ')
        r = self.ask("--sent", "ann1", json.dumps(self.FIELDS))
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = log.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[1])["event"], "asked")

    def test_ask_refuses_fields_without_gate_link_or_verb_or_a_message_without_the_link(self):
        log = self.asked()
        refused = [json.dumps({k: v for k, v in self.FIELDS.items() if k != field}) for field in ("gate", "link", "verb")]
        refused += ["[1]", "not json", json.dumps(self.FIELDS) + " " + json.dumps(self.FIELDS)]
        for fields in refused:
            for args in (("ann1", fields, self.MESSAGE), ("--sent", "ann1", fields)):
                r = self.ask(*args)
                self.assertEqual(r.returncode, 64, (args, r.stderr))
        r = self.ask("ann1", json.dumps(self.FIELDS), "Spec review is ready (Review)")
        self.assertEqual(r.returncode, 64, r.stderr)
        self.assertIn(self.FIELDS["link"], r.stderr)
        self.assertEqual(self.ask("ann1", json.dumps(self.FIELDS)).returncode, 64)
        self.assertFalse(self.log.exists(), "nothing may be prompted")
        self.assertFalse(log.exists())

    # --- await -----------------------------------------------------------

    def awaits(self, *args, **env):
        # herdr-await run by the owner in pane w5:p2 of its own tab, which a
        # cleanup reaps with whatever the wait left running. The pane holds no
        # Claude session unless the test starts one (claude_caller).
        tab = f"w5:t-{uuid.uuid4()}"
        self.addCleanup(self.reap, tab)
        p = subprocess.Popen([str(AWAIT), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env={**self.env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab,
                                  "HERDR_WORKSPACE_ID": "w5", **env})
        self.addCleanup(lambda: (p.kill(), p.communicate()))
        self.progressing(tab, lambda: p.poll() is not None, "herdr-await never returned")
        out, err = p.communicate()
        return types.SimpleNamespace(returncode=p.returncode, stdout=out, stderr=err, tab=tab)

    def reap(self, tab):
        progress.end(f"HERDR_TAB_ID={tab}")

    def tagged_pids(self, tab, argv=""):
        # Live processes carrying HERDR_TAB_ID=tab whose argv holds argv.
        return progress.tagged(f"HERDR_TAB_ID={tab}", argv)

    def claude_caller(self):
        # A live Claude session in the caller's pane w5:p2, its process in a
        # tab of its own, so a wait's processes are told apart from it.
        self.claude("w5:p2", "w5:t-claude", "w5", "s-op", agent=None)

    def delivered(self, pane):
        # The message herdr-await delivered to pane, or None; a wake the
        # caller refused is no wake. A wake that must not come is asserted
        # none once a later step of the wait, or its end, shows it was not sent.
        m = re.search(rf"^delivered {pane} (herdr-await: .*)$", self.calls(), re.M)
        return m and m.group(1)

    def woken(self, tab, pane="w5:p2"):
        # The wake the wait in tab delivered to its caller's pane, waited on
        # by the wait's progress.
        return self.progressing(tab, lambda: self.delivered(pane), "no wake")

    def test_await_sends_the_work_then_wakes_its_caller_naming_the_stop(self):
        # spec/domains/herdr-transport.spec.html#transport-await, roles-goal:
        # the wake is a message to the caller's pane, so it reaches a Codex or
        # pi owner as it does a Claude one (acceptance-codex-owner-worker-ended,
        # -pi-owner-worker-ended). The stop names Herdr's state_change_seq, so a
        # re-wait can pass it back.
        r = self.awaits("implementer-ann-1", "brief ANN-1", FAKE_WAIT_STATUS="blocked")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=blocked seq=42")
        calls = self.calls().splitlines()
        at = lambda pattern: next(i for i, c in enumerate(calls) if re.fullmatch(pattern, c))
        brief = at(r"agent prompt implementer-ann-1 brief ANN-1 .*")
        # by name, with no --until: Herdr's own idle, done, or blocked; bounded
        wait = at(r"agent wait implementer-ann-1 --timeout [1-9]\d*")
        wake = at(r"agent prompt w5:p2 .*")
        self.assertLess(brief, wait)
        self.assertLess(wait, wake)

    def test_await_bounds_every_herdr_wait_and_waits_again_at_the_bound(self):
        # spec/domains/herdr-transport.spec.html#transport-await: an agent still
        # working at the bound is waited on again while its caller's pane is
        # there.
        gate = Path(self.tmp.name) / "gate"
        r = self.awaits("implementer-ann-1", FAKE_WAIT_GATE=str(gate))
        waits = lambda: [c for c in self.calls().splitlines() if c.startswith("agent wait ")]
        self.progressing(r.tab, lambda: len(waits()) > 2, "no wait again at the bound")
        self.assertIn("agent get w5:p2", self.calls())
        self.assertIsNone(self.delivered("w5:p2"), "woke its caller at the bound")
        gate.touch()
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=42")
        for c in waits():
            self.assertRegex(c, r"^agent wait implementer-ann-1 --timeout [1-9]\d*$")

    def test_await_ends_as_gone_at_its_bound_on_an_agent_whose_tab_closed(self):
        # spec/domains/herdr-transport.spec.html#acceptance-worker-tab-closed,
        # transport-close-waits: the worker's tab closed from the Herdr UI, no
        # herdr-close, Herdr holds its wait on it; at the bound the wait finds
        # no agent and wakes the owner.
        tab = self.waiting("implementer-ann-1")
        self.gone_file.write_text("implementer-ann-1\n")
        self.assertEqual(self.woken(tab), "herdr-await: implementer-ann-1 stop=gone (agent_not_found)")

    def test_await_whose_caller_is_gone_ends_at_its_bound_waking_no_one(self):
        # spec/domains/herdr-transport.spec.html#transport-await: a caller gone
        # other than by herdr-close of its tab, its tab closed from the Herdr
        # UI, leaves its detached wait to end at the bound, waking no one.
        tab = self.waiting("implementer-ann-1")
        self.gone_file.write_text("w5:p2\n")
        self.progressing(tab, lambda: not self.tagged_pids(tab), "the wait outlived its caller")
        self.assertIn("agent get w5:p2", self.calls())
        self.assertNotIn("agent prompt w5:p2", self.calls())

    def test_await_ends_waking_no_one_when_its_caller_closes_the_agent(self):
        # spec/domains/herdr-transport.spec.html#transport-close-waits,
        # acceptance-worker-closed-no-wait: an owner that closes the worker it
        # waits on gets no stop message from that close, which would read as
        # news of a worker spawned again under its name.
        tab = self.waiting("implementer-ann-1")
        listed = json.dumps({"result": {"agents": [
            {"name": "implementer-ann-1", "pane_id": "w9:p1", "tab_id": "w9:t1", "workspace_id": "w9"}]}})
        close = subprocess.run([str(CLOSE), "w9:t1"], capture_output=True, text=True,
                               env={**self.env, "HERDR_PANE_ID": "w5:p2", "FAKE_AGENT_LIST": listed})
        self.assertEqual(json.loads(close.stdout)["killed"], 1)
        self.progressing(tab, lambda: not self.tagged_pids(tab), "a wait on the closed worker still runs")
        self.assertIsNone(self.delivered("w5:p2"), "its caller's own close woke it")

    def test_await_waits_again_when_herdr_errs_on_its_caller_at_the_bound(self):
        # spec/domains/herdr-transport.spec.html#transport-await: only a caller
        # Herdr finds no agent for ends it; a Herdr error on the lookup, its
        # socket down a moment, waits again.
        gate = Path(self.tmp.name) / "gate"
        r = self.awaits("implementer-ann-1", FAKE_WAIT_GATE=str(gate),
                        FAKE_AGENT_GET_ERROR='{"error":{"code":"server_unavailable","message":"no server"}}')
        self.progressing(r.tab, lambda: self.calls().count("agent get w5:p2") > 1, "ended at a Herdr error")
        gate.touch()
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=42")

    def test_await_without_a_message_only_waits(self):
        # An owner relaunched from a park re-waits on a worker, sending nothing.
        r = self.awaits("implementer-ann-1")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=42")
        self.assertNotIn("agent prompt implementer-ann-1", self.calls())

    def test_await_since_a_stop_ends_only_once_the_agent_worked_and_stopped_again(self):
        # spec/domains/herdr-transport.spec.html#roles-goal, transport-await: a
        # worker still at its task at the stop its owner read never wakes the
        # owner again until it has worked and stopped.
        r = self.awaits("--since", "42", "implementer-ann-1")
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.progressing(r.tab, lambda: "agent wait implementer-ann-1 --until working" in self.calls(),
                         "no wait for the worker's next work")
        self.assertIsNone(self.delivered("w5:p2"), "woke on a worker that has not moved")
        Path(self.env["FAKE_WORKED"]).touch()
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=44")

    def test_await_since_a_stop_ends_at_once_on_an_agent_that_moved_before_it_started(self):
        # spec/domains/herdr-transport.spec.html#acceptance-worker-moved-unseen:
        # a worker that works and stops before the wait starts still ends it,
        # where a wait for its next work hangs.
        Path(self.env["FAKE_WORKED"]).touch()
        r = self.awaits("--since", "42", "implementer-ann-1")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=44")

    def test_await_since_a_stop_ends_on_an_agent_that_moved_between_two_waits(self):
        # spec/domains/herdr-transport.spec.html#transport-await,
        # acceptance-worker-moved-unseen: the worker works and stops just as the
        # wait reads it still at the stop its caller read, so Herdr's wait for
        # its next work holds; at its bound the stop is read again.
        r = self.awaits("--since", "42", "implementer-ann-1", FAKE_WORKS_AFTER_WAIT="1")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=44")

    def test_await_returns_at_once_and_ends_with_its_callers_tab(self):
        # The wait runs apart from its caller, yet as a process of the caller's
        # tab, so closing or parking the caller ends it, waking no one. Its
        # call returns while the gate still holds the agent at work.
        gate = Path(self.tmp.name) / "gate"
        r = self.awaits("implementer-ann-1", "brief ANN-1", FAKE_WAIT_GATE=str(gate))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.progressing(r.tab, lambda: self.tagged_pids(r.tab, "agent wait"), "the wait never ran in its caller's tab")
        self.assertIsNone(self.delivered("w5:p2"), "woke its caller before the agent stopped")
        close = subprocess.run([str(CLOSE), r.tab], capture_output=True, text=True, env=self.env)
        self.assertEqual(close.returncode, 0, close.stderr)
        gate.touch()
        self.progressing(r.tab, lambda: not self.tagged_pids(r.tab), "a closed caller's wait still ran")
        self.assertIsNone(self.delivered("w5:p2"), "a closed caller's wait woke it")

    def test_await_wakes_its_caller_on_an_agent_gone(self):
        # Its agent exited, no agent has its name, or its Herdr wait was
        # killed, with no error code: each ends as gone.
        r = self.awaits("implementer-ann-1", "brief ANN-1", FAKE_WAIT_EXITED="1")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=gone (agent_not_running)")
        self.log.unlink()
        self.gone_file.write_text("implementer-ann-2\n")
        r = self.awaits("implementer-ann-2")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-2 stop=gone (agent_not_found)")
        self.log.unlink()
        gate = Path(self.tmp.name) / "gate"
        r = self.awaits("implementer-ann-3", FAKE_WAIT_GATE=str(gate))

        def killed():
            # A wait ending at its bound meanwhile is followed by the next.
            for pid in self.tagged_pids(r.tab, "agent wait implementer-ann-3"):
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass
            return self.delivered("w5:p2")

        self.assertEqual(self.progressing(r.tab, killed, "no wake on the killed wait"),
                         "herdr-await: implementer-ann-3 stop=gone (herdr agent wait exit 143)")

    def test_await_wakes_a_caller_blocked_on_a_dialog_once_it_frees(self):
        # spec/domains/herdr-transport.spec.html#transport-await: a caller at a
        # dialog (a Codex approval, any Claude dialog) as its worker stops
        # refuses the wake (herdr-say exit 75), which is sent again once the
        # caller frees, until it lands: one wake for one stop. Herdr holds a
        # wait on the caller for the states asked.
        self.blocked_file.write_text("w5:p2\n")
        r = self.awaits("implementer-ann-1")
        wake = "agent prompt w5:p2 herdr-await: implementer-ann-1 stop=idle seq=42 --wait "
        held = re.compile(r"^agent wait w5:p2( --until (idle|done|working)){3} --timeout \d+$", re.M)
        self.progressing(r.tab, lambda: held.search(self.calls()), "no wait on the blocked caller")
        self.assertIn(wake, self.calls())
        self.assertIsNone(self.delivered("w5:p2"), "a refused wake counted as delivered")
        self.blocked_file.write_text("")
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=42")
        self.progressing(r.tab, lambda: not self.tagged_pids(r.tab), "the wait outlived its wake")
        self.assertEqual(self.calls().count("delivered w5:p2 "), 1, "more than one wake for one stop")

    def test_await_ends_at_once_on_a_send_that_fails(self):
        # A send not exiting 0 ends the wait before it starts, naming the failure.
        self.gone_file.write_text("implementer-ann-1\n")
        r = self.awaits("implementer-ann-1", "brief ANN-1")
        woken = self.woken(r.tab)
        self.assertRegex(woken, r"^herdr-await: implementer-ann-1 stop=send-failed \(herdr-say exit 1: .*agent_not_found.*\)$")
        self.assertNotIn("agent wait", self.calls())

    def noticing(self, target):
        # herdr-await on target run as a background task of its Claude caller
        # in pane w5:p2 of its own tab, the task leading its own process group,
        # its stdout the task's output; held on as Herdr holds a wait on an
        # agent whose tab closes.
        self.claude_caller()
        tab = f"w5:t-{uuid.uuid4()}"
        self.addCleanup(self.reap, tab)
        p = subprocess.Popen([str(AWAIT), target], stdout=subprocess.PIPE, text=True,
                             start_new_session=True,
                             env={**self.env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w5",
                                  "FAKE_WAIT_GATE": str(Path(self.tmp.name) / "never")})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.progressing(tab, lambda: self.tagged_pids(tab, "agent wait"), "the wait never ran")
        return p, tab

    def test_await_notice_ends_its_callers_own_task_naming_the_stop(self):
        # spec/domains/herdr-transport.spec.html#transport-await,
        # acceptance-await-notice, acceptance-await-human-typing: a caller whose
        # pane holds a live Claude session, asking for nothing, waits in its
        # own background task, which ends on the stop with the stop line as its
        # output, and nothing is typed into its prompt.
        self.claude_caller()
        r = self.awaits("implementer-ann-1", "brief ANN-1", FAKE_WAIT_STATUS="blocked")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "herdr-await: implementer-ann-1 stop=blocked seq=42\n", ""))
        calls = self.calls()
        self.assertLess(calls.index("agent prompt implementer-ann-1 brief ANN-1"), calls.index("agent wait implementer-ann-1"))
        self.assertNotIn("agent prompt w5:p2", calls)
        self.assertEqual(self.tagged_pids(r.tab), [], "the wait outlived its task")
        # An owner started when a Claude caller passed --notice still gets it so.
        r = self.awaits("--notice", "implementer-ann-1")
        self.assertEqual((r.returncode, r.stdout), (0, "herdr-await: implementer-ann-1 stop=idle seq=42\n"))
        self.assertNotIn("agent prompt w5:p2", self.calls())

    def test_await_names_a_stop_its_last_reply_an_api_error_ended_stalled(self):
        # spec/domains/herdr-transport.spec.html#transport-await,
        # acceptance-await-stalled, acceptance-stall-awaited: Herdr reports a
        # turn a dropped connection ended as idle; the last reply in the
        # worker's pane's Claude session names it stalled, with that error,
        # until a later reply ends a turn well.
        self.claude_caller()
        self.claude("w9:p1", "w9:t1", "w9", "s-w", replies=["2026-11-19T07:00:00.000Z"])
        transcript = Path(self.env["HOME"]) / ".claude/projects/-p-s-w/s-w.jsonl"
        text = "API Error: Connection lost mid-response. The response above may be incomplete."

        def record(r):
            with transcript.open("a") as f:
                f.write(json.dumps({"isSidechain": False, **r}) + "\n")

        record({"type": "assistant", "isApiErrorMessage": True, "error": "server_error",
                "message": {"content": [{"type": "text", "text": text}]}})
        record({"type": "assistant", "isSidechain": True})  # a subagent's, after it
        r = self.awaits("implementer-ann-1")
        self.assertEqual((r.returncode, r.stdout), (0, f"herdr-await: implementer-ann-1 stop=stalled (server_error: {text})\n"))
        record({"type": "user"})
        record({"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}})
        self.assertEqual(self.awaits("implementer-ann-1").stdout, "herdr-await: implementer-ann-1 stop=idle seq=42\n")

    def test_await_waits_past_a_stop_on_the_agents_own_background_command(self):
        # spec/domains/herdr-transport.spec.html#acceptance-await-own-command,
        # transport-await: a Claude worker that ends its turn while a background
        # command of its own runs, which Herdr reports done and its session
        # record reads status shell, has not stopped: its Claude owner's wait
        # goes on, and ends once, on its stop after it has worked again.
        self.claude_caller()
        worker = self.claude("w9:p1", "w9:t1", "w9", "s-w")
        record = Path(self.env["HOME"]) / f".claude/sessions/{worker.pid}.json"
        status = lambda s: record.write_text(json.dumps({**json.loads(record.read_text()), "status": s}))
        status("shell")
        tab = f"w5:t-{uuid.uuid4()}"
        self.addCleanup(self.reap, tab)
        p = subprocess.Popen([str(AWAIT), "implementer-ann-1"], stdout=subprocess.PIPE, text=True,
                             start_new_session=True,
                             env={**self.env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w5",
                                  "FAKE_WAIT_STATUS": "done"})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.progressing(tab, lambda: p.poll() is not None or "agent wait implementer-ann-1 --until working" in self.calls(),
                         "no wait for the worker's next work")
        self.assertIsNone(p.poll(), "woke its caller on the worker's own command")
        status("idle")
        Path(self.env["FAKE_WORKED"]).touch()
        self.assertEqual((progress.ended(p, "the wait never ended"), p.stdout.read()), (0, "herdr-await: implementer-ann-1 stop=done seq=44\n"))

    def agy_goes_on(self, screen):
        # The wait of a Claude owner on an AGY worker Herdr reads as done while
        # its screen shows it goes on by itself: it does not end at that stop,
        # and ends once, on the stop after the worker has worked again.
        self.claude_caller()
        shown = self.screen(screen)
        tab = f"w5:t-{uuid.uuid4()}"
        self.addCleanup(self.reap, tab)
        agent = {"result": {"agent": {"agent": "agy", "pane_id": "w9:p1", "agent_status": "done"}}}
        p = subprocess.Popen([str(AWAIT), "implementer-ann-1"], stdout=subprocess.PIPE, text=True,
                             start_new_session=True,
                             env={**self.env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w5",
                                  "FAKE_WAIT_STATUS": "done", "FAKE_AGENT_GET": json.dumps(agent), "FAKE_PROMPT": str(shown)})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.progressing(tab, lambda: p.poll() is not None or "agent wait implementer-ann-1 --until working" in self.calls(),
                         "no wait for the worker's next work")
        self.assertIsNone(p.poll(), "woke its caller on a worker that goes on by itself")
        self.screen(agy_screen(">", above=("● Ran 2 tasks · 1 task",)))
        Path(self.env["FAKE_WORKED"]).touch()
        self.progressing(tab, lambda: p.poll() is not None, "the wait never ended")
        self.assertEqual((p.returncode, p.stdout.read()), (0, "herdr-await: implementer-ann-1 stop=done seq=44\n"))
        self.log.unlink()
        Path(self.env["FAKE_WORKED"]).unlink()

    def test_await_waits_past_a_stop_on_an_agy_agents_own_task_or_subagent(self):
        # spec/domains/herdr-transport.spec.html#acceptance-await-agy-own-task.
        for footer in ("? for shortcuts   Gemini Neon · high · 1 task", "? for shortcuts   Gemini Neon · high · 2 task(s)",
                       f"  ● Agent(self: Command Runner)  Sleep command · 10s\n{BORDER}\n"
                       "-- INSERT -- ? for shortcuts   accept-edits · Gemini 3.8 Flash · high · 1 subagent(s)"):
            with self.subTest(footer=footer):
                self.agy_goes_on(agy_screen(">", footer=footer))

    def test_await_waits_past_a_stop_on_a_message_queued_to_an_agy_agent(self):
        # spec/domains/herdr-transport.spec.html#acceptance-await-agy-queued.
        self.agy_goes_on(agy_screen(">", above=("⡿ 0/8 steps · Running command... 2s", AGY_QUEUED.format("Also say ACK.")),
                                    footer="  Press up to edit queued messages     auto · Gemini Neon · high"))

    def test_await_holds_its_wake_while_a_callers_prompt_holds_unsent_text(self):
        # spec/domains/herdr-transport.spec.html#transport-await: a Codex
        # caller's half-written line is left alone, a wake whose hold passed
        # sent again, and the wake lands once when the line is gone.
        self.screen(codex_screen("what is in fl"))
        agent = {"result": {"agent": {"agent": "codex", "pane_id": "w5:p2", "agent_status": "idle"}}}
        r = self.awaits("implementer-ann-1", FAKE_AGENT_GET=json.dumps(agent), HERDR_SAY_HOLD_READS="0",
                        FAKE_PROMPT=str(Path(self.tmp.name) / "screen"))
        self.progressing(r.tab, lambda: self.calls().count("agent wait w5:p2") > 1, "the held wake was not sent again")
        self.assertNotIn("agent prompt w5:p2", self.calls())
        self.screen(codex_screen(""))
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=idle seq=42")
        self.progressing(r.tab, lambda: not self.tagged_pids(r.tab), "the wait outlived its wake")
        self.assertEqual(self.calls().count("delivered w5:p2 "), 1)

    def test_await_waits_out_a_herdr_server_too_loaded_to_answer(self):
        # spec/domains/herdr-transport.spec.html#transport-await,
        # acceptance-await-unavailable: server_unavailable is no stop; the
        # wait waits again, a second apart, and ends once, on the stop Herdr
        # reports once it answers. Its own name, so no herdr-close of another
        # run of this suite on the box ends it in its wait.
        self.claude_caller()
        unavailable = Path(self.tmp.name) / "unavailable"
        unavailable.touch()
        sleep = self.file("bin/sleep")
        sleep.write_text('#!/bin/sh\necho "sleep $1" >>"$FAKE_LOG"\nexec "$FAKE_SLEEP" "$1"\n')
        sleep.chmod(0o755)
        tab, name = f"w5:t-{uuid.uuid4()}", f"implementer-{uuid.uuid4().hex[:8]}"
        self.addCleanup(self.reap, tab)
        p = subprocess.Popen([str(AWAIT), name], stdout=subprocess.PIPE, text=True,
                             start_new_session=True,
                             env={**self.env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab,
                                  "HERDR_WORKSPACE_ID": "w5", "FAKE_UNAVAILABLE": str(unavailable)})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        waits = lambda: self.calls().count(f"agent wait {name}")
        self.progressing(tab, lambda: waits() >= 2, "no wait again after server_unavailable")
        self.assertRegex(self.calls(), rf"agent wait {name} .*\nsleep 1\nagent wait {name} ", "waits again with no pause")
        unavailable.unlink()
        progress.ended(p, "the wait never ended")
        self.assertEqual(p.stdout.read(), f"herdr-await: {name} stop=idle seq=42\n")

    def test_await_by_a_caller_with_no_claude_session_wakes_it_by_herdr_say(self):
        # spec/domains/herdr-transport.spec.html#transport-await: a Codex or pi
        # caller, its pane holding no Claude session, gets its stop as a
        # message to its pane, --notice or not: the pane decides.
        r = self.awaits("--notice", "implementer-ann-1", "brief ANN-1", FAKE_WAIT_STATUS="blocked")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=blocked seq=42")

    def test_await_notice_keeps_since_and_a_failed_send(self):
        # spec/domains/herdr-transport.spec.html#transport-await: --since and a
        # failed send end a Claude caller's wait as they end a detached one.
        self.claude_caller()
        r = self.awaits("--since", "42", "implementer-ann-1", FAKE_WORKS_AFTER_WAIT="1")
        self.assertEqual(r.stdout, "herdr-await: implementer-ann-1 stop=idle seq=44\n")
        self.gone_file.write_text("implementer-ann-1\n")
        r = self.awaits("implementer-ann-1", "brief ANN-1")
        self.assertRegex(r.stdout, r"^herdr-await: implementer-ann-1 stop=send-failed \(herdr-say exit 1: .*agent_not_found.*\)\n$")
        self.assertNotIn("agent prompt w5:p2", self.calls())

    def test_await_notice_its_caller_closes_ends_as_closed_by_its_caller(self):
        # spec/domains/herdr-transport.spec.html#transport-close-waits,
        # acceptance-worker-closed-no-wait: the caller's herdr-close of the
        # agent ends its notice wait on it whole, the notice naming that close,
        # never a stop.
        p, tab = self.noticing("implementer-ann-1")
        listed = json.dumps({"result": {"agents": [
            {"name": "implementer-ann-1", "pane_id": "w9:p1", "tab_id": "w9:t1", "workspace_id": "w9"}]}})
        close = subprocess.run([str(CLOSE), "w9:t1"], capture_output=True, text=True,
                               env={**self.env, "HERDR_PANE_ID": "w5:p2", "FAKE_AGENT_LIST": listed})
        self.assertEqual(json.loads(close.stdout)["killed"], 1)
        progress.ended(p, "the wait outlived the closed worker")
        self.assertEqual(p.stdout.read(), "herdr-await: implementer-ann-1 closed by its caller\n")
        self.progressing(tab, lambda: not self.tagged_pids(tab), "a wait on the closed worker still runs")
        self.assertNotIn("agent prompt w5:p2", self.calls())

    def turn(self, status, seq):
        # The worker implementer-ann-1 in w9:p1 as Herdr now reports it.
        file = Path(self.tmp.name) / "turn.json"
        new = file.with_suffix(".new")
        new.write_text('{"result":{"agent":{"name":"implementer-ann-1","pane_id":"w9:p1",'
                       f'"agent_status":"{status}","state_change_seq":{seq}}}}}}}\n')
        new.rename(file)
        return {"FAKE_AGENT_GET_FILE": str(file), "HERDR_AWAIT_LONG_TURN": "1"}

    def never(self):
        return {"FAKE_WAIT_GATE": str(Path(self.tmp.name) / "never")}

    LONG = r"herdr-await: implementer-ann-1 stop=long-turn \(working for \d+ min\) seq=41"

    def test_await_ends_on_an_agent_in_one_long_turn_and_a_wait_again_on_its_stop(self):
        # spec/domains/herdr-transport.spec.html#acceptance-await-long-turn,
        # #acceptance-await-long-work, #transport-await: for a Claude caller
        # and any other; the wait touches nothing of the worker's, and one
        # given the seq it named ends on the worker's stop.
        env = {**self.turn("working", 41), **self.never()}
        r = self.awaits("implementer-ann-1", **env)
        self.assertRegex(self.woken(r.tab), f"^{self.LONG}$")
        self.claude_caller()
        r = self.awaits("implementer-ann-1", **env)
        self.assertRegex(r.stdout, f"^{self.LONG}\n$")
        r = self.awaits("--since", "41", "implementer-ann-1", **env)
        self.assertRegex(r.stdout, f"^{self.LONG}\n$")
        r = self.awaits("--since", "41", "implementer-ann-1", **self.turn("working", 41))
        self.assertEqual(r.stdout, "herdr-await: implementer-ann-1 stop=idle seq=42\n")
        touched = [c for c in self.calls().splitlines() if "implementer-ann-1" in c
                   and not re.match(r"agent (wait|get) implementer-ann-1|(agent prompt|delivered) w5:p2 ", c)]
        self.assertEqual(touched, [])

    def test_await_ends_on_an_agent_waiting_long_on_its_own_command(self):
        # #transport-await: its turn ended, the command it runs may be dead
        self.claude_caller()
        worker = self.claude("w9:p1", "w9:t1", "w9", "s-w")
        record = Path(self.env["HOME"]) / f".claude/sessions/{worker.pid}.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), "status": "shell"}))
        r = self.awaits("implementer-ann-1", FAKE_WAIT_STATUS="done", **self.turn("done", 42))
        self.assertRegex(r.stdout, r"^herdr-await: implementer-ann-1 stop=long-turn \(done for \d+ min\) seq=42\n$")

    def test_await_holds_past_the_long_turn_on_one_that_moves_or_a_stop_already_read(self):
        # #transport-await: a new state starts the time again; a stopped agent
        # with nothing of its own running has no such bound. Each look at the
        # worker comes a Herdr wait, a third of a second or more, after the
        # last, so six outlast the bound of one second.
        for args, status, seq in (((), "working", "SEQ"), (("--since", "42"), "idle", "42")):
            with self.subTest(status):
                self.log.unlink(missing_ok=True)
                r = self.awaits(*args, "implementer-ann-1", **self.turn(status, seq), **({} if args else self.never()))
                self.progressing(r.tab, lambda: self.calls().count("agent get implementer-ann-1") >= 6,
                                 "the wait never outlasted the long turn")
                self.assertIsNone(self.delivered("w5:p2"), "ended as a long turn")
                self.reap(r.tab)

    def queued_send(self, pane="w5:p2"):
        # An await whose message sits queued behind the worker's one long turn:
        # its stop line, once the wait has ended on it, and its tab.
        env = {**self.replying("ok exit", pane="w9:p1"), **self.turn("working", 41)}
        del env["PATH"]
        r = self.awaits("implementer-ann-1", "brief ANN-1", HERDR_PANE_ID=pane, **env)
        line = r.stdout.strip() or self.woken(r.tab, pane)
        self.assertRegex(line, r"^herdr-await: implementer-ann-1 stop=long-turn \(working for \d+ min,"
                               r" message not yet taken in\) seq=41$")
        self.progressing(r.tab, lambda: self.sending(r.tab), "the send does not run on")
        return r.tab

    def sending(self, tab):
        return self.tagged_pids(tab, "herdr-say implementer-ann-1 brief ANN-1")

    def test_await_ends_on_a_long_turn_its_send_is_queued_behind_and_tells_of_its_failure(self):
        # #transport-await: the send goes on, its caller told by message once
        # it fails; no process left reads as a wait on the worker, which would
        # hide its stall (octo-lite-command-time)
        for claude in (False, True):
            with self.subTest(claude=claude):
                self.log.unlink(missing_ok=True)
                if claude:
                    self.claude_caller()
                tab = self.queued_send()
                self.progressing(tab, lambda: not any(
                    b"HERDR_AWAIT_ON=" in Path(f"/proc/{pid}/environ").read_bytes() for pid in self.tagged_pids(tab)
                    if self.running(pid)), "a wait still runs")
                self.assertTrue(self.sending(tab), "the send ended with the wait")
                self.turn("idle", 42)
                failed = lambda: re.search(r"^delivered w5:p2 (herdr-await: implementer-ann-1 stop=send-failed .*)$",
                                           self.calls(), re.M)
                self.assertRegex(self.progressing(tab, failed, "the failed send was not told")[1],
                                 r"\(herdr-say exit 1: .*message never taken in.*\)$")
                self.progressing(tab, lambda: not self.tagged_pids(tab), "the send outlived its failure")

    def test_await_ends_on_an_agent_blocked_while_its_send_is_queued(self):
        # #transport-await: the message stays queued behind the prompt, so the
        # send never ends by itself; far short of the long turn's bound
        env = {**self.replying("ok exit", pane="w9:p1"), **self.turn("working", 41), "HERDR_AWAIT_LONG_TURN": "2"}
        del env["PATH"]
        r = self.awaits("implementer-ann-1", "brief ANN-1", **env)
        self.progressing(r.tab, lambda: "delivered implementer-ann-1" in self.calls(), "the message was never sent")
        self.turn("blocked", 42)
        self.assertEqual(self.woken(r.tab), "herdr-await: implementer-ann-1 stop=blocked (message not yet taken in) seq=42")
        self.assertTrue(self.sending(r.tab), "the send ended with the wait")

    def test_replacing_an_owner_loses_no_message_it_sends(self):
        # #transport-replace: a Codex owner's wait and its send run apart from
        # its terminal, so both run on, and the message still goes in
        a = self.agent_of("codex", record=False)
        self.owned(a)
        env = {**self.replying("ok exit", pane="w9:p1"), **self.turn("working", 41), "HERDR_AWAIT_LONG_TURN": "600"}
        del env["PATH"]
        tab = self.awaits("implementer-ann-1", "brief ANN-1", HERDR_PANE_ID=a.pane, **env).tab
        self.progressing(tab, lambda: "delivered implementer-ann-1" in self.calls(), "the message was never sent")
        r = self.replace(a, "--", "claude")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.sending(tab), "the replace ended the send")
        self.assertTrue(self.tagged_pids(tab, "herdr-await"), "the replace ended the wait")
        self.assertNotIn("send-failed", self.calls())

    def test_parking_a_caller_ends_its_waits_still_sending_as_closed(self):
        # #transport-park, #transport-close-waits: a Claude caller's own wait,
        # run as Claude runs one, and one its pane's last agent, on another
        # runtime, left running apart; neither reads its send's end as a failed
        # send, and each is ended once the Claude is stopped, so it never wakes
        env = {**self.replying("ok exit", pane="w9:p1"), **self.turn("working", 41), "HERDR_AWAIT_LONG_TURN": "600"}
        del env["PATH"]
        space, out = f"w-{uuid.uuid4()}", Path(self.tmp.name) / "wait.out"
        apart = self.awaits("implementer-ann-1", "brief ANN-1", HERDR_PANE_ID=f"{space}:p1", **env).tab
        given = shlex.join(f"{k}={v}" for k, v in env.items())
        sends = lambda n: self.calls().count("delivered implementer-ann-1") >= n
        self.progressing(apart, lambda: sends(1), "the first message was never sent")
        stand_in = (f'until [ -e "$HOME/.claude/sessions/$$.json" ]; do sleep 0.05; done; env {given} {shlex.quote(str(AWAIT))}'
                    f' implementer-ann-1 "brief ANN-1" >{shlex.quote(str(out))}; sleep 600; :')
        p, r, _, tab, _ = self.park(space=space, name="ann1", agent="orchestrator", cmd=("bash", "-c", stand_in),
                                    ready=lambda: sends(2))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(out.read_text(), "herdr-await: implementer-ann-1 closed by its caller\n")
        self.progressing(apart, lambda: not self.tagged_pids(apart), "a wait run apart outlived the park")
        self.progressing(tab, lambda: self.tagged_pids(tab) == [p.pid], "a wait or its send outlived the park")
        self.assertNotIn("send-failed", self.calls())

    def test_closing_the_agent_or_parking_its_caller_ends_a_send_its_wait_left(self):
        # #transport-close-waits, #transport-await
        listed = json.dumps({"result": {"agents": [
            {"name": "implementer-ann-1", "pane_id": "w9:p1", "tab_id": "w9:t1", "workspace_id": "w9"}]}})
        tab = self.queued_send()
        self.assertTrue(self.sending(tab))
        self.gone_file.write_text("")
        close = subprocess.run([str(CLOSE), "w9:t1"], capture_output=True, text=True,
                               env={**self.env, "HERDR_PANE_ID": "w5:p2", "FAKE_AGENT_LIST": listed})
        self.assertEqual(close.returncode, 0, close.stderr)
        self.progressing(tab, lambda: not self.tagged_pids(tab), "the send outlived the closed worker")
        self.assertNotIn("send-failed", self.calls())
        self.gone_file.write_text("")
        self.log.unlink()
        space = f"w-{uuid.uuid4()}"
        tab = self.queued_send(pane=f"{space}:p1")
        _, park, *_ = self.park(space=space, name="ann1", agent="orchestrator")
        self.assertEqual(park.returncode, 0, park.stderr)
        self.progressing(tab, lambda: not self.tagged_pids(tab), "the send outlived its parked caller")
        self.assertNotIn("send-failed", self.calls())

    def test_closing_the_agent_ends_a_notice_wait_still_sending(self):
        # #transport-close-waits: named as that close, never a failed send
        self.claude_caller()
        env = {**self.replying("ok exit", pane="w9:p1"), **self.turn("working", 41), "HERDR_AWAIT_LONG_TURN": "600"}
        del env["PATH"]
        tab = f"w5:t-{uuid.uuid4()}"
        self.addCleanup(self.reap, tab)
        p = subprocess.Popen([str(AWAIT), "implementer-ann-1", "brief ANN-1"], stdout=subprocess.PIPE, text=True,
                             start_new_session=True,
                             env={**self.env, **env, "HERDR_PANE_ID": "w5:p2", "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w5"})
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.progressing(tab, lambda: "delivered implementer-ann-1" in self.calls(), "the message was never sent")
        listed = json.dumps({"result": {"agents": [
            {"name": "implementer-ann-1", "pane_id": "w9:p1", "tab_id": "w9:t1", "workspace_id": "w9"}]}})
        close = subprocess.run([str(CLOSE), "w9:t1"], capture_output=True, text=True,
                               env={**self.env, "HERDR_PANE_ID": "w5:p2", "FAKE_AGENT_LIST": listed})
        self.assertEqual(close.returncode, 0, close.stderr)
        self.progressing(tab, lambda: p.poll() is not None, "the wait outlived the closed worker")
        self.assertEqual(p.communicate()[0], "herdr-await: implementer-ann-1 closed by its caller\n")
        self.progressing(tab, lambda: not self.tagged_pids(tab), "a send to the closed worker still runs")

    def test_await_notice_ends_with_its_callers_tab(self):
        # spec/domains/herdr-transport.spec.html#transport-await: closing or
        # parking the caller ends its notice wait.
        p, tab = self.noticing("implementer-ann-1")
        self.assertEqual(subprocess.run([str(CLOSE), tab], capture_output=True, env=self.env).returncode, 0)
        self.progressing(tab, lambda: not self.tagged_pids(tab), "the wait outlived its caller's tab")
        self.assertNotIn("agent prompt w5:p2", self.calls())

    def test_await_needs_a_name_and_a_caller_pane(self):
        for args, env in (((), {}), (("-h",), {}), (("a", "b", "c"), {}),
                          (("--since", "42"), {}), (("--since", "seq=42", "a"), {}),
                          (("--notice",), {}), (("--notice", "--since", "42"), {}), (("--wait", "a"), {}),
                          (("implementer-ann-1",), {"HERDR_PANE_ID": ""})):
            r = self.awaits(*args, **env)
            self.assertEqual(r.returncode, 64, (args, r.stderr))
        self.until(lambda: not progress.tagged(self.mark), "a refused call left a process running")
        self.assertNotIn("agent", self.calls())

    def test_a_send_from_a_job_with_no_home_acts_in_the_users_home(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-no-home:
        # Herdr finds its sessions under HOME, which a scheduled systemd job
        # may lack, so herdr itself gets the home of the user the job runs as.
        homes = Path(self.tmp.name) / "homes.log"
        del self.env["HOME"]
        self.env.update(FAKE_HOME_LOG=str(homes), FAKE_AGENT_GET='{"result":{"agent":{"pane_id":"w1:p1","agent_status":"idle"}}}')
        for command in ((SAY, "w1:p1", "hello"), (WAKE, "send", "w1:p1", "a.spec.html", "hello")):
            with self.subTest(command[0].name):
                homes.unlink(missing_ok=True)
                self.log.write_text("")
                r = subprocess.run([str(part) for part in command], capture_output=True, text=True, env=self.env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("agent prompt w1:p1 hello", self.calls())
                self.assertEqual(set(homes.read_text().split()), {pwd.getpwuid(os.getuid()).pw_dir})

    def test_state_with_no_home_is_in_the_users_home(self):
        # #session-key: a scheduled job reads the operator's pane from it
        for var in ("HOME", "XDG_STATE_HOME"):
            del self.env[var]
        self.assertEqual(self.state(HERDR_SESSION="s2"),
                         f"{pwd.getpwuid(os.getuid()).pw_dir}/.local/state/octo-lite/sessions/s2\n")

    def test_say_reaches_herdr_outside_the_callers_search_path(self):
        # #acceptance-session-no-home: a systemd job's path lacks ~/.local/bin
        r = self.say("a1", "hello", **self.bare_path())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent prompt a1 hello", self.calls())

    # --- wake provider (Spec Chat's wake protocol) -------------------------

    def wake(self, *args, status="idle", pane="w1:p1", **env):
        agent = '{"result":{"agent":{"pane_id":"%s","agent_status":"%s"}}}' % (pane, status)
        return subprocess.run([str(WAKE), *args], capture_output=True, text=True,
                              env={**self.env, "FAKE_AGENT_GET": agent, **env})

    def test_wake_check_is_zero_only_for_a_resolving_owner(self):
        self.assertEqual(self.wake("check", "w1:p1").returncode, 0)
        self.assertEqual(self.wake("check", "w1:p2").returncode, 1)

    def operator(self, pane="w5:p2"):
        # The operator pane of the caller's session's state, as it writes it.
        state = self.session_dir()
        state.mkdir(parents=True, exist_ok=True)
        (state / "operator.toml").write_text(f'pane = "{pane}"\n')
        return f"agent prompt {pane} "

    def test_wake_send_keeps_delivering_past_its_send_bound(self):
        # spec/domains/herdr-transport.spec.html#transport-wake-bound,
        # acceptance-wake-rate-limit-persistent: Spec Chat runs send in its own
        # session, kills that process group at its bound, and counts it sent
        # (review-serve.py run_wake). This resume is held past the kill, then
        # still delivers; the resumed owner's every turn dies on a rate limit,
        # so the operator is told, once.
        self.dialog.write_text("none\n")
        self.parked_line("ann45", pane="w9:p2")
        self.gone_file.write_text("w9:p2\nann45\n")
        told = self.operator()
        gate = Path(self.tmp.name) / "gate"
        self.addCleanup(gate.touch)
        tmpdir = Path(self.tmp.name) / "tmp"
        tmpdir.mkdir()
        agent = '{"result":{"agent":{"pane_id":"w1:p1","agent_status":"idle"}}}'
        # A tab no script reads tags the send's whole tree, herdr-say and its
        # children included, so the waits read its progress.
        tab = f"w1:t-{uuid.uuid4()}"
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen([str(WAKE), "send", "w9:p2", "a.spec.html", "hand-off ready"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                                 env={**self.env, "HERDR_TAB_ID": tab, "FAKE_START_GATE": str(gate), "TMPDIR": str(tmpdir),
                                      **self.replying(*["rate_limit"] * 9), "FAKE_AGENT_GET": agent},
                                 start_new_session=True)
            self.progressing(tab, lambda: "agent start" in self.calls(), "the send never started")
            self.assertIsNone(p.poll(), "send returned before its herdr-say ended")
            send = Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split()
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
        gate.touch()
        self.progressing(tab, lambda: not any(self.running(pid) for pid in send), "the killed send's resume never ended")
        self.assertEqual(list(tmpdir.iterdir()), [], "a file left by the killed send or its resume")
        self.assertIn("agent prompt w1:p1 hand-off ready", self.calls())
        self.assertEqual(self.sends_to("w1:p1"), 9)
        prompts = [l for l in self.calls().splitlines() if l.startswith(told)]
        self.assertEqual(len(prompts), 1, prompts)
        self.assertIn("w9:p2", prompts[0])
        self.assertIn("a.spec.html", prompts[0])
        self.assertIn("not processed: API rate limit", prompts[0])

    def test_wake_send_failing_within_its_send_bound_tells_only_spec_chat(self):
        # spec/domains/herdr-transport.spec.html#transport-wake-bound: Spec Chat
        # holds a failure within its bound and retries it, so the operator hears
        # of none of its attempts. The owner gone between check and send fails
        # at once; a 69 takes hours.
        told = self.operator()
        r = self.wake("send", "w1:p1", "a.spec.html", "hand-off ready", FAKE_PROMPT_NOT_FOUND="1")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertRegex(r.stderr, r'^herdr-wake: [^\n]*"agent_not_found"[^\n]*\n$')
        self.assertNotIn(told, self.calls())

    def test_wake_check_counts_a_parked_owner_as_present(self):
        self.parked_line("ann45", pane="w1:p2")
        self.assertEqual(self.wake("check", "w1:p2").returncode, 0)
        self.assertEqual(self.wake("check", "w1:p3").returncode, 1)

    def test_wake_send_prompts_the_owner_with_the_message(self):
        r = self.wake("send", "w1:p1", "a.spec.html", "hand-off ready")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent prompt w1:p1 hand-off ready", self.log.read_text())

    def test_wake_send_states_match_host_wake(self):
        send = ("send", "w1:p1", "a.spec.html", "m")
        self.assertEqual(self.wake(*send, status="working").returncode, 75)
        self.assertNotIn("agent prompt", self.log.read_text())
        self.assertEqual(self.wake(*send, FAKE_PROMPT_BLOCKED="1").returncode, 75)
        self.assertNotIn(self.wake(*send, FAKE_PROMPT_NOT_FOUND="1").returncode, (0, 75))
        self.assertNotIn(self.wake(*send, pane="w1:p9").returncode, (0, 75))

    def test_wake_send_counts_a_stalled_hand_off_sent_only_once_taken_in(self):
        # spec/domains/herdr-transport.spec.html#transport-wake-bound: a stall
        # is no exception, herdr-wake returns herdr-say's exit. An owner with
        # no Claude session (Codex, pi) fails, no key pressed; a Claude owner
        # whose transcript shows the hand-off taken in counts it sent.
        send = ("send", "w1:p1", "a.spec.html", "m")
        r = self.wake(*send, FAKE_PROMPT_STALLED="1")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertRegex(r.stderr, r'^herdr-wake: [^\n]*"agent_prompt_stalled"[^\n]*\n$')
        self.assertNotIn("send-keys", self.calls())
        r = self.wake(*send, FAKE_PROMPT_STALLED="taken", **self.replying("ok"))
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_wake_reaches_an_owner_in_the_session_it_names(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-wake-owner:
        # a service in one session, pinned to its socket, wakes an owner of
        # session s2, parked or live.
        envlog = Path(self.tmp.name) / "env.log"
        here = {"FAKE_ENV_LOG": str(envlog), "HERDR_SOCKET_PATH": "/here.sock"}
        self.assertEqual(self.wake("check", "s2/w1:p1", **here).returncode, 0)
        r = self.wake("send", "s2/w1:p1", "a.spec.html", "hand-off ready", **here)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent prompt w1:p1 hand-off ready", self.calls())
        self.assertEqual(set(envlog.read_text().splitlines()), {"session=s2 socket="})
        self.parked_line("ann46", pane="w8:p1", session="s2")
        self.gone_file.write_text("w8:p1\n")
        self.assertEqual(self.wake("check", "s2/w8:p1", **here).returncode, 0)
        self.assertEqual(self.wake("check", "w8:p1", **here).returncode, 1)

    def bare_path(self, herdr=True):
        # A launcher's search path (cron: /usr/bin:/bin) lacks Herdr's dir;
        # Herdr's installer puts it in ~/.local/bin. The launcher path mirrors
        # the system's tools minus any Herdr there, so no test reaches a real one.
        launcher = Path(self.tmp.name) / "launcher"
        launcher.mkdir()
        for d in ("/usr/bin", "/bin"):
            for tool in Path(d).iterdir():
                if tool.name != "herdr" and not (launcher / tool.name).exists():
                    (launcher / tool.name).symlink_to(tool)
        home_bin = Path(self.env["HOME"]) / ".local/bin"
        home_bin.mkdir(parents=True)
        if herdr:
            (home_bin / "herdr").symlink_to(Path(self.tmp.name) / "bin/herdr")
        return {"PATH": str(launcher)}

    def test_wake_reaches_herdr_outside_the_callers_search_path(self):
        # spec/domains/install.spec.html#acceptance-wake-search-path
        bare = self.bare_path()
        self.assertEqual(self.wake("check", "w1:p1", **bare).returncode, 0)
        r = self.wake("send", "w1:p1", "a.spec.html", "hand-off ready", **bare)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent prompt w1:p1 hand-off ready", self.calls())

    def test_wake_names_herdr_as_not_found(self):
        # spec/domains/install.spec.html#acceptance-wake-no-herdr
        bare = self.bare_path(herdr=False)
        for args in (("check", "w1:p1"), ("send", "w1:p1", "a.spec.html", "m")):
            r = self.wake(*args, **bare)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
            self.assertIn("herdr not found", r.stderr)

    def test_wake_names_an_owner_pane_gone_from_its_session(self):
        # spec/domains/install.spec.html#acceptance-wake-owner-gone: gone from
        # Herdr, or resolving elsewhere; a caller of the default session.
        self.default_session()
        self.gone_file.write_text("w1:p9\n")
        for owner, session in (("w1:p9", "default"), ("s2/w1:p9", "s2"), ("w1:p2", "default")):
            for args in (("check", owner), ("send", owner, "a.spec.html", "m")):
                r = self.wake(*args)
                self.assertEqual(r.returncode, 1)
                self.assertEqual(r.stderr, f"herdr-wake: owner pane {owner.split('/')[-1]} "
                                           f"not found in Herdr session {session}\n")

    def test_wake_passes_on_herdrs_own_error_in_one_line(self):
        err = '{"error":{"code":"server_unavailable","message":"no server"}}'
        r = self.wake("check", "w1:p1", FAKE_AGENT_GET_ERROR=err + "\nretry later")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
        self.assertIn("server_unavailable", r.stderr)
        r = self.wake("send", "w1:p1", "a.spec.html", "m", FAKE_PROMPT_NOT_FOUND="1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.count("\n"), 1, r.stderr)
        self.assertIn("agent_not_found", r.stderr)

    def test_wake_names_a_herdr_that_does_not_answer(self):
        # Herdr hangs past the bound on its own get; both run at once.
        ps = [subprocess.Popen([str(WAKE), *args], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True,
                               env={**self.env, "FAKE_AGENT_GET_HANG": "1"})
              for args in (("check", "w1:p1"), ("send", "w1:p1", "a.spec.html", "m"))]
        for p in ps:
            progress.ended(p, "the call never gave up on Herdr")
            _, err = p.communicate()
            self.assertEqual(p.returncode, 1)
            self.assertEqual(err.count("\n"), 1, err)
            self.assertIn("Herdr not answering", err)

    def test_wake_reads_a_live_owner_past_herdrs_warnings(self):
        warn = {"FAKE_AGENT_GET_WARN": "warning: config is deprecated"}
        r = self.wake("check", "w1:p1", **warn)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        r = self.wake("send", "w1:p1", "a.spec.html", "m", status="working", **warn)
        self.assertEqual((r.returncode, r.stderr), (75, ""))

    def test_wake_reason_stays_one_line_beside_a_malformed_handoff_log(self):
        lanes = self.session_dir() / "lanes"
        lanes.mkdir(parents=True)
        (lanes / "ann45.handoffs.jsonl").write_text("not json\n")
        for args in (("check", "w1:p2"), ("send", "w1:p2", "a.spec.html", "m")):
            r = self.wake(*args)
            self.assertEqual(r.returncode, 1)
            self.assertEqual(r.stderr, "herdr-wake: owner pane w1:p2 not found "
                                       f"in Herdr session {self.env['HERDR_SESSION']}\n")

    # --- session state ---------------------------------------------------

    def state(self, **env):
        r = subprocess.run([str(STATE)], capture_output=True, text=True, env={**self.env, **env})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_state_of_a_named_session_is_its_own_dir(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-dir
        self.assertEqual(self.state(HERDR_SESSION="s2"),
                         f"{self.env['XDG_STATE_HOME']}/octo-lite/sessions/s2\n")

    def test_state_of_the_default_session_is_the_top_dir(self):
        # spec/domains/herdr-transport.spec.html#acceptance-session-default: the
        # one holding onboarding.toml
        self.default_session()
        self.assertEqual(self.state(), f"{self.env['XDG_STATE_HOME']}/octo-lite\n")

    # --- start command ---------------------------------------------------

    def start(self, *extra, **env):
        return subprocess.run(
            [str(ROOT / "scripts/octo-lite-start"), "--cwd", str(self.cwd), *extra],
            capture_output=True, text=True, env={**self.env, **env},
        )

    def test_start_puts_the_owner_alone_in_a_new_lane_space(self):
        self.dialog.write_text("none\n")
        r = self.start("--name", "ann45")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.log.read_text().splitlines()
        self.assertIn(f"workspace create --label ann45 --cwd {self.cwd} --no-focus", calls)
        self.assertTrue(any(c.startswith("tab create --workspace w2 ") for c in calls), calls)
        # the seed tab closes; the owner's tab stays
        self.assertEqual([c for c in calls if c.startswith("tab close")], ["tab close w2:t1"])
        self.assertRegex(r.stdout, r"^workspace=w2 name=ann45 .*pane=w1:p1 ")

    def test_a_failed_owner_start_closes_the_lane_space(self):
        r = self.start(FAKE_START_FAIL_OTHER="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("workspace close w2", self.log.read_text())

    def test_start_spawns_an_orchestrator(self):
        self.dialog.write_text("none\n")
        r = self.start()
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.start_argv()
        self.assertEqual(argv[:3], ["agent", "start", "orchestrator-worktree"])
        # spec/domains/herdr-transport.spec.html#acceptance-lane-claude-names:
        # the owner starts under the lane's name.
        self.assertEqual(self.claude_args()[-4:], ["--name", "orchestrator-worktree", "--agent", "orchestrator"])

    def test_start_codex_takes_the_orchestrator_contract(self):
        self.dialog.write_text("none\n")
        contract = Path(self.env["HOME"]) / ".claude/agents/orchestrator.md"
        contract.parent.mkdir(parents=True)
        contract.write_text("# Orchestrator\n")
        r = self.start("--runtime", "codex", "--name", "n1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.codex_instructions("n1"), self.part("n1") + "\n# Orchestrator\n")

    def test_start_pi_takes_the_orchestrator_contract(self):
        self.dialog.write_text("none\n")
        contract = Path(self.env["HOME"]) / ".claude/agents/orchestrator.md"
        contract.parent.mkdir(parents=True)
        contract.write_text("# Orchestrator\n")
        r = self.start("--runtime", "pi", "--name", "n1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("contract=appended-system-prompt", r.stdout)
        self.assertEqual(self.start_argv()[-2:], ["--append-system-prompt", str(contract)])

    def test_start_agy_materializes_custom_agent_and_honors_operator_toml_runtime(self):
        self.dialog.write_text("none\n")
        contract = Path(self.env["HOME"]) / ".claude/agents/orchestrator.md"
        contract.parent.mkdir(parents=True)
        contract.write_text("---\nname: orchestrator\ndescription: Lane owner\ntools: Read, Bash\n---\n# Orchestrator\n")
        op_toml = Path(self.session_dir()) / "operator.toml"
        op_toml.parent.mkdir(parents=True, exist_ok=True)
        op_toml.write_text('pane = "w-op:p1"\nruntime = "agy"\n')
        r = self.start("--name", "n1")
        self.assertEqual(r.returncode, 0, r.stderr)
        session = self.env.get("HERDR_SESSION", "default")
        agent_name = f"octo-lite-{session}-n1"
        self.assertIn("contract=loaded-by-agy-agent", r.stdout)
        argv = self.start_argv()
        self.assertIn("--kind", argv)
        self.assertEqual(argv[argv.index("--kind") + 1], "agy")
        self.assertEqual(
            argv[-5:],
            ["--dangerously-skip-permissions", "--model", "gemini-4-carbon-high", "--agent", agent_name],
        )
        agent_file = Path(self.env["HOME"]) / f".gemini/config/agents/{agent_name}.md"
        self.assertTrue(agent_file.is_file())
        body = agent_file.read_text()
        self.assertIn("mainAgent: true", body)
        self.assertIn('"run_command"', body)
        self.assertIn('"edit_file"', body)
        self.assertIn("# Orchestrator", body)
        self.assertNotIn("tools: Read, Bash", body)
        running_file = Path(self.session_dir()) / "running/w1:p1"
        self.assertTrue(running_file.is_file())
        running_rec = json.loads(running_file.read_text())
        self.assertEqual(running_rec["kind"], "agy")
        self.assertEqual(running_rec["pane"], "w1:p1")
        self.assertEqual(running_rec["name"], "n1")
        self.assertTrue(running_rec["session"])

    def test_start_writes_lane_toml_with_defaults_and_explicit_overrides(self):
        self.dialog.write_text("none\n")
        repo_dir = self.clone("fleet-repo", "git@github.com:Turbo-Video/Turbo-Outreach.git")
        r1 = subprocess.run(
            [str(ROOT / "scripts/octo-lite-start"), "--cwd", str(repo_dir), "--name", "tur9630-fast"],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        lane1 = tomllib.loads((Path(self.session_dir()) / "lanes/tur9630-fast.toml").read_text())
        self.assertEqual(lane1["owner"], "w1:p1")
        self.assertEqual(lane1["issue"], "tur9630-fast")
        self.assertEqual(lane1["repository"], "turbo-video/turbo-outreach")
        self.assertEqual(lane1["goal"], "")
        self.assertRegex(lane1["started_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

        r2 = subprocess.run(
            [
                str(ROOT / "scripts/octo-lite-start"), "--cwd", str(repo_dir), "--name", "sentry-triage-desk",
                "--issue", "", "--repo", "Turbo-Video/Turbo-Outreach", "--goal", "Standing triage desk",
            ],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        lane2 = tomllib.loads((Path(self.session_dir()) / "lanes/sentry-triage-desk.toml").read_text())
        self.assertEqual(lane2["owner"], "w1:p1")
        self.assertEqual(lane2["issue"], "")
        self.assertEqual(lane2["repository"], "Turbo-Video/Turbo-Outreach")
        self.assertEqual(lane2["goal"], "Standing triage desk")

    def test_spawn_agy_enforces_neon_high_for_operator_and_carbon_high_for_all_peers(self):
        self.dialog.write_text("none\n")
        agents_dir = Path(self.env["HOME"]) / ".claude/agents"
        agents_dir.mkdir(parents=True, exist_ok=True)
        for role in ("meta-operator", "implementer", "scientist", "code-reviewer", "researcher", "helper"):
            (agents_dir / f"{role}.md").write_text(f"# {role}\n")

        op = subprocess.run(
            [str(SPAWN), "--workspace", "w1", "--name", "operator", "--label", "operator",
             "--cwd", str(self.cwd), "--role", "meta-operator", "--", "agy"],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(op.returncode, 0, op.stderr)
        op_argv = self.start_argv()
        self.assertEqual(op_argv[op_argv.index("--model") + 1], "gemini-4-neon-high")

        for role in ("implementer", "scientist", "code-reviewer", "researcher", "helper"):
            peer = subprocess.run(
                [str(SPAWN), "--workspace", "w1", "--name", f"{role}-t1", "--label", role,
                 "--cwd", str(self.cwd), "--role", role, "--", "agy"],
                capture_output=True, text=True, env=self.env,
            )
            self.assertEqual(peer.returncode, 0, peer.stderr)
            peer_argv = self.start_argv()
            self.assertEqual(peer_argv[peer_argv.index("--model") + 1], "gemini-4-carbon-high", role)

        override = subprocess.run(
            [str(SPAWN), "--workspace", "w1", "--name", "implementer-custom", "--label", "impl",
             "--cwd", str(self.cwd), "--role", "implementer", "--agy-model", "gemini-4-hydrogen-high", "--", "agy"],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(override.returncode, 0, override.stderr)
        override_argv = self.start_argv()
        self.assertEqual(override_argv[override_argv.index("--model") + 1], "gemini-4-hydrogen-high")

    def spawn_on_agy(self, model, listed=(), rc=0):
        # A helper spawned on agy, given model unless None, where `agy models`
        # lists the names listed, as agy prints them, and exits rc: its argv
        # and the calls agy got.
        self.dialog.write_text("none\n")
        d = Path(self.tmp.name) / "agy"
        (d / "bin").mkdir(parents=True, exist_ok=True)
        (d / "listed").write_text("".join(f"{name}\tGemini\n" for name in listed))
        (d / "calls").write_text("")
        agy = d / "bin/agy"
        agy.write_text(f'#!/bin/sh\necho "$@" >>"{d}/calls"\ncat "{d}/listed"\nexit {rc}\n')
        agy.chmod(0o755)
        r = self.spawn_as("agy", ("--agy-model", model) if model else (), PATH=f"{d / 'bin'}:{self.env['PATH']}")
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.start_argv()
        self.assertEqual(argv[argv.index("--model") + 1], model or "gemini-4-carbon-high")
        return argv, (d / "calls").read_text()

    def registered(self, argv):
        # The custom models the file argv's --settings names holds, one only
        # the user may read, in the agent's scratch folder.
        path = Path(argv[argv.index("--settings") + 1])
        self.assertEqual(path.parent, scratch_of(self.env, "a1"))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        return json.loads(path.read_text())["customModelsConfig"]["customModels"]

    def test_spawn_agy_registers_a_helium_name_agy_does_not_list_for_that_session(self):
        # spec/domains/herdr-transport.spec.html#acceptance-agy-light.
        for level in ("high", "xhigh"):
            name = f"gemini-helium-{level}"
            for case, listed, rc in (("unlisted", ("gemini-4-carbon-high", f"{name}-old"), 0), ("unread", (name,), 1)):
                with self.subTest(level=level, case=case):
                    argv, calls = self.spawn_on_agy(name, listed, rc)
                    self.assertEqual(calls, "models\n")
                    self.assertEqual(self.registered(argv), {name: {"modelName": name, "apiProvider": "gemini"}})
                    self.assertEqual(argv[argv.index("--effort") + 1], level)

    def test_spawn_agy_registers_helium_beside_the_users_own_models_and_never_in_his_settings(self):
        # spec/domains/herdr-transport.spec.html#transport-model-unlisted.
        settings = Path(self.env["HOME"]) / ".gemini/antigravity-cli/settings.json"
        settings.parent.mkdir(parents=True)
        own = {"customModels": {"mine": {"modelName": "m1", "apiProvider": "openai", "apiKey": "k-secret"}}}
        settings.write_text(json.dumps({"customModelsConfig": own}))
        argv, _ = self.spawn_on_agy("gemini-helium-high")
        self.assertEqual(self.registered(argv), {
            **own["customModels"], "gemini-helium-high": {"modelName": "gemini-helium-high", "apiProvider": "gemini"}})
        self.assertNotIn("k-secret", " ".join(argv))
        self.assertEqual(json.loads(settings.read_text())["customModelsConfig"], own)

    def test_spawn_agy_registers_nothing_for_a_helium_name_agy_lists(self):
        # spec/domains/herdr-transport.spec.html#acceptance-agy-light-listed.
        argv, _ = self.spawn_on_agy("gemini-helium-high", ("gemini-4-carbon-high", "gemini-helium-high"))
        self.assertNotIn("--settings", argv)
        self.assertNotIn("--effort", argv)

    def test_spawn_agy_reads_no_model_list_for_any_other_model(self):
        # spec/domains/herdr-transport.spec.html#acceptance-agy-heavy.
        for model in (None, "gemini-4-neon-high"):
            with self.subTest(model=model):
                argv, calls = self.spawn_on_agy(model)
                self.assertEqual(calls, "")
                self.assertNotIn("--settings", argv)
                self.assertNotIn("--effort", argv)

    def test_reset_exited_agy_operator_pins_gemini_4_neon_high(self):
        self.dialog.write_text("none\n")
        contract = Path(self.env["HOME"]) / ".claude/agents/meta-operator.md"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text("# Meta-operator\n")
        op_toml = Path(self.session_dir()) / "operator.toml"
        op_toml.parent.mkdir(parents=True, exist_ok=True)
        op_toml.write_text(f'pane = "w-op:p1"\nruntime = "agy"\nname = "operator"\ncwd = "{self.cwd}"\n')
        self.panes.write_text("w-op:p1\n")
        r, _ = self.reset("--now")
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.start_argv()
        self.assertEqual(argv[argv.index("--kind") + 1], "agy")
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-high")

    def test_spawn_agy_preregisters_cwd_in_trusted_workspaces_preserving_existing_settings(self):
        self.dialog.write_text("none\n")
        contract = Path(self.env["HOME"]) / ".claude/agents/implementer.md"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text("# Implementer\n")
        settings_path = Path(self.env["HOME"]) / ".gemini/antigravity-cli/settings.json"

        # 1. Missing settings.json is created with canonical cwd in trustedWorkspaces.
        r1 = subprocess.run(
            [str(SPAWN), "--workspace", "w1", "--name", "impl-1", "--label", "impl-1",
             "--cwd", str(self.cwd), "--role", "implementer", "--", "agy"],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertTrue(settings_path.is_file())
        self.assertEqual(json.loads(settings_path.read_text()), {"trustedWorkspaces": [str(self.cwd.resolve())]})

        # 2. Existing settings keys are preserved and duplicate worktrees are not added twice.
        wt2 = Path(self.tmp.name) / "wt-new-lane"
        wt2.mkdir()
        settings_path.write_text(json.dumps({
            "colorScheme": "colorblind-friendly dark",
            "allowNonWorkspaceAccess": True,
            "trustedWorkspaces": [str(self.cwd.resolve())],
        }))
        for _ in range(2):
            r2 = subprocess.run(
                [str(SPAWN), "--workspace", "w1", "--name", "impl-2", "--label", "impl-2",
                 "--cwd", str(wt2), "--role", "implementer", "--", "agy"],
                capture_output=True, text=True, env=self.env,
            )
            self.assertEqual(r2.returncode, 0, r2.stderr)
        saved = json.loads(settings_path.read_text())
        self.assertEqual(saved["colorScheme"], "colorblind-friendly dark")
        self.assertTrue(saved["allowNonWorkspaceAccess"])
        self.assertEqual(saved["trustedWorkspaces"], [str(self.cwd.resolve()), str(wt2.resolve())])

    def test_spawn_agy_clears_project_trust_dialog_from_yes_or_no_row(self):
        contract = Path(self.env["HOME"]) / ".claude/agents/implementer.md"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text("# Implementer\n")
        for initial in ("agyyes", "agyno"):
            self.dialog.write_text(f"{initial}\n")
            r = subprocess.run(
                [str(SPAWN), "--workspace", "w1", "--name", f"impl-{initial}", "--label", "impl",
                 "--cwd", str(self.cwd), "--role", "implementer", "--", "agy"],
                capture_output=True, text=True, env={**self.env, "FAKE_START_NOT_READY": "1"},
            )
            self.assertEqual(r.returncode, 0, f"{initial}: {r.stderr}")
            self.assertEqual(self.dialog.read_text().strip(), "none", initial)
            self.assertFalse(self.wrong.exists(), f"{initial} confirmed refusal")

    # --- operator reset (herdr-transport.spec.html#transport-operator-reset)

    def transcript(self, sid, role="meta-operator", name="ops-10", goal="keep every lane advancing"):
        # Session sid's transcript, compact as Claude writes it: its name, its
        # role unless None, a message at its cwd, and its goal, not yet met.
        project = Path(self.env["HOME"]) / ".claude/projects/-home-admin-ops"
        project.mkdir(parents=True, exist_ok=True)
        path = project / f"{sid}.jsonl"
        path.write_text("".join(json.dumps({**r, "sessionId": sid}, separators=(",", ":")) + "\n" for r in (
            {"type": "agent-name", "agentName": name}, {"type": "agent-setting", "agentSetting": role},
            {"type": "user", "isSidechain": False, "cwd": str(self.cwd), "message": {"content": "go"}},
            {"type": "attachment", "attachment": {"type": "goal_status", "met": False, "condition": goal}})
            if r.get("agentSetting", role)))
        return path

    def recorded(self, p, **fields):
        # Stand-in p's session record, with fields added.
        record = Path(self.env["HOME"]) / f".claude/sessions/{p.pid}.json"
        record.write_text(json.dumps({**json.loads(record.read_text()), **fields}))

    def live_operator(self, title="ops-10", role="meta-operator", name="ops-10", **env):
        # The fleet operator's Claude, ops-10, idle in the pane its session's
        # operator.toml names, its stdin the pane's terminal and its record
        # naming no role, as on the box: its transcript does, and its process
        # carries env. title is its session's own; name None, Herdr knows it
        # by none, and role None, its transcript names none, as one started by
        # hand. Herdr holds its name two reads once it has ended.
        # Returns it, its pane and space, and the env the reset runs with.
        space = f"w-{uuid.uuid4()}"
        pane = f"{space}:p1"
        self.operator(pane)
        master, terminal = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, terminal)
        p = self.claude(pane, f"{space}:t1", space, "s-op", agent=None, name=title, stdin=terminal, **env)
        self.transcript("s-op", role=role, name=title)
        agent = Path(self.tmp.name) / "agent.json"
        agent.write_text(json.dumps({"result": {"agent": {
            "name": name, "pane_id": pane, "workspace_id": space, "agent_status": "done", "state_change_seq": 42}}}))
        return p, pane, space, {"FAKE_AGENT_GET_FILE": str(agent), **self.herdr_of(p.pid, 2)}

    def reset_env(self, tab, **env):
        # A reset's env in a shell of the box, in tab: every sleep instant and
        # logged, so ten quiet minutes pass at once. What it leaves running
        # in tab ends with the test.
        bindir = Path(self.tmp.name) / "sleepbin"
        if not bindir.exists():
            bindir.mkdir()
            (bindir / "sleep").write_text(f'#!/bin/sh\necho "sleep $1" >>"{self.log}"\n')
            (bindir / "sleep").chmod(0o755)
        self.addCleanup(self.reap, tab)
        return {**self.env, "PATH": f"{bindir}:{self.env['PATH']}", "HERDR_TAB_ID": tab, **env}

    def reset(self, *args, **env):
        # octo-lite-start --reload-operator args, run in a shell of the box;
        # its result once the reload it names, if any, has ended, and Herdr's
        # calls.
        tab = f"w-shell:t-{uuid.uuid4()}"
        r = subprocess.run([str(ROOT / "scripts/octo-lite-start"), "--reload-operator", *args],
                           capture_output=True, text=True, env=self.reset_env(tab, **env))
        if "reload name=" in r.stdout:
            self.reload_over(tab)
        return r, self.calls().splitlines()

    def at(self, calls, pattern):
        # The index of the first call matching pattern.
        return next(i for i, c in enumerate(calls) if re.fullmatch(pattern, c))

    def test_reset_reloads_the_operator_in_its_pane_on_the_brief_messages_naming_a_reset(self):
        # acceptance-operator-reset: run by a human in a shell, apart from the
        # operator, with --now it waits no quiet minutes; the operator is
        # asked for its brief, then started fresh in the same pane under its
        # name, role, and goal, on a message naming the reset.
        p, pane, space, env = self.live_operator()
        r, calls = self.reset("--now", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, f"reload name=ops-10 pane={pane}\n")
        self.gone(p, "the old operator was not ended")
        brief = re.escape(f"{self.session_dir()}/operator.brief.md")
        handover = self.at(calls, rf"agent prompt {pane} Reload for a reset: write {brief}, your brief, and answer"
                                  r" the annoyance question \(Write surface\), then end your turn\. --wait .*")
        start = self.at(calls, rf"agent start ops-10 --kind claude --pane {pane} -- .*")
        self.assertEqual(self.claude_args(), ["--name", "ops-10", "--agent", "meta-operator"])
        first = self.at(calls, rf"agent prompt {pane} Reloaded for a reset: read {brief} first\. --wait .*")
        goal = self.at(calls, rf"agent prompt {pane} /goal keep every lane advancing --wait .*")
        self.assertEqual(sorted([handover, start, first, goal]), [handover, start, first, goal])
        self.assertNotIn("sleep 60", calls, "--now waited for quiet minutes")
        self.assertFalse([c for c in calls if c.startswith(("tab ", "workspace "))], "it opened or closed a tab")

    def test_reset_waits_for_a_reload_not_yet_seen_running(self):
        # octo-lite.spec.html#acceptance-test-wait-rule: a setsid holds the
        # reload back, its tab not in its environment, as while it execs, until
        # a wait on it has looked and gone on waiting.
        gate, held = self.file("gate"), self.file("bin/setsid")
        self.addCleanup(gate.touch)
        real = shutil.which("setsid")
        held.write_text(f'#!/bin/sh\n[ "$1" = -f ] || exec {real} "$@"\nshift\n'
                        f'exec env -u HERDR_TAB_ID {real} -f sh -c \'until [ -e "$0" ]; do "$FAKE_SLEEP" 0.05; done; '
                        f'exec env HERDR_TAB_ID="$@"\' {gate} "$HERDR_TAB_ID" "$@"\n')
        held.chmod(0o755)

        def until(check, state):
            return progress.progressing(self.mark, lambda: check() or gate.touch(), state)
        self.until = until
        _, pane, _, env = self.live_operator()
        r, calls = self.reset("--now", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.at(calls, rf"agent prompt {pane} Reloaded for a reset: .*")

    def test_reset_of_an_operator_started_by_hand_starts_it_as_operator_under_its_contract(self):
        # acceptance-operator-reset-hand-started: a plain Claude, its title of
        # several words no name Herdr takes, its transcript naming no role.
        p, pane, space, env = self.live_operator(title="Operator role", role=None, name=None)
        r, calls = self.reset("--now", **env)
        self.assertEqual((r.returncode, r.stdout), (0, f"reload name=operator pane={pane}\n"), r.stderr)
        self.gone(p, "the old operator was not ended")
        named = self.at(calls, rf"agent rename {pane} operator")
        start = self.at(calls, rf"agent start operator --kind claude --pane {pane} -- .*")
        self.assertLess(named, self.at(calls, rf"agent prompt {pane} Reload for a reset: .*"))
        self.assertEqual(self.claude_args(), ["--name", "operator", "--agent", "meta-operator"])
        self.assertLess(start, self.at(calls, rf"agent prompt {pane} Reloaded for a reset: .*"))

    def test_reset_whose_fresh_operator_does_not_start_resumes_the_old_one_told_why(self):
        # acceptance-reload-refused: the same for one started by hand.
        p, pane, space, env = self.live_operator(title="Operator role", role=None, name=None)
        r, calls = self.reset("--now", FAKE_START_FAIL_FRESH="1", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(p, "the old operator was not ended")
        self.assertEqual(self.claude_args(), ["--name", "operator", "--agent", "meta-operator", "--resume", "s-op",
                                              "--model", "default", "--system-prompt-snapshot", "off"])
        self.at(calls, rf"delivered {pane} Your reload failed, so your old conversation goes on here\. Why: .*no pane.*")

    def test_reset_by_the_operator_itself_names_its_change_once_it_has_gone_quiet(self):
        # roles-contract-change: without --now it waits the ten quiet minutes.
        p, pane, space, env = self.live_operator()
        r, calls = self.reset("the every-role part", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        handover = self.at(calls, rf"agent prompt {pane} Reload for the every-role part: write .*")
        self.assertEqual(calls[:handover].count("sleep 60"), 10)
        self.at(calls, rf"agent prompt {pane} Reloaded for the every-role part: read .*")

    def test_reset_brings_home_a_conversation_sent_to_a_background_session(self):
        # acceptance-operator-reset-background: the pane's Claude parked its
        # conversation under job-1, a background session whose process carries
        # another pane's id. The reset stops it, ends the pane's Claude, and
        # resumes the conversation in the pane, so the hand-over and the goal
        # carried come from it, and no copy of it runs elsewhere. Its caller
        # runs under an agent's background-off env.
        p, pane, space, env = self.live_operator()
        env["CLAUDE_CODE_DISABLE_AGENT_VIEW"] = "1"
        self.recorded(p, kind="interactive", parkedJobId="job-1")
        bg = self.claude(f"{space}:p9", f"{space}:t9", space, "s-bg", agent="meta-operator", name="ops-10")
        self.recorded(bg, kind="bg", jobId="job-1")
        self.transcript("s-bg", goal="the goal it kept in the background")
        r, calls = self.reset("--now", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("ended", r.stdout, "the operator's own session was ended as a stray")
        for ended in (p, bg):
            self.gone(ended, "a copy of the conversation still runs")
        self.assertEqual(calls.count("claude stop job-1"), 1)
        stop = calls.index("claude stop job-1")
        home = self.at(calls, rf"agent start ops-10 --kind claude --pane {pane} -- .* --name ops-10 --settings \S+"
                              r" --agent meta-operator --resume s-bg --model default --system-prompt-snapshot off")
        handover = self.at(calls, rf"agent prompt {pane} Reload for a reset: .*")
        fresh = max(i for i, c in enumerate(calls) if c.startswith(f"agent start ops-10 --kind claude --pane {pane} "))
        self.assertEqual(self.claude_args(), ["--name", "ops-10", "--agent", "meta-operator"])
        goal = self.at(calls, rf"agent prompt {pane} /goal the goal it kept in the background --wait .*")
        self.assertEqual(sorted([stop, home, handover, fresh, goal]), [stop, home, handover, fresh, goal])

    def test_reset_whose_conversation_came_home_though_its_resume_failed_goes_on(self):
        # transport-reload: the pane decides. The resume gives up on a Claude
        # slow to boot, which then takes input: the hand-over reaches it.
        p, pane, space, env = self.live_operator()
        self.recorded(p, kind="interactive", parkedJobId="job-1")
        bg = self.claude(f"{space}:p9", f"{space}:t9", space, "s-bg", agent="meta-operator", name="ops-10")
        self.recorded(bg, kind="bg", jobId="job-1")
        self.transcript("s-bg")
        r, calls = self.reset("--now", FAKE_CLAUDE_BOOT="3", HERDR_SPAWN_READY_RETRIES="1", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        home = self.at(calls, rf"agent start ops-10 --kind claude --pane {pane} -- .* --resume s-bg .*")
        self.assertLess(home, self.at(calls, rf"delivered {pane} Reload for a reset: .*"))

    def test_reset_that_cannot_bring_the_conversation_home_shows_the_human(self):
        # transport-reload: the pane's old Claude ended first, and its
        # background conversation starts nowhere.
        p, pane, space, env = self.live_operator()
        self.recorded(p, kind="interactive", parkedJobId="job-1")
        bg = self.claude(f"{space}:p9", f"{space}:t9", space, "s-bg", agent="meta-operator", name="ops-10")
        self.recorded(bg, kind="bg", jobId="job-1")
        self.transcript("s-bg")
        r, calls = self.reset("--now", FAKE_START_FAIL_OTHER="1", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.at(calls, rf"notification show Reload of ops-10 failed --body The reload of ops-10 \({pane}\) failed: .*")
        self.assertFalse([c for c in calls if c.startswith("agent prompt ")], "it sent a message to no agent")

    def exited_operator(self):
        # A fleet operator whose Claude exited, its pane named in its
        # session's operator.toml: its session, ops-10's, is older than an
        # ended implementer's and than a running operator's of another Herdr
        # session, neither of which it is. Claude gave it a title of its own.
        space = f"w-{uuid.uuid4()}"
        pane = f"{space}:p1"
        self.operator(pane)
        twin = self.claude(f"{space}:p2", f"{space}:t2", space, "s-twin", agent="meta-operator",
                           HERDR_SESSION=f"test-{uuid.uuid4().hex}")
        for n, (sid, role, name) in enumerate((("s-old", "meta-operator", "Operator role"),
                                               ("s-impl", "implementer", "implementer-ann-1"),
                                               ("s-twin", "meta-operator", "ops-twin"))):
            os.utime(self.transcript(sid, role, name), (1_700_000_000 + n, 1_700_000_000 + n))
        return pane, space, twin

    def test_reset_of_an_exited_operator_starts_it_fresh_in_its_pane(self):
        # acceptance-operator-reset-exited: no hand-over is left to ask for.
        # Herdr knows it by no name now, so it starts as operator.
        pane, space, twin = self.exited_operator()
        self.panes.write_text(f"{pane}\n")
        r, calls = self.reset()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"pane={pane} ", r.stdout)
        self.at(calls, rf"agent start operator --kind claude --pane {pane} -- .*")
        self.assertEqual(self.claude_args(), ["--name", "operator", "--agent", "meta-operator"])
        state = re.escape(str(self.session_dir()))
        first = self.at(calls, rf"agent prompt {pane} Reloaded for a reset after your last session exited: read"
                               rf" {state}/operator\.brief\.md first; it may be older than"
                               rf" {state}/operator\.handoffs\.jsonl\. --wait .*")
        self.assertLess(first, self.at(calls, rf"agent prompt {pane} /goal keep every lane advancing --wait .*"))
        self.assertFalse([c for c in calls if c.startswith("tab ")], "it opened a tab")
        self.assertIsNone(twin.poll(), "it ended another Herdr session's operator")

    def test_reset_of_an_operator_whose_pane_is_gone_starts_it_in_a_new_tab_of_its_space(self):
        # acceptance-operator-reset-new-pane: the fresh operator writes its
        # new pane to operator.toml at launch, where every report reads it.
        pane, space, _ = self.exited_operator()
        r, calls = self.reset()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.at(calls, rf"tab create --workspace {space} --label operator --cwd {re.escape(str(self.cwd))} .*")
        self.assertIn("pane=w1:p1 ", r.stdout)
        self.at(calls, r"agent prompt w1:p1 Reloaded for a reset after your last session exited: .*")

    def test_reset_ends_every_other_operator_of_its_session_but_its_caller(self):
        # acceptance-operator-reset-stray: one started by hand in another
        # pane, its role in its transcript, and a background one, its role
        # in its record, end, each named; the caller, a record left at a
        # reused pid, another role, and another Herdr session's operator stay.
        # The caller runs under an agent's background-off env. The one in a
        # pane loses its record, so no restart brings it back
        # (transport-restart); another role's record stays.
        p, pane, space, env = self.live_operator()
        claude = lambda n, sid, **kw: self.claude(f"{space}:p{n}", f"{space}:t{n}", space, sid, **kw)
        stray = claude(3, "s-stray", agent=None, name="ops-11")
        self.transcript("s-stray", name="ops-11")
        self.record(f"{space}:p3", "ops-11", "meta-operator", "s-stray")
        self.record(f"{space}:p6", "implementer-ann-1", "implementer", "s-impl")
        bg = claude(9, "s-bg", agent="meta-operator", name="ops-12")
        self.recorded(bg, kind="bg", jobId="job-9")
        kept = [claude(5, "s-stale", agent="meta-operator", stale=True), claude(6, "s-impl"),
                claude(7, "s-other", agent="meta-operator", HERDR_SESSION=f"test-{uuid.uuid4().hex}")]
        d = Path(self.tmp.name)
        go, out, rc = d / "go", d / "out", d / "rc"
        caller = claude(4, "s-caller", agent="meta-operator", cmd=(
            "bash", "-c", 'until [ -e "$GO" ]; do "$REAL_SLEEP" 0.05; done; "$0" --reload-operator --now >"$OUT";'
            ' echo $? >"$RC"; exec "$REAL_SLEEP" 600', str(ROOT / "scripts/octo-lite-start")),
            **{**self.reset_env(f"{space}:t4", **env), "GO": str(go), "OUT": str(out), "RC": str(rc),
               "REAL_SLEEP": shutil.which("sleep"), "CLAUDE_CODE_DISABLE_AGENT_VIEW": "1"})
        go.touch()
        self.until(rc.exists, "the reset never returned")
        self.reload_over(f"{space}:t4")
        self.assertEqual(rc.read_text(), "0\n")
        self.assertEqual(sorted(out.read_text().splitlines()), [
            f"ended name=ops-11 pane={space}:p3", "ended name=ops-12 background=job-9",
            f"reload name=ops-10 pane={pane}"])
        for ended in (stray, bg):
            self.gone(ended, "a second operator still runs")
        self.assertIn(f"agent get {space}:p3", self.calls().splitlines(), "it did not wait for Herdr to free the name")
        self.assertNotIn(f"{space}:p3", self.records())
        self.assertIn(f"{space}:p6", self.records())
        self.assertIn("claude stop job-9", self.calls().splitlines())
        for q in [caller, *kept]:
            self.assertIsNone(q.poll(), "it ended a Claude no stray")

    def test_reset_with_no_operator_toml_is_refused_ending_nothing(self):
        space = f"w-{uuid.uuid4()}"
        stray = self.claude(f"{space}:p3", f"{space}:t3", space, "s-stray", agent="meta-operator")
        r, calls = self.reset("--now")
        self.assertEqual(r.returncode, 66, r.stderr)
        self.assertIn(f"{self.session_dir()}/operator.toml", r.stderr)
        self.assertEqual((r.stdout, calls), ("", []))
        self.assertIsNone(stray.poll(), "a refused reset ended a Claude")

    def handed_to(self, pane, model, name="ops-10"):
        # The fresh Claude in pane carries model in its env and system prompt.
        self.assertEqual(self.exported_in(pane), str(model))
        self.assertEqual(self.claude_prompt(), self.part(name) + "\n" + model.read_text())

    def test_reset_from_a_shell_with_no_model_keeps_the_old_operators(self):
        # acceptance-operator-reset-model, transport-reload: the operator, in
        # a folder of no repository on a box with no default, was started with
        # a model; the reset's shell carries none, so the fresh operator
        # inherits the old one's, never the caller's.
        model = self.model_in(self.cwd, "# Operator model\n")
        p, pane, space, env = self.live_operator(OCTO_LITE_OPERATING_MODEL=str(model), OCTO_LITE_OPERATING_MODEL_HANDED=f":{model}")
        r, calls = self.reset("--now", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(p, "the old operator was not ended")
        self.handed_to(pane, model)

    def test_reset_given_a_model_hands_it_to_the_live_operator(self):
        # acceptance-operator-reset-given-model: the operator started without
        # one; the reset names a file, which the fresh operator runs with.
        model = self.model_in(self.cwd, "# Given model\n")
        p, pane, space, env = self.live_operator()
        r, calls = self.reset("--now", "--operating-model", str(model), **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(p, "the old operator was not ended")
        self.at(calls, rf"agent prompt {pane} Reload for a reset: .*")
        self.handed_to(pane, model)

    def test_reset_given_a_model_hands_it_to_an_exited_operators_fresh_start(self):
        # acceptance-operator-reset-given-model, exited: no Claude in the pane,
        # the fresh start takes the file all the same.
        model = self.model_in(self.cwd, "# Given model\n")
        pane, space, twin = self.exited_operator()
        self.panes.write_text(f"{pane}\n")
        r, calls = self.reset("--operating-model", str(model))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"operating_model={model}", r.stdout)
        self.at(calls, rf"agent prompt {pane} Reloaded for a reset after your last session exited: .*")
        self.handed_to(pane, model, "operator")

    # --- restart (herdr-transport.spec.html#transport-restart) -------------

    def records(self):
        # The records herdr-spawn keeps in the caller's session, by pane.
        running = self.session_dir() / "running"
        return {f.name: json.loads(f.read_text()) for f in running.iterdir()} if running.exists() else {}

    def record(self, pane, name, role, session, cwd=None, model=None):
        # A record of the Claude agent name running in pane, as herdr-spawn
        # keeps one: at cwd, else the test's, handed operating model file
        # model, else none.
        running = self.session_dir() / "running"
        running.mkdir(parents=True, exist_ok=True)
        (running / pane).write_text(json.dumps(
            {"pane": pane, "name": name, "role": role, "cwd": str(cwd or self.cwd), "session": session,
             "operating_model": str(model) if model else None}) + "\n")

    def test_a_spawn_keeps_a_record_of_its_claude_agent_as_a_parked_line_names_it(self):
        # transport-restart: a start in a new tab, given a model, and a resume
        # in a pane, its parked line naming no role, given none, each keep one
        # record of the Claude agent in the pane, in the caller's session, the
        # operating model handed as the parked line names it; a Codex agent
        # none.
        self.dialog.write_text("none\n")
        r = self.spawn_codex()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.records(), {})
        model = self.model_in(self.cwd, "# Model\n")
        for argv in (["--workspace", "w1", "--label", "L", "--name", "implementer-ann-1", "--role", "implementer",
                      "--operating-model", str(model)],
                     ["--pane", "w3:p7", "--name", "ann45", "--resume", "s-1"]):
            r = subprocess.run([str(SPAWN), *argv, "--cwd", str(self.cwd), "--", "claude"], capture_output=True,
                               text=True, env=self.env, cwd=self.cwd)
            self.assertEqual(r.returncode, 0, r.stderr)
        cwd = str(self.cwd.resolve())
        self.assertEqual(self.records(), {
            "w1:p1": {"pane": "w1:p1", "name": "implementer-ann-1", "role": "implementer", "cwd": cwd, "session": "s-new",
                      "operating_model": str(model)},
            "w3:p7": {"pane": "w3:p7", "name": "ann45", "role": None, "cwd": cwd, "session": "s-1",
                      "operating_model": None}})

    def test_a_close_or_a_park_drops_the_record_of_each_agent_it_ends(self):
        # transport-restart: a tab's close drops its panes' records, a space's
        # close its panes', and a park its pane's, and none other.
        self.record("w1:p1", "implementer-ann-1", "implementer", "s-1")
        self.record("w1:p2", "implementer-ann-2", "implementer", "s-2")
        self.record("w2:p1", "ann46", "orchestrator", "s-3")
        panes = {"result": {"panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1", "workspace_id": "w1"},
                                      {"pane_id": "w1:p2", "tab_id": "w1:t2", "workspace_id": "w1"}]}}
        for closed, left in (("w1:t1", {"w1:p2", "w2:p1"}), ("w1", {"w2:p1"})):
            r = subprocess.run([str(CLOSE), closed], capture_output=True, text=True,
                               env={**self.env, "FAKE_PANE_LIST": json.dumps(panes)})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(set(self.records()), left)
        space = f"w-{uuid.uuid4()}"
        self.record(f"{space}:p1", "implementer-ann-1", "implementer", "s-1")
        p, r, pane, *_ = self.park(space=space)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(set(self.records()), {"w2:p1"})
        self.assertNotIn("operating_model", json.loads(r.stdout), "a record naming no model")

    def test_a_spawn_into_a_pane_clears_it_and_answers_trust_until_claude_reports_its_status(self):
        # transport-spawn-fail, acceptance-resume-trust, acceptance-restart-trust:
        # a resume in a pane at a folder Claude keeps no trust for, its refusal
        # highlighted as for a folder once declined, is trusted, never refused;
        # the pane's screen is cleared before the agent starts.
        self.dialog.write_text("no\n")
        r = subprocess.run([str(SPAWN), "--pane", "w3:p7", "--name", "ann45", "--role", "orchestrator",
                            "--resume", "s-1", "--", "claude"], capture_output=True, text=True,
                           env={**self.env, "FAKE_CLAUDE_BOOT": "3"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.wrong.exists(), "confirmed while 'No, exit' was highlighted")
        self.assertEqual(self.dialog.read_text().strip(), "none")
        calls = self.calls().splitlines()
        self.assertLess(self.at(calls, r"pane run w3:p7 export .*; clear"), self.at(calls, r"agent start ann45 .*"))
        self.assertIn("pane send-keys w3:p7 Enter", calls)

    def restore(self, **env):
        # octo-lite-start --restore, run in a shell of the box, every sleep
        # instant; its result and Herdr's calls of that run.
        bindir = Path(self.tmp.name) / "quietbin"
        bindir.mkdir(exist_ok=True)
        (bindir / "sleep").write_text("#!/bin/sh\n")
        (bindir / "sleep").chmod(0o755)
        self.log.unlink(missing_ok=True)
        r = subprocess.run([str(self.root / "scripts/octo-lite-start"), "--restore"], capture_output=True, text=True,
                           env={**self.env, "PATH": f"{bindir}:{self.env['PATH']}", **env})
        return r, self.calls()

    def test_restore_resumes_each_recorded_agent_in_its_free_pane_the_operator_last_naming_them(self):
        # acceptance-restart-listed, -told, -operator, transport-restart: after
        # a restart, Herdr has every pane but one, each a shell, but one a
        # worker Herdr's live handoff kept running. Each recorded agent in a
        # free pane is resumed there under its name, role, and session, then
        # told the box restarted, then sent its goal; the operator last, also
        # told which came back and which did not, with the reason: an owner
        # whose transcript is neither on the box nor in its archive. The gone
        # pane's record is dropped, as that pane never comes back, though
        # never while Herdr is too loaded to answer. Run again, it resumes
        # nothing. Each record names no operating model, so each resume is
        # given none and hands none (acceptance-restart-model).
        self.archive_box()
        self.operator("w3:p1")
        for pane, name, role, sid, goal in (("w1:p1", "ann45", "orchestrator", "s-a", "ship ANN-45"),
                                            ("w1:p2", "implementer-ann-1", "implementer", "s-b", None),
                                            ("w2:p1", "ann46", "orchestrator", "s-c", None),
                                            ("w3:p1", "ops-10", "meta-operator", "s-op", "keep every lane advancing"),
                                            ("w9:p1", "ann47", "orchestrator", "s-d", None)):
            self.record(pane, name, role, sid)
            if goal:
                self.transcript(sid, role=role, name=name, goal=goal)
        self.panes.write_text("w1:p1\nw1:p2\nw2:p1\nw3:p1\n")
        self.gone_file.write_text("w1:p1\nw2:p1\nw3:p1\nw9:p1\n")
        unavailable = Path(self.tmp.name) / "unavailable"
        unavailable.touch()
        r, calls = self.restore(FAKE_UNAVAILABLE=str(unavailable))
        self.assertEqual((r.returncode, r.stdout), (0, "back: none\nfailed: none\n"), r.stderr)
        self.assertEqual(set(self.records()), {"w1:p1", "w1:p2", "w2:p1", "w3:p1", "w9:p1"},
                         "a moment Herdr was too loaded to answer dropped a record")
        unavailable.unlink()
        r, calls = self.restore()
        reason = ("octo-lite-archive: s-c is neither on the box nor in the archive "
                  "herdr-spawn: session s-c: its restore from the archive failed; not resumed")
        self.assertEqual((r.returncode, r.stdout), (1, f"back: ann45 (w1:p1); ops-10 (w3:p1)\n"
                                                       f"failed: ann46 (w2:p1): {reason}\n"), r.stderr)
        self.assertEqual(re.findall(r"^agent start (\S+) --kind claude --pane (\S+) -- .* --agent (\S+) --resume (\S+) ",
                                    calls, re.M),
                         [("ann45", "w1:p1", "orchestrator", "s-a"), ("ops-10", "w3:p1", "meta-operator", "s-op")])
        self.assertNotIn(HANDED[0], calls, "a record naming no model was resumed with one")
        told = "The box restarted, so every background task, wait, and server of yours ended."
        self.assertEqual(re.findall(r"^agent prompt (\S+) (.*) --wait ", calls, re.M), [
            ("w1:p1", told), ("w1:p1", "/goal ship ANN-45"),
            ("w3:p1", f"{told} Came back: ann45 (w1:p1). Resume failed: ann46 (w2:p1): {reason}."),
            ("w3:p1", "/goal keep every lane advancing")])
        self.assertEqual(set(self.records()), {"w1:p1", "w1:p2", "w2:p1", "w3:p1"}, "a gone pane's record outlived it")
        r, calls = self.restore()
        self.assertEqual((r.returncode, r.stdout), (1, f"back: none\nfailed: ann46 (w2:p1): {reason}\n"), r.stderr)
        self.assertNotRegex(calls, r"agent (start|prompt) ")

    def test_restore_gives_each_agent_the_operating_model_its_record_names(self):
        # acceptance-restart-model, transport-restart: a lane in a repository
        # that keeps model A was started with B, a file of another
        # repository's clone; the fleet operator works in the box user's
        # home, no repository, started with C, on a box with no default.
        # After a restart, each resumes with the model its record names, in
        # its prompt and its pane's env: the owner with B, never A, the
        # operator with C, never none.
        self.dialog.write_text("none\n")
        self.box_with_onboarding()
        self.operator("w3:p1")
        lane = self.clone("lane", "git@github.com:o/lane.git")
        a = self.model_in(lane, "# A\n")
        self.assertEqual(self.spawn(["--operating-model", str(a)], cwd=lane).returncode, 0, "A kept as the lane's")
        # The restart ends the Claude that spawn started in w1:p1.
        claudes = Path(self.env["FAKE_CLAUDES"])
        end_claudes(claudes)
        for pid in claudes.read_text().split():
            self.ended(int(pid), "the restart left a Claude running")
        b = self.model_in(self.clone("other", "git@github.com:o/other.git"), "# B\n")
        c = self.model_in(Path(self.env["HOME"]), "# C\n", name="operator.md")
        self.record("w1:p1", "ann45", "orchestrator", "s-a", cwd=lane, model=b)
        self.record("w3:p1", "ops-10", "meta-operator", "s-op", cwd=self.env["HOME"], model=c)
        self.transcript("s-a", role="orchestrator", name="ann45", goal="ship ANN-45")
        self.transcript("s-op")
        self.panes.write_text("w1:p1\nw3:p1\n")
        self.gone_file.write_text("w1:p1\nw3:p1\n")
        r, calls = self.restore()
        self.assertEqual((r.returncode, r.stdout), (0, "back: ann45 (w1:p1); ops-10 (w3:p1)\nfailed: none\n"), r.stderr)
        self.assertEqual(re.findall(r"^agent start (\S+) --kind claude --pane (\S+) ", calls, re.M),
                         [("ann45", "w1:p1"), ("ops-10", "w3:p1")])
        for pane, name, model, repo in (("w1:p1", "ann45", b, "o/lane"), ("w3:p1", "ops-10", c, "")):
            with self.subTest(pane=pane):
                self.assertEqual(self.claude_prompt(pane), self.part(name) + "\n" + model.read_text())
                self.assertEqual([self.exported_in(pane, var) for var in HANDED], [str(model), f"{repo}:{model}"])


    # --- disk (spec/domains/disk.spec.html) -------------------------------

    def tab_env(self, var):
        # The value of var the last tab create exported into its tab.
        return re.findall(rf"tab create .*--env {var}=(\S*)", self.log.read_text())[-1]

    def made(self, folder, *names):
        # A scratch folder holding temporary files its agent made.
        for name in names or ("tmp.x1/run.log",):
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text("made")
        return folder

    def tree(self, root):
        # Every path under root, with each file's content.
        return {str(p.relative_to(root)): p.read_text() if p.is_file() else None
                for p in sorted(root.rglob("*")) if ".git" not in p.relative_to(root).parts}

    def folder(self, name, key=None, root=None):
        # The scratch folder of agent name in Herdr session key, else the
        # caller's, or under root, as an earlier octo-lite put it in the
        # user's cache folder.
        folder = scratch_of(self.env, name, key)
        return root / folder.name if root else folder

    def test_spawn_gives_each_agent_an_empty_scratch_folder_of_its_own_as_tmpdir(self):
        # acceptance-disk-scratch-own, scratch-folder: in octo-lite's folder at
        # the top of the user's home, named after its session and agent name,
        # exported as HOME is, on every runtime; what the agent's programs
        # make lands in it.
        self.dialog.write_text("none\n")
        for runtime in ("claude", "codex", "pi"):
            r = self.spawn_as(runtime)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.tab_env("TMPDIR"), str(self.folder("a1")))
        r = subprocess.run([str(SPAWN), "--workspace", "w1", "--name", "implementer-ann-2", "--label", "L",
                            "--cwd", str(self.cwd), "--role", "r", "--", "claude"],
                           capture_output=True, text=True, env={**self.env, "HERDR_SESSION": "s2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        worker = Path(self.tab_env("TMPDIR"))
        self.assertEqual(worker, self.folder("implementer-ann-2", "s2"))
        self.assertEqual(list(worker.iterdir()), [], "a new scratch folder is empty")
        made = subprocess.run(["sh", "-c", "mktemp -d; python3 -c 'import tempfile; print(tempfile.mkdtemp())'"],
                              capture_output=True, text=True, check=True, env={**self.env, "TMPDIR": str(worker)})
        for folder in made.stdout.split():
            self.assertEqual(Path(folder).parent, worker, "a temporary folder outside the agent's scratch")

    def test_the_scratch_folder_is_private_at_the_top_of_the_users_home(self):
        # acceptance-disk-scratch-private, scratch-folder: on disk in a folder
        # of octo-lite's own at the top of the user's home, which only the
        # user can enter, whatever the umask; never in the user's cache folder,
        # wherever XDG_CACHE_HOME moves it.
        self.dialog.write_text("none\n")
        r = subprocess.run(["sh", "-c", 'umask 000; exec "$@"', "sh", str(SPAWN), "--workspace", "w1",
                            "--name", "a1", "--label", "L", "--cwd", str(self.cwd), "--role", "r", "--", "claude"],
                           capture_output=True, text=True,
                           env={**self.env, "XDG_CACHE_HOME": str(Path(self.tmp.name) / "xdg-cache")})
        self.assertEqual(r.returncode, 0, r.stderr)
        folder = Path(self.tab_env("TMPDIR"))
        self.assertEqual(folder.parent, Path(self.tmp.name) / ".ol")
        for made in (folder.parent, folder):
            self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o700, made)

    def test_a_suite_nesting_30_characters_under_a_short_homes_scratch_starts_chromium(self):
        # acceptance-disk-scratch-browser, scratch-folder: in a home of 15
        # characters, Chromium starts in a folder 30 characters under the
        # scratch folder. Full Chromium in a persistent context makes the
        # socket under TMPDIR that a long path breaks; Playwright's headless
        # shell makes none. /tmp is the one folder short enough to hold the home.
        home = tempfile.TemporaryDirectory(prefix="ol", dir="/tmp")
        self.addCleanup(home.cleanup)
        self.assertEqual(len(home.name), 15)
        scratch = subprocess.run([str(STATE), "--scratch", "implementer-ann-1"], capture_output=True, text=True,
                                 check=True, env={**self.env, "HOME": home.name}).stdout.strip()
        deepest = Path(scratch, "n" * 9, "n" * 9, "n" * 9)
        self.assertEqual(len(str(deepest)) - len(scratch), 30)
        deepest.mkdir(parents=True)
        r = progress.run(["node", "-e", "require('playwright-core').chromium.launchPersistentContext("
                          "process.argv[1], { channel: 'chromium' }).then(c => c.close())",
                          str(Path(self.tmp.name) / "profile")], cwd=ROOT,
                         env={**os.environ, "TMPDIR": str(deepest)})
        self.assertEqual(r.returncode, 0, f"Chromium did not start in {deepest}:\n{r.stderr}")

    def test_resume_and_lane_start_give_the_agent_its_scratch_folder(self):
        # scratch-folder: a resumed agent and a lane owner started by
        # octo-lite-start each get theirs.
        self.dialog.write_text("none\n")
        r = self.spawn(extra=["--resume", "s-1"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.tab_env("TMPDIR"), str(self.folder("a1")))
        r = self.start("--name", "ann45")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.tab_env("TMPDIR"), str(self.folder("ann45")))
        self.assertTrue(self.folder("ann45").is_dir())

    def listing(self, *agents):
        # Herdr's agent list: (name, tab, space) each.
        return json.dumps({"result": {"agents": [
            {"name": n, "pane_id": f"{t}-p", "tab_id": t, "workspace_id": w} for n, t, w in agents]}})

    def agent_in(self, name, tab, space, **env):
        # The pane's shell of agent name in tab, carrying the scratch folder
        # its tab was given as TMPDIR, made with files in it; the folder.
        folder = self.made(self.folder(name, env.get("HERDR_SESSION")))
        self.tagged(tab, space, TMPDIR=str(folder), **env)
        return folder

    def test_close_removes_the_scratch_folder_of_the_agent_it_closes(self):
        # acceptance-disk-scratch-close, scratch-end: once its processes are
        # stopped; the owner's own stays.
        space = f"w-{uuid.uuid4()}"
        tab = f"{space}:t2"
        mine = self.made(self.folder("implementer-ann-1"))
        worker = self.tagged(tab, space, TMPDIR=str(mine))
        owner = self.agent_in("ann45", f"{space}:t1", space)
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, env={
            **self.env, "FAKE_AGENT_LIST": self.listing(("ann45", f"{space}:t1", space),
                                                         ("implementer-ann-1", tab, space))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(worker)
        self.assertFalse(mine.exists(), "the closed worker's scratch folder is left")
        self.assertEqual(self.tree(owner), {"tmp.x1": None, "tmp.x1/run.log": "made"})
        self.assertEqual(self.closed_line(r.stdout),
                         {"kind": "closed", "tab": tab, "close_rc": 0, "killed": 1, "removed": [], "kept": []})

    def test_close_removes_a_scratch_folder_holding_folders_its_agent_made_read_only(self):
        # acceptance-disk-scratch-read-only, scratch-end,
        # acceptance-disk-own-only-rule: nested folders the agent cannot write
        # in, as a fixture's bundle folders are (dr-xrwxr-x), one it cannot
        # even enter, holding a hard link to a read-only file outside, and a
        # symlink to a read-only folder outside: every file and folder outside
        # keeps its contents and mode.
        tab = f"w1:t-{uuid.uuid4()}"
        folder = self.made(self.folder("implementer-ann-1"))
        outside = Path(self.tmp.name) / "outside"
        (outside / "ro").mkdir(parents=True)
        (outside / "ro/kept").write_text("theirs")
        (outside / "log").write_text("theirs")
        inner = folder / "bundle/inner/sealed"
        inner.mkdir(parents=True)
        os.link(outside / "log", inner / "log")
        (folder / "bundle/out").symlink_to(outside / "ro")
        modes = {outside / "log": 0o444, outside / "ro/kept": 0o444, outside / "ro": 0o555,
                 inner: 0o000, inner.parent: 0o575, inner.parent.parent: 0o575}
        for path, mode in modes.items():
            os.chmod(path, mode)
        self.tagged(tab, TMPDIR=str(folder))
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(folder.exists(), "the read-only folders kept the scratch folder")
        self.assertEqual(r.stderr, "")
        for path in (outside / "log", outside / "ro/kept", outside / "ro"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), modes[path], path)
        self.assertEqual(((outside / "log").read_text(), (outside / "ro/kept").read_text()), ("theirs", "theirs"))

    def test_close_removes_the_scratch_folder_once_its_processes_have_exited(self):
        # scratch-end: once it has stopped the processes; one that writes to
        # its scratch as it shuts down, as a dying browser does, leaves nothing.
        tab = f"w1:t-{uuid.uuid4()}"
        folder = self.made(self.folder("implementer-ann-1"))
        dying = subprocess.Popen(
            ["bash", "-c", 'trap \'sleep 0.5; mkdir -p "$0/late"; echo x >"$0/late/f"; exit\' TERM; echo; '
                           'while :; do sleep 0.1; done', str(folder)],
            start_new_session=True, stdout=subprocess.PIPE, env={**self.env, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w1",
                                         "TMPDIR": str(folder)})
        self.addCleanup(lambda: (dying.kill(), dying.wait(), dying.stdout.close()))
        dying.stdout.readline()  # its trap is set
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(progress.ended(dying), 0)
        self.assertFalse(folder.exists(), "removed before its process had exited")

    def test_close_removes_the_scratch_folder_at_5s_while_a_process_it_closed_still_runs(self):
        # scratch-end, acceptance-disk-own-only-rule: one inside what it
        # closed, as a TERM handler slower than 5s, a graceful server, or a
        # recorder finalizing, and what its handler starts, keeps no folder:
        # nothing would remove it later.
        tab = f"w1:t-{uuid.uuid4()}"
        folder = self.made(self.folder("implementer-ann-1"))
        slow = subprocess.Popen(["bash", "-c", "trap 'sleep 60; exit' TERM; echo; while :; do sleep 0.1; done"],
                                start_new_session=True, stdout=subprocess.PIPE, env={**self.env, "HERDR_TAB_ID": tab,
                                                             "HERDR_WORKSPACE_ID": "w1", "TMPDIR": str(folder)})
        self.addCleanup(lambda: (os.killpg(slow.pid, signal.SIGKILL), slow.wait(), slow.stdout.close()))
        slow.stdout.readline()  # its trap is set
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNone(slow.poll(), "its TERM handler ended before 5s")
        self.assertFalse(folder.exists(), "a process the close ended, still running at 5s, kept the folder")

    def test_close_removes_the_worktree_of_a_process_it_closed_that_exits_after_5s(self):
        # close-worktree, acceptance-disk-own-only-rule: one inside what it
        # closed, still running at 5s, that exits as the close removes its
        # scratch folder, is no live process keeping its worktree, unreaped
        # too, as here till the close ends. Read-only folders, each made
        # writable as the removal reaches it, keep the removal running once it
        # has exited.
        space = f"w-{uuid.uuid4()}"
        tree = self.committed(self.lane(self.checkout())).resolve()
        folder = self.made(self.folder("implementer-ann-1"))
        for n in range(100):
            (folder / f"ro{n}").mkdir(mode=0o500)
        folder.chmod(0o500)
        slow = subprocess.Popen(
            [sys.executable, "-c", "import os, signal, sys, time\n"
             "signal.signal(signal.SIGTERM, signal.SIG_IGN)\nprint(flush=True)\n"
             "while not os.access(sys.argv[1], os.W_OK): time.sleep(0.01)", str(folder)],
            stdout=subprocess.PIPE, cwd=tree / "web", start_new_session=True,
            env={**self.env, "HERDR_TAB_ID": f"{space}:t2", "HERDR_WORKSPACE_ID": space, "TMPDIR": str(folder)})
        self.addCleanup(lambda: (slow.kill(), slow.wait(), slow.stdout.close()))
        slow.stdout.readline()  # it ignores TERM
        line = self.close_in(tree / "web", space=space)
        self.assertEqual(progress.ended(slow), 0)
        self.assertFalse(folder.exists())
        self.assertEqual((line["removed"], line["kept"]), ([str(tree)], []))

    def test_closing_a_lane_space_removes_every_scratch_folder_of_its_agents_only(self):
        # acceptance-disk-lane-space, lane-close: another lane's agents keep theirs.
        space, other = f"w-{uuid.uuid4()}", f"w-{uuid.uuid4()}"
        agents = (("ann45", f"{space}:t1", space), ("implementer-ann-1", f"{space}:t2", space),
                  ("ann46", f"{other}:t1", other), ("implementer-ann-9", f"{other}:t2", other))
        for agent in agents:
            self.agent_in(*agent)
        r = subprocess.run([str(CLOSE), space], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(*agents)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(self.scratch.iterdir()), sorted(map(self.folder, ("ann46", "implementer-ann-9"))))

    def test_closing_a_tab_or_space_removes_a_parked_agents_scratch_folder(self):
        # scratch-end, acceptance-disk-lane-space: Herdr lists no agent in a
        # parked agent's pane, whose shell still carries its scratch folder:
        # an integrator parked between rounds, closed at teardown, and a
        # parked owner in a finished lane's space.
        for closed in ("tab", "space"):
            space = f"w-{uuid.uuid4()}"
            folder = self.agent_in("integrator-ann-1" if closed == "tab" else "ann45", f"{space}:t2", space)
            r = subprocess.run([str(CLOSE), f"{space}:t2" if closed == "tab" else space],
                               capture_output=True, text=True, env=self.env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(folder.exists(), f"closing its {closed} left the parked agent's scratch folder")

    def test_close_removes_only_its_own_sessions_scratch_folder(self):
        # acceptance-disk-scratch-session: agent names and tab ids repeat
        # across sessions.
        other = f"s-{uuid.uuid4()}"
        here, there = (self.agent_in("implementer-ann-1", "w1:t2", "w1", **({"HERDR_SESSION": key} if key else {}))
                       for key in (None, other))
        listed = self.listing(("implementer-ann-1", "w1:t2", "w1"))
        r = subprocess.run([str(CLOSE), "w1:t2"], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": listed})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(here.exists())
        self.assertTrue((there / "tmp.x1/run.log").exists(), "closed another session's scratch")
        r = subprocess.run([str(CLOSE), "w1:t2"], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": listed, "HERDR_SESSION": other})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(there.exists())

    def test_close_keeps_a_scratch_folder_a_live_process_outside_it_still_uses(self):
        # acceptance-disk-own-only-rule, scratch-end: the folder is named by
        # session and agent name, so an agent spawned again under the name of
        # one whose tab is still open shares it, as a dead owner relaunched in
        # a new space, or a dead worker respawned, does; so does the Herdr
        # server, whose environment a tab started without one gets, and a
        # suite that agent runs, in a folder under it. Closing the old tab
        # ends what it ran and keeps the folder, with its files, while any of
        # them runs.
        sharers = {"agent spawned again": ({"HERDR_TAB_ID": "w9:t3", "HERDR_WORKSPACE_ID": "w9"}, ""),
                   "Herdr server": ({}, ""),
                   "suite under it": ({"HERDR_TAB_ID": "w9:t3", "HERDR_WORKSPACE_ID": "w9"}, "/unit-1")}
        server = self.socket()
        sessions = json.loads(self.env["FAKE_SESSION_LIST"])["sessions"] + [self.session("second", server)]
        for sharer, (tags, under) in sharers.items():
            tab = f"w1:t-{uuid.uuid4()}"
            folder = self.made(self.folder("implementer-ann-1"))
            old = self.tagged(tab, "w1", TMPDIR=str(folder))
            live = subprocess.Popen(["sleep", "600"], start_new_session=True,
                                    pass_fds=() if tags else (server.fileno(),),
                                    env={**self.env, **tags, "TMPDIR": f"{folder}{under}"})
            self.addCleanup(lambda p=live: (p.kill(), p.wait()))
            r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                               env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1")),
                                    "FAKE_PANE_LIST": self.open_panes(tab, "w9:t3"),
                                    "FAKE_SESSION_LIST": json.dumps({"sessions": sessions})})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.gone(old)
            self.assertIsNone(live.poll(), f"the close ended the {sharer}")
            self.assertEqual(self.tree(folder), {"tmp.x1": None, "tmp.x1/run.log": "made"},
                             f"the close removed the scratch folder the {sharer} uses")
            live.kill()
            live.wait()

    def serving(self, folder):
        # A server answering with the files of its working folder, folder, as
        # Python's does, and its port.
        p = subprocess.Popen([sys.executable, "-u", "-m", "http.server", "0", "--bind", "127.0.0.1"], cwd=folder,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True,
                             env=self.env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        return p, int(re.search(r"port (\d+)", p.stdout.readline()).group(1))

    def answer(self, server, port, name):
        # What server, on port, answers for file name: judged by server alone, as
        # a curl left waiting wakes each second, so it never reads as stalled.
        p = subprocess.Popen(["curl", "-fsS", "--noproxy", "*", f"http://127.0.0.1:{port}/{name}"],
                             stdout=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        self.progressing(server, lambda: p.poll() is not None, f"the server never answered for {name}")
        return p.stdout.read()

    def test_close_keeps_a_scratch_folder_a_service_its_agent_started_works_in(self):
        # acceptance-disk-scratch-close-cwd, scratch-end: run by the box's
        # service manager, so it outlives the worker's tab, its working folder
        # in the worker's scratch folder, its TMPDIR elsewhere.
        tab = f"w1:t-{uuid.uuid4()}"
        folder = self.made(self.folder("implementer-ann-1"), "site/index.html")
        worker = self.tagged(tab, "w1", TMPDIR=str(folder))
        server, port = self.serving(folder / "site")
        self.cgroups({server.pid: "/user.slice/user@1000.service/app.slice/run-u7.service"})
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(worker)
        self.assertEqual(self.tree(folder), {"site": None, "site/index.html": "made"})
        self.assertEqual(self.answer(server, port, "index.html"), "made")

    # --- what names no tab -------------------------------------------------

    def cgroups(self, own):
        # The cgroup ps reports of each process: own's, by pid, else that of
        # the service Herdr runs in, whichever this test runs in.
        lines = Path(self.tmp.name) / "cgroups"
        lines.write_text("".join(f"{pid} 0::{path}\n" for pid, path in own.items()))
        ps = Path(self.tmp.name) / "bin/ps"
        real = shutil.which("ps")
        ps.write_text(f'''#!/usr/bin/env bash
[[ "$*" == *cgroup* ]] || exec {real} "$@"
{real} "$@" | awk -v own={shlex.quote(str(lines))} \\
  'BEGIN {{ while ((getline <own) > 0) at[$1] = $2 }}
   {{ print $1, $2, ($1 in at) ? at[$1] : "0::/user.slice/user@1000.service/app.slice/herdr.service" }}'
''')
        ps.chmod(0o755)

    def ends_whole(self, p):
        # p's process group ends with the test, and p's output is closed.
        def end():
            with contextlib.suppress(ProcessLookupError):  # the close ended it
                os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            p.stdout.close()
        self.addCleanup(end)

    def untagged(self, *argv, cwd="/", env=None):
        # argv run apart with no environment but env, as a program that
        # overwrote its own shows, and each pid it prints first, one a line.
        p = subprocess.Popen(argv, cwd=cwd, env=env or {}, start_new_session=True, stdout=subprocess.PIPE, text=True)
        self.ends_whole(p)
        return p

    def detached(self, **env):
        # The pid of a process that names what env does and whose starter has
        # exited, so it runs under no pane's shell.
        return int(subprocess.run(["bash", "-c", "sleep 600 >/dev/null 2>&1 & echo $!"], capture_output=True, text=True,
                                  start_new_session=True, env={**self.env, **env}).stdout)

    def browser(self, folder, env=None, cwd="/"):
        # A browser as Chromium shows itself: working in cwd, only a file it
        # holds open in folder, with a child that holds none; both pids.
        self.made(folder, "profile/log")
        p = self.untagged("/bin/bash", "-c", '/bin/sleep 600 & child=$!; exec 3<"$0"; echo $child; wait',
                          str(folder / "profile/log"), cwd=cwd, env=env)
        return p.pid, int(p.stdout.readline())

    def open_panes(self, *tabs):
        # Herdr's pane list: a pane in each of tabs.
        return json.dumps({"result": {"panes": [
            {"pane_id": f"{t}-p", "tab_id": t, "workspace_id": t.split(":")[0]} for t in tabs]}})

    def closing(self, tab, **env):
        # Herdr lists the worker in tab, and w9:t3 open beside it.
        lists = {"FAKE_PANE_LIST": self.open_panes(tab, "w9:t3"),
                 "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"), ("other", "w9:t3", "w9"))}
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, env={**self.env, **lists, **env})
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.closed_line(r.stdout)

    def all_gone(self, pids, state):
        for pid in pids:
            self.progressing(pid, lambda: not alive(pid), state)

    def all_alive(self, pids, state):
        self.assertEqual([pid for pid in pids if not alive(pid)], [], state)

    def worker_in(self, name="implementer-ann-1"):
        # A worker's new tab, its pane's shell in it, and its scratch folder.
        tab = f"w1:t-{uuid.uuid4()}"
        return tab, self.agent_in(name, tab, "w1")

    def test_close_ends_a_browser_that_overwrote_its_environment_and_its_children(self):
        # spec/domains/herdr-transport.spec.html#acceptance-close-untagged,
        # transport-close-own: only a file it holds open names its agent, and
        # only descent its child's.
        tab, folder = self.worker_in()
        browser = self.browser(folder)
        self.assertEqual(self.closing(tab)["killed"], 3)
        self.all_gone(browser, "the browser survived the close")
        self.assertFalse(folder.exists(), "the browser kept the scratch folder")

    def test_close_ends_a_service_started_with_a_cleared_environment(self):
        # acceptance-close-untagged: its working folder in the scratch folder,
        # removed since or not, or its TMPDIR alone there.
        for shows in ("folder", "removed folder", "TMPDIR"):
            with self.subTest(shows=shows):
                tab, folder = self.worker_in()
                at = folder / "service"
                at.mkdir(exist_ok=True)
                service = (self.untagged("/bin/sleep", "600", env={"TMPDIR": str(at)}) if shows == "TMPDIR"
                           else self.untagged("/bin/sleep", "600", cwd=at))
                if shows == "removed folder":
                    at.rmdir()
                self.closing(tab)
                self.gone(service, "the service survived the close")
                self.assertFalse(folder.exists())

    def test_close_ends_an_untagged_child_of_what_the_close_itself_ends(self):
        # transport-close-own: under a tagged process as the close starts, and
        # under none once Herdr has ended that one.
        tab = f"w1:t-{uuid.uuid4()}"
        shell = subprocess.Popen(["bash", "-c", "env -i sleep 600 & echo $!; wait"], stdout=subprocess.PIPE, text=True,
                                 start_new_session=True, env={**self.env, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w1"})
        self.ends_whole(shell)
        child = int(shell.stdout.readline())
        self.until(lambda: not self.environ(child), "the child's environment never cleared")
        self.closing(tab, FAKE_PANE_PID=str(shell.pid))
        self.all_gone([child], "the untagged child survived the close")

    def test_close_ends_what_names_a_made_up_tab_and_the_browser_beside_it(self):
        # acceptance-close-made-up-tab: a tab Herdr does not list open spares
        # no process, and its TMPDIR keeps no folder from proving another.
        tab, folder = self.worker_in()
        fixture = self.detached(HERDR_TAB_ID="w8:t1", HERDR_WORKSPACE_ID="w8", TMPDIR=str(folder))
        browser = self.browser(folder)
        self.closing(tab)
        self.all_gone([fixture, *browser], "what a made-up tab names, or the browser beside it, survived the close")
        self.assertFalse(folder.exists())

    def test_close_ends_a_child_naming_a_made_up_tab(self):
        # transport-close-own: descent proves it, as it does an untagged one.
        tab = f"w1:t-{uuid.uuid4()}"
        shell = subprocess.Popen(["bash", "-c", "HERDR_TAB_ID=w8:t1 sleep 600 & echo $!; wait"], stdout=subprocess.PIPE,
                                 text=True, start_new_session=True,
                                 env={**self.env, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w1"})
        self.ends_whole(shell)
        child = int(shell.stdout.readline())
        self.until(lambda: b"HERDR_TAB_ID=w8:t1" in self.environ(child), "the child never named the made-up tab")
        self.closing(tab)
        self.all_gone([child], "the child naming a made-up tab survived the close")

    def test_close_spares_what_names_another_tab_when_herdr_does_not_say_which_are_open(self):
        tab, folder = self.worker_in()
        kept = [self.detached(HERDR_TAB_ID="w8:t1", HERDR_WORKSPACE_ID="w8", TMPDIR=str(folder)), *self.browser(folder)]
        self.closing(tab, FAKE_PANE_LIST="{}")
        self.all_alive(kept, "the close ended a process unproven")

    def test_close_and_leftovers_spare_what_a_session_that_does_not_answer_runs(self):
        # transport-close-own: an error, no answer, or one without its panes,
        # from one session while the other answers, or from the session list,
        # never reads as none open; the closed tab's own still end, and what
        # runs under them.
        sessions = json.dumps({"sessions": [*json.loads(self.env["FAKE_SESSION_LIST"])["sessions"],
                                            self.session("second", self.socket())]})
        deaf = {"FAKE_SESSION_LIST": sessions, "FAKE_DEAF": "second"}
        for says in ({**deaf, "FAKE_DEAF_SAYS": '1 {"result":{"panes":[]}}'}, {**deaf, "FAKE_DEAF_SAYS": "0 "},
                     {**deaf, "FAKE_DEAF_SAYS": '0 {"result":{}}'}, {"FAKE_SESSION_LIST": ""}):
            with self.subTest(says=says):
                tab, folder = self.worker_in()
                theirs = self.made(self.folder("other", "second"))
                kept = [self.detached(HERDR_SESSION="second", HERDR_TAB_ID="w1:t5", HERDR_WORKSPACE_ID="w1",
                                      TMPDIR=str(theirs)), *self.browser(folder, cwd=theirs)]
                shell = subprocess.Popen(["bash", "-c", "env -i sleep 600 & echo $!; wait"], stdout=subprocess.PIPE,
                                         text=True, start_new_session=True,
                                         env={**self.env, "HERDR_TAB_ID": tab, "HERDR_WORKSPACE_ID": "w1"})
                self.ends_whole(shell)
                child = int(shell.stdout.readline())
                self.until(lambda: not self.environ(child), "the child's environment never cleared")
                self.assertEqual(self.leftovers(FAKE_PANE_LIST=self.open_panes(tab), **says).returncode, 69)
                self.closing(tab, **says)
                self.all_gone([shell.pid, child], "the closed tab's own process survived")
                self.all_alive(kept, "ended what a session that did not answer runs")

    def test_close_and_leftovers_keep_an_open_agents_browser_holding_a_closed_ones_file(self):
        # acceptance-close-shared-file: its working folder or TMPDIR in its own
        # agent's scratch folder, that agent known by Herdr's list alone.
        for mode in ("close", "leftovers"):
            for shows in ("folder", "TMPDIR"):
                with self.subTest(mode=mode, shows=shows):
                    theirs = self.made(self.folder("other"))
                    tab, folder = self.worker_in() if mode == "close" else (None, self.folder("closed"))
                    mine = self.browser(folder)
                    kept = self.browser(folder, **({"cwd": theirs} if shows == "folder" else {"env": {"TMPDIR": str(theirs)}}))
                    if mode == "close":
                        self.closing(tab)
                    else:
                        r = self.leftovers(FAKE_PANE_LIST=self.open_panes("w9:t3"),
                                           FAKE_AGENT_LIST=self.listing(("other", "w9:t3", "w9")))
                        self.assertEqual((r.returncode, r.stderr), (0, ""))
                    self.all_gone(mine, "the closed agent's browser survived")
                    self.all_alive(kept, "ended the open agent's browser")

    def test_close_ends_its_own_process_working_in_an_open_agents_folder(self):
        # transport-close-own: its tag proves it, whatever else it shows.
        tab = f"w1:t-{uuid.uuid4()}"
        mine = self.tagged(tab, "w1", cwd=self.made(self.folder("other")))
        self.closing(tab)
        self.gone(mine)

    def test_close_keeps_what_an_agent_in_a_pane_herdr_moved_runs(self):
        # transport-close-own: its shell still names the tab it left, which
        # Herdr lists no more; it reads a file of the closed worker's.
        tab, folder = self.worker_in()
        self.made(folder, "log")
        moved = subprocess.Popen(["bash", "-c", 'sleep 600 <"$0" & echo $!; wait', str(folder / "log")],
                                 stdout=subprocess.PIPE, text=True, start_new_session=True,
                                 env={**self.env, "HERDR_TAB_ID": "w9:t8", "HERDR_WORKSPACE_ID": "w9"})
        self.ends_whole(moved)
        reader = int(moved.stdout.readline())
        self.closing(tab)
        self.all_alive([moved.pid, reader], "the close ended what an agent in a moved pane runs")

    def environ(self, pid):
        return Path(f"/proc/{pid}/environ").read_bytes()

    def test_close_keeps_another_agents_browser_and_a_box_service(self):
        # acceptance-close-untagged-others: the other agent's browser runs
        # under it with a file of the closed one's scratch folder open; the
        # service manager's service works there.
        tab, folder = self.worker_in()
        mine = self.browser(folder)
        self.made(folder, "log")
        other = subprocess.Popen(
            ["bash", "-c", 'env -i bash -c \'exec 3<"$0"; echo $$; exec sleep 600\' "$0" & wait', str(folder / "log")],
            stdout=subprocess.PIPE, text=True, start_new_session=True,
            env={**self.env, "HERDR_TAB_ID": "w9:t3", "HERDR_WORKSPACE_ID": "w9"})
        self.ends_whole(other)
        theirs = int(other.stdout.readline())
        service = self.untagged("/bin/sleep", "600", cwd=folder)
        self.cgroups({service.pid: "/system.slice/web.service"})
        self.closing(tab)
        self.all_gone(mine, "the closed agent's browser survived")
        self.all_alive([other.pid, theirs, service.pid], "the close ended what another agent or the box runs")
        self.assertTrue(folder.exists(), "the close removed the folder the box's service works in")

    def test_close_keeps_a_browser_in_a_folder_another_tabs_agent_shares(self):
        # transport-close-own: an agent spawned again under the same name has
        # the same scratch folder, which then proves nothing.
        tab, folder = self.worker_in()
        again = self.tagged("w9:t3", "w9", TMPDIR=str(folder))
        browser = self.browser(folder)
        self.closing(tab)
        self.all_alive([again.pid, *browser], "the close ended the browser of the agent spawned again")

    def test_close_keeps_a_persons_login_session_unless_herdr_runs_in_it(self):
        # acceptance-close-login: a shell opened over SSH in the worker's
        # scratch folder, and what it runs there; where Herdr itself was
        # started in a login session, that one exempts nothing.
        login = "/user.slice/user-1000.slice/session-7.scope"
        for herdr_in, kept in (("/system.slice/herdr.service", True), (login, False)):
            with self.subTest(herdr_in=herdr_in):
                tab, folder = self.worker_in()
                shell = self.untagged("/bin/bash", "-c", "/bin/sleep 600 & echo $!; wait", cwd=folder)
                pids = [shell.pid, int(shell.stdout.readline())]
                self.cgroups({**dict.fromkeys(pids, login), os.getpid(): herdr_in})
                self.closing(tab)
                if kept:
                    self.all_alive(pids, "the close ended a person's login session")
                else:
                    self.all_gone(pids, "a process of the agent survived in Herdr's login session")

    def test_close_never_ends_its_caller(self):
        # transport-close-own: a caller that names no tab, working in the
        # scratch folder it closes.
        tab, folder = self.worker_in()
        r = subprocess.run(["bash", "-c", '"$0" "$1" >/dev/null; echo "close $?"', str(CLOSE), tab], cwd=folder,
                           capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (0, "close 0\n"), r.stderr)

    def leftovers(self, **env):
        return subprocess.run([str(CLOSE), "--leftovers"], capture_output=True, text=True, env={**self.env, **env})

    def test_leftovers_ends_what_closed_agents_left_and_names_each(self):
        # acceptance-close-leftovers, transport-close-leftovers: the parked
        # agent is of another session, in a pane started by hand, whose shell
        # names no scratch folder, so only its parked line does. A pane Herdr
        # moved has another tab id than its shell's environment names.
        sessions = [*json.loads(self.env["FAKE_SESSION_LIST"])["sessions"], self.session("second", self.socket())]
        panes = json.dumps({"result": {"panes": [{"pane_id": f"w1:p{n}", "tab_id": f"w1:t{n}"} for n in (1, 2, 3)]}})
        agents = json.dumps({"result": {"agents": [{"name": "listed", "pane_id": "w1:p3", "tab_id": "w1:t3"}]}})
        log = Path(self.env["XDG_STATE_HOME"]) / "octo-lite/sessions/second/lanes/ann45.handoffs.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text('{"at":"2026-12-20T00:00:00Z","kind":"parked","pane":"w1:p2","session":"s"}\n'
                       '{"at":"2026-12-20T00:00:00Z","kind":"parked","pane":"w1:p9","name":"closed","session":"s"}\n')
        running, moved = (self.tagged(tab, "w1", TMPDIR=str(self.made(self.folder(name))))
                          for tab, name in (("w1:t1", "running"), ("w1:t8", "moved")))
        kept = [running.pid, moved.pid, *self.browser(self.folder("moved")), *self.browser(self.folder("running")), *self.browser(self.folder("ann45", "second")),
                *self.browser(self.folder("listed"))]
        folder = self.folder("closed", "second")
        browser = self.browser(folder)
        detached = self.detached(HERDR_TAB_ID="w1:t9", HERDR_WORKSPACE_ID="w1", TMPDIR=str(folder))
        r = self.leftovers(FAKE_SESSION_LIST=json.dumps({"sessions": sessions}), FAKE_PANE_LIST=panes,
                           FAKE_AGENT_LIST=agents)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.all_gone([*browser, detached], "a closed agent's process survived")
        self.all_alive(kept, "ended a process of an agent an open pane holds")
        self.assertEqual(sorted(line.split(" ", 2)[:2] for line in r.stdout.splitlines()),
                         sorted([str(pid), str(folder)] for pid in (*browser, detached)))
        self.assertIn(f"{detached} {folder} sleep 600\n", r.stdout)
        self.assertEqual(self.tree(folder)["profile/log"], "made", "the command removed a file")
        self.assertNotIn("close", self.log.read_text())

    def test_leftovers_ends_nothing_when_herdr_does_not_say_which_panes_are_open(self):
        # transport-close-leftovers: no session, no pane, or no server known.
        browser = self.browser(self.folder("closed"))
        gone = {"sessions": [{"name": "second", "running": True, "socket_path": "/none"}]}
        panes = json.dumps({"result": {"panes": []}})
        for env in ({"FAKE_SESSION_LIST": ""}, {}, {"FAKE_SESSION_LIST": json.dumps(gone), "FAKE_PANE_LIST": panes}):
            r = self.leftovers(**env)
            self.assertEqual((r.returncode, r.stdout), (69, ""))
            self.assertRegex(r.stderr, r"\Aherdr-close: [^\n]*nothing ended[^\n]*\n\Z")
        self.all_alive(browser, "ended a process unproven")

    def stale(self, *paths):
        # Each of paths, and everything under it, last changed 3 days ago.
        then = time.time() - 3 * 86400
        for path in paths:
            for p in (path, *path.rglob("*")):
                os.utime(p, (then, then), follow_symlinks=False)

    def aged_out(self, *aged):
        # Once every age-out a close or park of this test's Herdr session
        # started apart has ended, and before that has removed each of aged:
        # one that execs, its environment empty meanwhile, may not be seen.
        self.until(lambda: not any(path.exists() for path in aged), "the age-out left what it ages out")
        mine = f"HERDR_SESSION={self.env['HERDR_SESSION']}"
        self.until(lambda: not {*progress.tagged("HERDR_CLOSE_AGEING=1")} & {*progress.tagged(mine)},
                   "the age-out never ended")

    def close_worker(self, *aged, **env):
        # The owner closes a consumed worker, which made temporary files; its
        # age-out removes each of aged.
        tab = f"w1:t-{uuid.uuid4()}"
        worker = self.agent_in("implementer-ann-1", tab, "w1")
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, env={
            **self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1")), **env})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.closed_line(r.stdout)
        self.aged_out(*aged)
        self.assertFalse(worker.exists())

    def test_a_close_ages_out_its_callers_own_scratch(self):
        # acceptance-disk-scratch-age, scratch-age: the owner's own scratch
        # folder, its TMPDIR, sheds each folder or file at its top in which
        # nothing changed for 2 days; a folder written in today stays whole,
        # though it and its other files are 3 days old. The age-out runs
        # apart, and the close prints only its line.
        owner = self.made(self.folder("ann45"), "old/frames/1.png", "old.log", "today/old.log", "today/deep/new.log")
        self.stale(owner / "old", owner / "old.log", owner / "today")
        (owner / "today/deep/new.log").write_text("today")
        self.close_worker(owner / "old", owner / "old.log", TMPDIR=str(owner))
        self.assertEqual(self.tree(owner), {"today": None, "today/deep": None, "today/deep/new.log": "today",
                                            "today/old.log": "made"})

    def test_the_age_out_keeps_a_folder_a_live_process_works_in(self):
        # acceptance-disk-scratch-age-in-use, scratch-age: a server the owner
        # started has a folder under one at its scratch's top as its working
        # folder, a suite has another for TMPDIR, each unchanged for 3 days.
        owner = self.made(self.folder("ann45"), "site/public/index.html", "tmp.run/x", "old/run.log")
        self.stale(owner / "site", owner / "tmp.run", owner / "old")
        server, port = self.serving(owner / "site/public")
        suite = subprocess.Popen(["sleep", "600"], start_new_session=True,
                                 env={**self.env, "TMPDIR": str(owner / "tmp.run")})
        self.addCleanup(lambda: (suite.kill(), suite.wait()))
        self.close_worker(owner / "old", TMPDIR=str(owner))
        self.assertEqual(self.tree(owner), {"site": None, "site/public": None, "site/public/index.html": "made",
                                            "tmp.run": None, "tmp.run/x": "made"})
        self.assertEqual(self.answer(server, port, "index.html"), "made")
        self.assertIsNone(suite.poll())

    def test_a_close_from_no_scratch_folder_ages_nothing_out(self):
        # scratch-age, scratch-old: a caller whose TMPDIR is no scratch
        # folder, as the box's own or an agent's from before the update, has
        # nothing aged out.
        box = self.made(Path(self.tmp.name) / "box-tmp", "old/run.log")
        self.stale(box / "old")
        self.close_worker(TMPDIR=str(box))
        self.assertEqual(self.tree(box), {"old": None, "old/run.log": "made"})

    def test_a_park_ages_out_its_callers_own_scratch_and_keeps_the_parked_agents(self):
        # acceptance-disk-scratch-age-operator, scratch-age,
        # acceptance-disk-own-only-rule: the fleet operator parks a lane owner
        # idle at a human gate; the parked owner's scratch, as stale, is not
        # the caller's.
        ops = self.made(self.folder("ops"), "old/run.log")
        owner = self.made(self.folder("ann45"), "old/run.log")
        self.stale(ops / "old", owner / "old")
        p, r, *_ = self.park(name="ann45", agent="orchestrator", TMPDIR=str(ops))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.aged_out(ops / "old")
        self.assertEqual(self.tree(ops), {})
        self.assertEqual(self.tree(owner), {"old": None, "old/run.log": "made"})

    def test_closing_an_agent_started_before_the_update_removes_no_file(self):
        # acceptance-disk-scratch-old, scratch-old: it has no scratch folder,
        # in the home or the cache folder, and the close ends it and its
        # processes as before. Its TMPDIR, the box's own, is named as a
        # scratch folder is, but in neither; the test's stands in for it.
        tab = f"w1:t-{uuid.uuid4()}"
        box = self.made(self.folder("implementer-ann-1", root=Path(self.tmp.name) / "box-tmp"))
        old = self.tagged(tab, TMPDIR=str(box))
        for root in (self.scratch, self.cached):
            self.made(self.folder("ann45", root=root))
        before = self.tree(self.scratch), self.tree(self.cached), self.tree(box)
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(old)
        self.assertEqual(self.closed_line(r.stdout),
                         {"kind": "closed", "tab": tab, "close_rc": 0, "killed": 1, "removed": [], "kept": []})
        self.assertEqual((self.tree(self.scratch), self.tree(self.cached), self.tree(box)), before)

    def test_close_removes_the_scratch_folder_an_earlier_octo_lite_put_in_the_cache_folder(self):
        # acceptance-disk-scratch-cache, scratch-old: where the user's cache
        # folder was when that octo-lite gave it, as XDG_CACHE_HOME moved it;
        # the owner's own stays.
        for cache in (None, Path(self.tmp.name) / "xdg-cache"):
            env = {"XDG_CACHE_HOME": str(cache)} if cache else {}
            root = cache / "octo-lite/scratch" if cache else self.cached
            tab = f"w1:t-{uuid.uuid4()}"
            mine, owner = (self.made(self.folder(n, root=root)) for n in ("implementer-ann-1", "ann45"))
            self.tagged(tab, TMPDIR=str(mine))
            r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, env={
                **self.env, **env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, "w1"))})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(mine.exists(), "the closed worker's cache scratch folder is left")
            self.assertEqual(self.tree(owner), {"tmp.x1": None, "tmp.x1/run.log": "made"})

    def test_park_keeps_the_scratch_folder_its_resume_in_the_pane_finds(self):
        # acceptance-disk-scratch-park, acceptance-disk-scratch-resume,
        # scratch-end: the pane keeps the TMPDIR its tab was given, and the
        # resume in it gives no other.
        folder = self.made(self.folder("implementer-ann-1"))
        p, r, pane, *_ = self.park()
        self.assertEqual(r.returncode, 0, r.stderr)
        made = {"tmp.x1": None, "tmp.x1/run.log": "made"}
        self.assertEqual(self.tree(folder), made, "the park removed the agent's scratch")
        self.dialog.write_text("none\n")
        r = subprocess.run([str(SPAWN), "--pane", pane, "--name", "implementer-ann-1", "--role", "implementer",
                            "--resume", "s-1", "--", "claude"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("tab create", self.calls())
        self.assertEqual(self.tree(folder), made)

    def test_a_resume_hands_the_worker_the_scratch_folder_it_had_before_its_park(self):
        # acceptance-disk-scratch-file-tool-resume, scratch-folder: the resume
        # in its pane hands the worker the literal path of the folder it had,
        # and exports it into the pane's shell, so a file its file tool writes
        # there before it runs any command lands beside what it made before.
        folder = self.made(self.folder("implementer-ann-1"))
        p, r, pane, *_ = self.park()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.dialog.write_text("none\n")
        r = subprocess.run([str(SPAWN), "--pane", pane, "--name", "implementer-ann-1", "--role", "implementer",
                            "--resume", "s-1", "--", "claude"], capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.claude_prompt(), self.part("implementer-ann-1"))
        self.assertEqual(self.exported_in(pane, "TMPDIR"), str(folder))
        self.assertEqual(self.tree(folder), {"tmp.x1": None, "tmp.x1/run.log": "made"})

    def test_a_reload_in_a_pane_holding_no_scratch_folder_gives_the_agent_its_own(self):
        # acceptance-disk-scratch-file-tool-pane, scratch-folder: the fleet
        # operator runs in a pane a person started by hand, its TMPDIR no
        # scratch folder; its reload makes it one of its own, the user's
        # alone, exports it into the pane's shell, and hands its literal path,
        # so a file the fresh agent's file tool writes before it runs any
        # command lands there.
        _, pane, _, _ = self.reloaded({}, TMPDIR=self.tmp.name)
        folder = self.folder("ops-10")
        self.assertEqual(self.claude_prompt(), self.part("ops-10"))
        self.assertEqual(self.exported_in(pane, "TMPDIR"), str(folder))
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(self.tree(folder), {})

    def test_park_returns_once_herdr_lists_no_agent_in_the_pane_so_a_resume_there_starts(self):
        # transport-park, transport-resume: Herdr then lists no agent in the
        # pane. Herdr holds the ended agent a read more, refusing its name to
        # a start, so a resume right after the park would fail.
        p, r, pane, *_ = self.park(hold=1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.dialog.write_text("none\n")
        r = subprocess.run([str(SPAWN), "--pane", pane, "--name", "implementer-ann-1", "--role", "implementer",
                            "--resume", "s-1", "--", "claude"], capture_output=True, text=True,
                           env={**self.env, **self.herdr_of(p.claude, hold=1)})
        self.assertEqual(r.returncode, 0, r.stderr)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True, env=self.env).stdout

    def install(self, tree):
        # Installed packages, at the top and in a package, beside a build's
        # output Git ignores too, and work of the lane's, tracked or not.
        for path in ("node_modules/a/index.js", "web/node_modules/b/index.js", "build/out.js", "notes.txt"):
            (tree / path).parent.mkdir(parents=True, exist_ok=True)
            (tree / path).write_text(path)
        return tree

    def checkout(self, main="main"):
        # A repository's checkout on its main branch, packages ignored.
        repo = Path(self.tmp.name) / f"repo-{uuid.uuid4().hex[:6]}"
        self.git(self.tmp.name, "init", "-q", "-b", main, str(repo))
        (repo / ".gitignore").write_text("node_modules/\nbuild/\n")
        (repo / "web").mkdir()
        (repo / "web/app.js").write_text("app")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "seed")
        return repo

    def lane(self, repo, branch="ann1"):
        tree = Path(self.tmp.name) / f"lane-{uuid.uuid4().hex[:6]}"
        self.git(repo, "worktree", "add", "-q", "-b", branch, str(tree))
        return self.install(tree)

    def parked_in(self, tree):
        # The idle worker working in tree is parked; its packages' fate.
        self.cwd = tree
        before = self.tree(tree)
        p, r, *_ = self.park()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["kind"], "parked")
        self.ended(p.claude)
        return before, self.tree(tree)

    def test_park_removes_only_the_ignored_node_modules_of_its_own_lane_worktree(self):
        # acceptance-disk-park-modules, park-modules: every other file, tracked
        # or not, ignored or not, stays.
        before, after = self.parked_in(self.lane(self.checkout()))
        gone = {path for path in before if path.split("/")[0] == "node_modules" or "web/node_modules" in path}
        self.assertTrue(gone)
        self.assertEqual(after, {k: v for k, v in before.items() if k not in gone})

    def test_park_keeps_the_packages_of_a_main_checkout(self):
        # acceptance-disk-park-main, park-own.
        before, after = self.parked_in(self.install(self.checkout()))
        self.assertEqual(after, before)

    def test_park_keeps_the_packages_of_a_worktree_on_the_branch_origin_head_names(self):
        # park-own: a linked worktree on its repository's main branch, the one
        # origin/HEAD names, keeps them; one on a branch only called main does not.
        origin = self.checkout(main="trunk")
        clone = Path(self.tmp.name) / "clone"
        self.git(self.tmp.name, "clone", "-q", str(origin), str(clone))
        self.git(clone, "checkout", "-q", "-b", "side")
        on_trunk = Path(self.tmp.name) / "on-trunk"
        self.git(clone, "worktree", "add", "-q", str(on_trunk), "trunk")
        before, after = self.parked_in(self.install(on_trunk))
        self.assertEqual(after, before)
        before, after = self.parked_in(self.lane(clone, branch="main"))
        self.assertNotIn("node_modules", after)

    def test_park_keeps_the_packages_of_a_live_install_clone(self):
        # acceptance-disk-park-clone: a clone is no linked worktree, whatever
        # branch it is on.
        clone = Path(self.tmp.name) / "octo-lite"
        self.git(self.tmp.name, "clone", "-q", str(self.checkout()), str(clone))
        self.git(clone, "checkout", "-q", "-b", "ann7")
        before, after = self.parked_in(self.install(clone))
        self.assertEqual(after, before)

    def test_park_keeps_the_packages_of_a_worktree_another_live_agent_works_in(self):
        # acceptance-disk-park-in-use, park-own: a live process other than the
        # pane's shell works in it; the parked agent's own processes there,
        # ended, do not count.
        tree = self.lane(self.checkout())
        other = subprocess.Popen(["sleep", "600"], cwd=tree / "web", start_new_session=True,
                                 env={**self.env, "HERDR_TAB_ID": "w-other:t1", "HERDR_WORKSPACE_ID": "w-other"})
        self.addCleanup(lambda: (other.kill(), other.wait()))
        before, after = self.parked_in(tree)
        self.assertEqual(after, before)
        self.assertIsNone(other.poll())

    def owner_parked(self, *lockfiles):
        # The idle lane owner ann45 parked in its lane worktree, whose Git
        # tracks lockfiles, its parked line in its lane's log.
        tree = self.cwd = self.lane(self.checkout())
        self.made(tree, *lockfiles)
        self.git(tree, "add", "-A")
        self.git(tree, "commit", "-qm", "locks")
        _, r, pane, *_ = self.park(name="ann45", agent="orchestrator")
        k = types.SimpleNamespace(r=r, pane=pane, tree=tree)
        self.parked_owner(k)
        return k

    def test_a_resumed_owner_is_told_each_folder_its_packages_are_not_installed_in(self):
        # acceptance-disk-park-told, transport-wake-parked: the worktree's top
        # and a nested package lost theirs to the park; a folder whose
        # packages are there, and one whose lockfile Git does not track, are
        # not named, nor is one with two lockfiles named twice.
        k = self.owner_parked("package-lock.json", "yarn.lock", "web/pnpm-lock.yaml", "tools/bun.lock")
        self.made(k.tree, "tools/node_modules/c/index.js", "tmp/package-lock.json")
        r = self.say("ann45", "go on")
        self.assertEqual((r.returncode, r.stdout), (0, f"pane={k.pane} model=default\n"), r.stderr)
        [message] = self.told(k)
        self.assertRegex(message, rf"^go on \[.* not installed in {k.tree}, {k.tree}/web: ")
        self.assertNotIn(str(self.scratch), message)

    def test_a_resumed_owner_is_told_what_of_its_scratch_its_next_close_removes(self):
        # acceptance-disk-scratch-age-told, scratch-age: an entry unchanged
        # since before its park 3 days ago, never one changed since, or one a
        # live process works in; its next close then removes what it was told.
        owner = self.made(self.folder("ann45"), "plan.md", "frames/1.png", "fresh.log", "site/index.html")
        self.stale(owner / "plan.md", owner / "frames", owner / "site")
        self.serving(owner / "site")
        k = self.owner_parked()
        self.assertEqual(self.say("ann45", "go on").returncode, 0)
        [message] = self.told(k)
        self.assertRegex(message, rf"^go on \[.*{owner}.*: frames, plan\.md\b")
        for kept in ("fresh.log", "site", "not installed"):
            self.assertNotIn(kept, message)
        self.close_worker(owner / "plan.md", owner / "frames", TMPDIR=str(owner))
        self.assertEqual(sorted(p.name for p in owner.iterdir()), ["fresh.log", "site"])

    def test_a_resumed_owner_with_much_stale_scratch_gets_its_count_and_a_file_listing_it(self):
        # acceptance-disk-scratch-age-told, transport-wake-parked: names past
        # 128 KB in all, more than one argument holds, still reach the owner;
        # the list of its last resume is written over and never lists itself.
        owner = self.made(self.folder("ann45"), "fresh.log")
        names = [f"{n:04}-{'x' * 240}" for n in range(600)]
        self.assertGreater(len("".join(names)), 128 * 1024)
        self.made(owner, *names)
        listed = self.made(owner, "next-close-removes.txt") / "next-close-removes.txt"
        self.stale(listed, *(owner / name for name in names))
        k = self.owner_parked()
        r = self.say("ann45", "go on")
        self.assertEqual(r.returncode, 0, r.stderr)
        [message] = self.told(k)
        self.assertRegex(message, rf"^go on \[.*{owner}.*: 600 entries, listed in {listed};")
        self.assertNotIn(names[0], message)
        self.assertEqual(listed.read_text().splitlines(), names)

    def test_a_resumed_owner_whose_scratch_list_cannot_be_written_still_gets_its_count(self):
        # transport-wake-parked: a folder holds the list's place.
        owner = self.made(self.folder("ann45"), "next-close-removes.txt/kept")
        names = [f"{n:02}.log" for n in range(11)]
        self.made(owner, *names)
        self.stale(*(owner / name for name in names))
        k = self.owner_parked()
        r = self.say("ann45", "go on")
        self.assertEqual(r.returncode, 0, r.stderr)
        [message] = self.told(k)
        self.assertRegex(message, rf"^go on \[.*{owner}, .*: 11 entries;")

    def test_a_resumed_owner_missing_nothing_gets_its_message_as_given(self):
        # transport-wake-parked
        self.made(self.folder("ann45"), "fresh.log")
        k = self.owner_parked()
        self.assertEqual(self.say("ann45", "go on").returncode, 0)
        self.assertEqual(self.told(k), ["go on"])

    def test_a_slash_command_to_a_parked_owner_stays_exact_what_it_lost_a_message_of_its_own(self):
        # transport-wake-parked: never part of the goal.
        k = self.owner_parked("package-lock.json")
        r = self.say("ann45", "/goal ship ANN-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        command, note = self.told(k)
        self.assertEqual(command, "/goal ship ANN-1")
        self.assertRegex(note, rf"^\[.* not installed in {k.tree}: ")

    def test_a_message_telling_what_was_lost_is_sent_again_whole_on_a_rate_limit(self):
        # transport-wake-parked, transport-say: its reply is found by the
        # message as sent, and the re-send, the owner live by then, carries it.
        k = self.owner_parked("package-lock.json")
        r = self.say_to_claude("rate_limit", "ok", target="ann45", pane=k.pane, message="go on", parked=True)
        self.assertEqual((r.returncode, r.stdout), (0, f"pane={k.pane} model=default\n"), r.stderr)
        first, again = self.told(k)
        self.assertIn(f"not installed in {k.tree}: ", first)
        self.assertEqual(again, first)

    def close_in(self, tree, caller=None, listed=True, space=None):
        # The owner, working in folder caller, closes the worker of tab t2 of
        # space, else of a new one, whose pane works in folder tree, as Herdr
        # gives it, beside the owner's own pane; Herdr lists no agent in it once
        # parked, unlisted. The closed line, with the worker's process, which
        # works in tree.
        space = space or f"w-{uuid.uuid4()}"
        tab = f"{space}:t2"
        worker = self.tagged(tab, space, cwd=tree)
        panes = [(f"{space}:t1", caller or self.tmp.name), (tab, tree)]
        r = subprocess.run([str(CLOSE), tab], capture_output=True, text=True, cwd=caller or self.tmp.name, env={
            **self.env, "FAKE_AGENT_LIST": self.listing(("implementer-ann-1", tab, space)) if listed else "{}",
            "FAKE_PANE_LIST": json.dumps({"result": {"panes": [
                {"pane_id": f"{t}-p", "tab_id": t, "workspace_id": space, "cwd": str(cwd)} for t, cwd in panes]}})})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gone(worker)
        return self.closed_line(r.stdout)

    def committed(self, tree):
        # tree with its ticket's work committed: no uncommitted work, only
        # packages and build output Git ignores.
        self.git(tree, "add", "notes.txt")
        self.git(tree, "commit", "-qm", "ticket")
        return tree

    def test_close_removes_its_agents_own_lane_worktree_and_keeps_its_branch(self):
        # acceptance-disk-close-worktree, close-worktree, close-worktree-line,
        # park-close: the worker works in a folder of its own worktree, live
        # or parked; the lane's worktree, where the owner works, is unchanged.
        repo = self.checkout()
        lane = self.committed(self.lane(repo))
        before = self.tree(lane)
        for listed in (True, False):
            mine = self.committed(self.lane(repo, branch=f"ann1-{listed}")).resolve()
            head = self.git(mine, "rev-parse", "HEAD")
            line = self.close_in(mine / "web", caller=lane, listed=listed)
            self.assertFalse(mine.exists(), "the closed worker's worktree is left")
            self.assertEqual((line["removed"], line["kept"]), ([str(mine)], []))
            self.assertEqual(self.git(repo, "rev-parse", f"ann1-{listed}"), head)
            self.assertEqual(self.tree(lane), before)

    def test_close_keeps_a_worktree_holding_uncommitted_work_and_names_it_kept(self):
        # acceptance-disk-close-worktree-dirty, close-worktree-line,
        # user-story-disk-worktree-close: a tracked file changed, a file Git
        # neither tracks nor ignores, or a commit on a detached HEAD, on no
        # branch.
        repo = self.checkout()
        for work in ("changed", "untracked", "detached"):
            tree = self.lane(repo, branch=f"ann1-{work}").resolve()
            if work == "changed":
                self.committed(tree)
                (tree / "web/app.js").write_text("uncommitted")
            if work == "detached":
                self.git(tree, "checkout", "-q", "--detach")
                self.committed(tree)
            before = self.tree(tree)
            line = self.close_in(tree)
            self.assertEqual((line["removed"], line["kept"]), ([], [str(tree)]), work)
            self.assertEqual(self.tree(tree), before, work)

    def test_close_keeps_the_lane_worktree_its_owner_works_in(self):
        # acceptance-disk-close-worktree-shared, close-worktree,
        # acceptance-disk-own-only-rule: the integrator works in the lane's
        # worktree, as the owner does, closing it from there, or from
        # elsewhere while its Claude, or a server another agent started,
        # works in a folder in it.
        tree = self.committed(self.lane(self.checkout())).resolve()
        before = self.tree(tree)
        line = self.close_in(tree, caller=tree)
        self.assertEqual((line["removed"], line["kept"]), ([], [str(tree)]))
        live = subprocess.Popen(["sleep", "600"], cwd=tree / "web", start_new_session=True,
                                env={**self.env, "HERDR_TAB_ID": "w-other:t1", "HERDR_WORKSPACE_ID": "w-other"})
        self.addCleanup(lambda: (live.kill(), live.wait()))
        line = self.close_in(tree)
        self.assertEqual((line["removed"], line["kept"]), ([], [str(tree)]))
        self.assertEqual(self.tree(tree), before)
        self.assertIsNone(live.poll())

    def test_close_keeps_a_main_checkout_and_an_install_clone(self):
        # acceptance-disk-close-worktree-main, acceptance-disk-main-rule,
        # close-worktree: the agent works in the box's main checkout on its
        # main branch, in a linked worktree on it, or in a live install clone
        # on a branch of its own; each stays, every file unchanged, and the
        # line names none.
        main = self.install(self.checkout())
        repo = self.checkout()
        self.git(repo, "checkout", "-q", "-b", "side")
        linked = Path(self.tmp.name) / "_main"
        self.git(repo, "worktree", "add", "-q", str(linked), "main")
        clone = Path(self.tmp.name) / "octo-lite"
        self.git(self.tmp.name, "clone", "-q", str(self.checkout()), str(clone))
        self.git(clone, "checkout", "-q", "-b", "ann7")
        for tree in (main, self.install(linked), self.install(clone)):
            before = self.tree(tree)
            line = self.close_in(tree)
            self.assertEqual((line["removed"], line["kept"]), ([], []), tree)
            self.assertEqual(self.tree(tree), before, tree)

    def test_a_cleanup_removes_only_what_its_own_lane_or_agent_made(self):
        # Project rule acceptance-disk-own-only-rule: another lane's agent has
        # its scratch files and its worktree's packages in use; parking and
        # closing this lane's agents keeps all of it.
        theirs = self.lane(self.checkout())
        scratch = self.made(self.folder("implementer-ann-9"))
        busy = subprocess.Popen(["sleep", "600"], cwd=theirs, start_new_session=True,
                                env={**self.env, "HERDR_TAB_ID": "w-other:t2", "HERDR_WORKSPACE_ID": "w-other",
                                     "TMPDIR": str(scratch)})
        self.addCleanup(lambda: (busy.kill(), busy.wait()))
        cached = self.made(self.folder("implementer-ann-9", root=self.cached))
        others = self.tree(theirs), self.tree(scratch), self.tree(cached)
        self.parked_in(self.lane(self.checkout()))
        r = subprocess.run([str(CLOSE), "w1"], capture_output=True, text=True,
                           env={**self.env, "FAKE_AGENT_LIST": self.listing(("ann45", "w1:t1", "w1"))})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.tree(theirs), self.tree(scratch), self.tree(cached)), others)
        self.assertIsNone(busy.poll())

    # --- contracts: disk ---------------------------------------------------

    def contract(self, role):
        return (ROOT / f"agents/{role}.md").read_text(encoding="utf-8")

    def test_writers_keep_temporary_files_and_media_in_their_scratch_never_notes(self):
        # acceptance-disk-notes-media, scratch-write: every role that writes is
        # told so where it writes; none removes a /tmp scratch by hand. Every
        # contract but the fleet operator's, derived so a new role cannot slip.
        for role in sorted({p.stem for p in ROOT.glob("agents/*.md")} - {"meta-operator"}):
            self.assertRegex(
                self.contract(role),
                r"Write temporary files under `\$TMPDIR`, never at a `/tmp` path of your own, and keep there what "
                r"you can make again, such as frames, covers, or recordings made only to read them, never in lane "
                r"notes \(disk spec `#scratch-write`\)\.", role)
        for path in [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/*/SKILL.md")]:
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"/tmp. scratch", path)

    def test_no_role_or_skill_names_the_scratch_folders_path(self):
        # boundary-disk-agent: agents know their scratch only as TMPDIR; its
        # path and the command that derives it stay inside the wrappers.
        for path in [*ROOT.glob("agents/*.md"), *ROOT.glob("skills/**/*.md")]:
            self.assertNotRegex(path.read_text(encoding="utf-8"),
                                r"/tmp/octo-lite|octo-lite/scratch|\.cache/octo-lite|/\.ol\b|--scratch", path)


if __name__ == "__main__":
    unittest.main()
