# Troubleshooting

Start with `ccs verify` (every agent) or `ccs verify <key>`: each row is a PASS or a FAIL with the fix. Then:

- `ccs status`: keeper armed, PAUSE, usage, timers.
- `~/agent-teams/state/log/ccs.log`: every keeper action, with the reason.
- `journalctl --user -u ccs-usage -u ccs-watchdog -u ccs-boot --since today`: crashes of the ticks themselves.
- `ccs peek <key>`: what the agent's terminal shows.

## Install

**`ccs: command not found`.** `~/.local/bin` is not on your `PATH`. Add `export PATH="$HOME/.local/bin:$PATH"` to
`~/.profile` and log in again.

**"no systemd user session here".** You are in a container, on WSL without systemd, or logged in through `su`/`sudo`
(they don't start a user session). Log in directly over SSH as the agents' user, or `sudo machinectl shell
agents@`, then re-run `install.sh`. Without systemd, schedule the ticks yourself:

```cron
*/2 * * * * $HOME/.local/bin/ccs tick usage    >/dev/null 2>&1
*/3 * * * * $HOME/.local/bin/ccs tick watchdog >/dev/null 2>&1
@reboot     $HOME/.local/bin/ccs boot          >/dev/null 2>&1
```

**Timers stop when I log out; nothing comes back after a reboot.** Linger is off:
`sudo loginctl enable-linger $USER`. Check with `loginctl show-user $USER -p Linger`.

## Starting agents

**`ccs new` waits for a long time.** The start gate is holding it: free memory under `start_min_mem_mb`, load above
`start_max_load`, or less than `start_gap_s` since the last start. The log says which. Lower the values in
`ccs.conf` if your machine can take it.

**`ccs ls` says `term-only`.** The terminal is up but Claude Code isn't at its prompt. `ccs peek <key>` shows why;
common causes:

- a login screen: Claude Code isn't logged in as this user. Run `claude` once by hand and log in.
- the folder-trust prompt: the watchdog accepts it within 3 minutes, or `ccs attach` and answer.
- an error and exit: e.g. `No conversation found with session ID`; see below.

**`ccs ls` says `DOWN`.** The agent is open in the list but not running (it crashed or was killed). `ccs start <key>`.

**`No conversation found with session ID`.** The transcript is missing, usually because the agent was started from
inside another Claude session with an older tool that kept `CLAUDE_CODE_CHILD_SESSION` set (transcripts aren't saved
then), or because `~/.claude/projects` was cleaned. `ccs` removes those variables itself. To start fresh under the
same key: edit the session id in `sessions` to a new UUID (`python3 -c 'import uuid; print(uuid.uuid4())'`) and
`ccs start <key>`; the agent loses its conversation but keeps its brief, checkpoint and inbox.

## Messages

**`ccs send` times out.** The agent is busy (use `--queue` to type it into the running turn), its input box has
someone's half-typed text, or its terminal shows a menu. The message is in its inbox either way. `ccs peek <key>`.

**The agent didn't react to a long message.** Messages over 400 characters are written to the inbox and the agent
gets a pointer. If its rules don't mention the inbox, add RULES.md section 2 from the template.

## Usage limits

**`usage: unavailable`.** No Claude Code login for this user, an expired token (run `claude` and `/login`), no
network, or the endpoint changed. With `usage_check=off` everything except automatic PAUSE keeps working.

**Agents didn't resume after the reset.** `ccs status` shows whether PAUSE is still there and when it lifts. Agents
are woken only if their checkpoint says `paused`; one that wrote something else stays put. `ccs resume --all` wakes
every paused agent now.

**Agents pause too early or too late.** Thresholds: `pause_pct`, `pause_pct.bg`, `pause_pct.critical`,
`weekly_pause_pct`, and per-agent `prio.<key>`.

## After a Claude Code update

If `ccs ls` shows agents as never idle, or `ccs send` always times out, the status line text may have changed.
`ccs peek <key>` and compare with `ready_marker` (`bypass permissions`) and `busy_marker` (`esc to interrupt`) in
`ccs.conf`; set them to what your version shows, and open an issue.

## Turning it off

`ccs disarm` stops every keeper action (no pauses, nudges, waits or boot restarts) without touching the agents.
`ccs arm` turns it back on.
