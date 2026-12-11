# Phone control

## 1. Claude app (Remote Control)

Every agent is started with `--remote-control <Name>`. As long as it runs, it appears in the Claude app (iOS,
Android) and on claude.ai under that name, and you can read the conversation and type into it as if you were at the
server. Nothing to set up beyond being logged in to the same account on your phone.

Tips:

- Talk to the lead. Let it pass work on with `ccs send`; that keeps every agent's inbox and checkpoint complete.
- Typing into an agent from the app while `ccs` wants to send it something is safe: `ccs` sees text in the input
  box and waits.
- An agent that is stopped (`ccs stop`) disappears from the list. `ccs reopen <key>` (or ask the lead to) brings it
  back with its conversation.

If you don't want agents reachable from the app, set `remote_control=0`.

## 2. Push notifications (ntfy)

[ntfy](https://ntfy.sh) delivers pushes to an app on your phone with nothing but an HTTP POST, which suits a
headless server.

1. Install the ntfy app and subscribe to a topic. The topic name is the only protection on the public server, so
   make it long and random: `python3 -c 'import secrets; print("ccs-" + secrets.token_urlsafe(18))'`.
2. In `~/agent-teams/ccs.conf`: `ntfy_topic=<that topic>`.
3. Test: `ccs notify update "Hello" "from the server"`.

Self-hosting ntfy, or a protected topic: also set `ntfy_url` and `ntfy_token`.

Kinds and priorities:

| Kind | ntfy priority | Use for |
|---|---|---|
| `urgent` | 5 (breaks through quiet hours) | something is down and needs you now |
| `question` | 4 | a decision only you can make |
| `done` | 3 | a piece of work is finished |
| `update` | 2 | progress, FYI |

During `quiet_hours` everything except `urgent` is held and sent in one batch when they end. Text that looks like a
token, password or email address is refused rather than sent.

The keeper pushes by itself when agents pause and resume for the usage limit, when the Claude login expires, and when
agents fail to come back after a reboot. Agents push when their brief or RULES.md tell them to; a good default is a
`done` push from the lead when a goal is finished and a `question` push for each new `needs-human:` line.

## 3. SSH

Any SSH client on the phone works: `ccs ls`, `ccs log lead`, `ccs attach lead` (leave with `Ctrl-b d`; for screen
`Ctrl-a d`). Don't open SSH to the internet with a password; use keys, and reach the server over Tailscale,
WireGuard or another VPN.

## 4. Another Claude in charge

A Claude session somewhere else (Claude Duet, Claude Code on a laptop, a scheduled cloud session) can act as the
team's manager so you only hear about decisions:

| How it reaches the team | What it needs | What it can do |
|---|---|---|
| Remote Control, through the lead | same Claude account | everything the lead can do, by asking the lead |
| `ssh server ccs ...` | an SSH key for the agents' user | read state (`ccs ls --json`, `ccs asks`, `ccs log`), message agents (`ccs send ... --from <name>`), record orders, start and stop agents |
| Session-to-session messages | a Claude client that can message your other sessions | message an agent by its name |

`ccs ls --json` gives each agent's key, name, running state, checkpoint state, context size, model, priority and
folder, plus whether PAUSE is in force. `ccs asks` lists every `needs-human:` line with its agent.

A standing order that works well:

> Every hour, and whenever I message you: run `ccs ls --json` and `ccs asks` on the server. If an agent is blocked
> on something you can decide from its brief and the orders log, tell it (`ccs send <key> "..." --from manager`).
> Collect everything only I can decide into one `ccs notify question` push. Never approve spending money, account
> changes or anything public on my behalf.

Record decisions with `ccs order "..." --by <who>` so every agent can check the id, and so the next session (or the
next you) can see why something happened.
