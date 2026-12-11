# Configuration

Everything lives in `CCS_HOME` (default `~/agent-teams`). Settings are in `CCS_HOME/ccs.conf`: one `key=value` per
line, `#` starts a comment. A missing key uses its default; changes apply at the next command or tick, no restart.

## Settings

### Sessions

| Key | Default | Meaning |
|---|---|---|
| `claude` | `claude` | The Claude Code binary: a name on `PATH` or an absolute path. |
| `multiplexer` | *(auto)* | `tmux` or `screen`. Empty: tmux if installed, else screen. |
| `remote_control` | `1` | Start every agent with `--remote-control <Name>`, so it shows in the Claude app. `0` turns it off. |
| `claude_args` | | Extra arguments for every agent, e.g. `--settings /path/agents.json`. |
| `claude_env` | | Extra environment for every agent: `KEY=value KEY2=value`. |
| `ready_marker` | `bypass permissions` | Text in Claude Code's status line while it waits at its prompt. |
| `busy_marker` | `esc to interrupt` | Text in the status line while a turn runs. |
| `lead` | `lead` | Key of the lead agent: gets stall reports; exempt from stall nudges. |

Per-agent arguments (model, effort, anything else) are the last field of its line in `sessions`. `ccs new --model`
and `--effort` write them; `ccs model <key> <m>` and `ccs effort <key> <e>` change them (applied at the next start;
`ccs restart <key>` to apply now).

### Usage limits

| Key | Default | Meaning |
|---|---|---|
| `usage_check` | `oauth` | `oauth`: read your plan's usage with Claude Code's login. `off`: never PAUSE (API-key users, or if the endpoint breaks). |
| `pause_pct` | `90` | 5-hour window: PAUSE at this percent, for `normal` agents. |
| `pause_pct.bg` | `85` | Threshold for agents with `prio.<key>=bg`. |
| `pause_pct.critical` | `97` | Threshold for agents with `prio.<key>=critical`. |
| `weekly_pause_pct` | `97` | Weekly window threshold (all tiers). |
| `prio.<key>` | `normal` | `bg`, `normal` or `critical` for one agent. `ccs new --prio` writes it. |
| `resume_grace_s` | `120` | Wait this long after a window resets before waking agents. |

### Keeper

| Key | Default | Meaning |
|---|---|---|
| `nudge_gap_s` | `600` | Never nudge one agent twice within this many seconds. |
| `stall_min` | `45` | A `working` agent idle this many minutes, with no open wait, gets one nudge. `0` = off. |
| `compact_enabled` | `1` | `/compact` idle `waiting`/`done` agents whose context is above `compact_threshold`. |
| `compact_threshold` | `150000` | Tokens. |
| `start_min_mem_mb` | `800` | A start (new, reopen, boot) waits for this much available memory... |
| `start_max_load` | *(2 × CPUs)* | ...and for the 1-minute load average to be below this... |
| `start_gap_s` | `60` | ...and for this many seconds since the previous start. |
| `net_check_url` | `https://api.anthropic.com/` | What the watchdog fetches to decide the network is up (any HTTP answer counts). |

### Phone pushes

| Key | Default | Meaning |
|---|---|---|
| `ntfy_url` | `https://ntfy.sh` | Your ntfy server. |
| `ntfy_topic` | | Topic to publish to. Empty: pushes are off. Use a long random string. |
| `ntfy_token` | | Access token, for a protected topic on your own server. |
| `quiet_hours` | `23-08` | Local hours when non-urgent pushes are held (sent together when they end). Empty: never hold. |

Keep `ccs.conf` readable only by you if it holds a token: `chmod 600 ~/agent-teams/ccs.conf`.

## Environment variables

| Variable | Meaning |
|---|---|
| `CCS_HOME` | The home folder (default `~/agent-teams`). Set it for the units too if you change it. |
| `CCS_CONF` | Use this config file instead of `CCS_HOME/ccs.conf`. |
| `CCS_CLAUDE_HOME` | Claude Code's folder (default `~/.claude`). |
| `CCS_RUNTIME` | Runtime stamps (default `$XDG_RUNTIME_DIR/ccs`, falling back to `CCS_HOME/state/run`). |
| `CCS_TMUX_SOCKET` | tmux socket name (default `ccs`). |
| `HEAVY_LOCK` | Lock file for `heavy-run` (default `$XDG_RUNTIME_DIR/heavy.lock`). |
| `CCS_BIN_DIR` | Where `install.sh` links the commands (default `~/.local/bin`). |

Tests also use `CCS_FAKE_UTIL`, `CCS_FAKE_RESET`, `CCS_NET_UP` to simulate usage and the network.

## Files in CCS_HOME

| Path | Written by | What |
|---|---|---|
| `ccs.conf` | you | settings |
| `RULES.md` | you | rules every agent reads first |
| `orders.log` | `ccs order` | standing orders with ids (`MMDD-N`) |
| `sessions` | `ccs new/stop/reopen` | the agent list |
| `teams/<Team>/briefs/<key>.md` | `ccs new` | each agent's brief |
| `teams/<Team>/checkpoints/<key>.md` | the agent | its state and progress |
| `teams/<Team>/inbox/<key>.md` | `ccs send` | every message it was sent |
| `state/ARMED` | `ccs arm` | keeper on (delete = off) |
| `state/PAUSE`, `state/RESUME` | usage tick | the current pause, and the last resume |
| `state/ALERT` | watchdog | something only a human can fix (e.g. login expired) |
| `state/waits/*.json` | `ccs wait` | open waits |
| `state/log/ccs.log` | every command | what the keeper did and why |

The team name is the first word of the agent's Name (`"Frontend One"` → `Frontend`) unless you pass `--team`.
