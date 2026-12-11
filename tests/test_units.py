"""Unit tests: python3 -m unittest discover -s tests"""
import json
import os
import sys
import tempfile
import time
import unittest

TMP = tempfile.mkdtemp()
os.environ.update(CCS_HOME=os.path.join(TMP, "home"), CCS_CLAUDE_HOME=os.path.join(TMP, "claude"),
                  CCS_RUNTIME=os.path.join(TMP, "run"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ccs import config, core, keeper, notify, term  # noqa: E402

# What a real Claude Code prompt looks like, as tmux capture-pane and screen hardcopy show it (blank lines dropped)
TMUX_EMPTY = ["⏺ done", "─" * 80, "❯ ", "─" * 80, "  ⏵⏵ bypass permissions on (shift+tab to cycle)"]
TMUX_DRAFT = ["⏺ done", "─" * 80, "❯ half a message", "─" * 80, "  ⏵⏵ bypass permissions on (shift+tab to cycle)"]
TMUX_BUSY = ["✻ Thinking… (3s)", "─" * 80, "❯ ", "─" * 80,
             "  ⏵⏵ bypass permissions on (shift+tab to cycle) · esc to interrupt"]
SCREEN_EMPTY = ["; Leavening (14m 44s)", "o  Press up to edit queued messages",
                "  bypass permissions on (shift+tab to cycle)"]
SCREEN_DRAFT = ["result line", "o  fix the bug please", "  bypass permissions on (shift+tab to cycle)"]
TRUST = ["Quick safety check", "❯ 1. Yes, I trust this folder", "  2. No, exit"]


class TermParsing(unittest.TestCase):
    def test_ready_and_busy(self):
        self.assertTrue(term.ready(TMUX_EMPTY))
        self.assertFalse(term.busy(TMUX_EMPTY))
        self.assertTrue(term.busy(TMUX_BUSY))
        self.assertFalse(term.ready(TRUST))

    def test_draft_tmux(self):
        self.assertEqual(term.draft(TMUX_EMPTY), "")
        self.assertEqual(term.draft(TMUX_DRAFT), "half a message")
        self.assertEqual(term.draft(TMUX_BUSY), "")

    def test_draft_screen(self):
        self.assertEqual(term.draft(SCREEN_EMPTY), "")
        self.assertEqual(term.draft(SCREEN_DRAFT), "fix the bug please")

    def test_chat_output_is_not_a_draft(self):
        v = ["some output line", "  ⏵⏵ bypass permissions on"]
        self.assertEqual(term.draft(v), "")

    def test_trust(self):
        self.assertTrue(term.trust_prompt(TRUST))


class Config(unittest.TestCase):
    def test_load(self):
        p = os.path.join(TMP, "c.conf")
        with open(p, "w") as f:
            f.write("# comment\npause_pct=80   # inline\nprio.lead=critical\nbogus line\n")
        c = config.load(p)
        self.assertEqual(c["pause_pct"], "80")
        self.assertEqual(c["prio.lead"], "critical")
        self.assertEqual(c["weekly_pause_pct"], config.DEFAULTS["weekly_pause_pct"])


class Sessions(unittest.TestCase):
    def setUp(self):
        os.makedirs(config.CCS_HOME, exist_ok=True)
        with open(config.SESSIONS, "w") as f:
            f.write("# key|Name|cwd|session id|terminal|checkpoint|claude args\n"
                    "a1|Alpha One|/w/a|sid-a|ccs-a1|/cp/a1.md|--model haiku\n"
                    "#b2|Beta Two|/w/b|sid-b|ccs-b2|\n")

    def test_parse(self):
        es = core.all_entries()
        self.assertEqual([e["key"] for e in es], ["a1", "b2"])
        self.assertEqual(es[0]["extra"], "--model haiku")
        self.assertTrue(es[1]["off"])
        self.assertEqual(es[1]["checkpoint"], os.path.join(config.TEAMS, "Beta", "checkpoints", "b2.md"))
        self.assertEqual([e["key"] for e in core.sessions()], ["a1"])

    def test_update_roundtrip(self):
        core.update("a1", sid="new-sid", off=True)
        e = core.find("a1")
        self.assertEqual(e["sid"], "new-sid")
        self.assertTrue(e["off"])
        with open(config.SESSIONS) as f:
            self.assertTrue(f.read().startswith("# key|"))

    def test_launch_command(self):
        s = core.find("a1")
        cmd = core.launch_command(s, resume=True)
        self.assertIn("--resume sid-a", cmd)
        self.assertIn("-u CLAUDE_CODE_CHILD_SESSION", cmd)
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertIn("--name 'Alpha One'", cmd)
        self.assertIn("--remote-control 'Alpha One'", cmd)
        self.assertIn("--session-id sid-a", core.launch_command(s, resume=False))


class Transcript(unittest.TestCase):
    def setUp(self):
        self.s = dict(key="t1", name="T", cwd="/w/t", sid="sid-t", checkpoint=os.path.join(TMP, "t1.md"))
        path = core.transcript(self.s)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path = path

    def write(self, *entries):
        with open(self.path, "w") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def test_path(self):
        self.assertTrue(self.path.endswith("/projects/-w-t/sid-t.jsonl"))

    def test_last_error(self):
        err = dict(type="assistant", isApiErrorMessage=True, error="rate_limit", message={"content": "limit"})
        self.write(dict(type="user", message={"content": "hi"}), err)
        self.assertEqual(core.last_error(self.s)[0], "rate_limit")
        self.write(err, dict(type="user", message={"content": "[ccs] nudge"}))
        self.assertEqual(core.last_error(self.s)[0], "rate_limit", "our own unanswered nudge is skipped")
        self.write(err, dict(type="user", message={"content": "a human prompt"}))
        self.assertIsNone(core.last_error(self.s))

    def test_context_tokens(self):
        u = dict(input_tokens=5, cache_read_input_tokens=1000, cache_creation_input_tokens=200)
        self.write(dict(type="assistant", message={"usage": u}))
        self.assertEqual(core.context_tokens(self.s), (1205, None))
        self.write(dict(type="assistant", message={"usage": u}),
                   dict(type="system", subtype="compact_boundary", timestamp="2026-01-01T00:00:00Z",
                        compactMetadata={"postTokens": 300}))
        tokens, at = core.context_tokens(self.s)
        self.assertEqual(tokens, 300)
        self.assertIsNotNone(at)

    def test_checkpoint_state(self):
        with open(self.s["checkpoint"], "w") as f:
            f.write("# x\n**state:** Waiting\n")
        self.assertEqual(core.checkpoint_state(self.s), "waiting")
        os.unlink(self.s["checkpoint"])
        self.assertEqual(core.checkpoint_state(self.s), "working")


class Waits(unittest.TestCase):
    def test_conditions(self):
        p = os.path.join(TMP, "flag")
        self.assertFalse(keeper.check_cond(f"file:{p}")[0])
        open(p, "w").close()
        self.assertTrue(keeper.check_cond(f"file:{p}")[0])
        self.assertTrue(keeper.check_cond(f"at:{time.time() - 1}")[0])
        self.assertFalse(keeper.check_cond(f"at:{time.time() + 99}")[0])
        log = os.path.join(TMP, "x.log")
        with open(log, "w") as f:
            f.write("building\nBUILD SUCCESS in 3s\n")
        self.assertTrue(keeper.check_cond(f"log:{log}~BUILD (SUCCESS|FAILURE)")[0])
        self.assertFalse(keeper.check_cond(f"log:{log}~nope")[0])
        self.assertFalse(keeper.check_cond("bogus:1")[0])


class Limits(unittest.TestCase):
    def test_tiers(self):
        config._cache = dict(config.DEFAULTS, **{"prio.l": "critical", "prio.b": "bg"})
        try:
            self.assertEqual(keeper.session_limit({"key": "l"}, "5-hour"), 97)
            self.assertEqual(keeper.session_limit({"key": "b"}, "5-hour"), 85)
            self.assertEqual(keeper.session_limit({"key": "x"}, "5-hour"), 90)
            self.assertEqual(keeper.session_limit({"key": "b"}, "weekly"), 97)
            self.assertEqual(keeper.pause_limit([{"key": "l"}, {"key": "b"}], "5-hour"), 85)
        finally:
            config.reset()


class Notify(unittest.TestCase):
    def test_secret_filter(self):
        self.assertIn("refused", notify.send("update", "token=abc123def"))
        self.assertIn("refused", notify.send("update", "mail me at a@b.co"))
        self.assertIn("dry-run", notify.send("update", "build finished", dry=True))
        self.assertIn("unknown", notify.send("shout", "x"))

    def test_quiet_hours(self):
        config._cache = dict(config.DEFAULTS, quiet_hours="23-08")
        try:
            t = time.mktime((2026, 1, 1, 23, 30, 0, 0, 0, -1))
            end = notify.quiet_until(t)
            self.assertEqual(time.localtime(end).tm_hour, 8)
            self.assertEqual(time.localtime(end).tm_mday, 2)
            self.assertEqual(notify.quiet_until(time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))), 0)
            self.assertEqual(time.localtime(notify.quiet_until(time.mktime((2026, 1, 1, 3, 0, 0, 0, 0, -1)))).tm_mday, 1)
        finally:
            config.reset()


if __name__ == "__main__":
    unittest.main()
