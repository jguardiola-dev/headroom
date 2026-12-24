import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import activity  # noqa: E402


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def assistant(*content, stop="tool_use", at=None, **more):
    line = {"type": "assistant", "message": {"stop_reason": stop, "content": list(content)}, **more}
    if at is not None:
        line["timestamp"] = stamp(at)
    return line


def user(content, **more):
    return {"type": "user", "message": {"content": content}, **more}


def use(call, name="Bash", **given):
    return {"type": "tool_use", "id": call, "name": name, "input": given}


def result(call):
    return {"type": "tool_result", "tool_use_id": call}


def text(words="ok"):
    return {"type": "text", "text": words}


THINKING = {"type": "thinking"}
SUMMARY = {"type": "system", "subtype": "stop_hook_summary"}


class ActivityTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        # Long paths need the prefix to be removed; this runs before cleanup().
        self.addCleanup(shutil.rmtree, activity.long_path(self.root), True)
        self.now = float(int(time.time()))
        self.activity = activity.Activity(self.root, clock=lambda: self.now)
        self.main = self.file("s1.jsonl")

    def file(self, name, project="proj"):
        return os.path.join(self.root, project, name)

    def agent(self, name="a", session="s1", sub=""):
        return os.path.join(self.root, "proj", session, "subagents", sub, f"agent-{name}.jsonl")

    def write(self, *lines, path=None, mode="w", age=0.0, end="\n"):
        path = activity.long_path(path or self.main)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode, encoding="utf-8", newline="") as handle:
            handle.write("\n".join(line if isinstance(line, str) else json.dumps(line)
                                   for line in lines) + end)
        os.utime(path, (self.now - age, self.now - age))

    def meta(self, path, **fields):
        self.write(fields, path=path[:-len(".jsonl")] + ".meta.json")

    def all(self):
        self.activity.refresh()
        return self.activity.sessions()

    def one(self):
        sessions = self.all()
        self.assertEqual(len(sessions), 1, sessions)
        return sessions[0]

    def doing(self):
        session = self.one()
        action = session.action
        return (session.state, action and action.verb, action and action.what)

    def again(self, *lines, **how):
        """Rewrite the main transcript one second later."""
        self.now += 1
        self.write(*lines, **how)
        return self.doing()

    def test_a_running_tool(self):
        self.write(user("go"), assistant(use("1", description="Run the tests"), at=self.now - 30))
        session = self.one()
        self.assertEqual(session, activity.Session(
            "s1", self.main, "working",
            activity.Action("run", "Run the tests", self.now - 30), (), self.now))

    def test_since_falls_back_to_the_file_date(self):
        self.write(assistant(use("1"), timestamp="yesterday"), age=5)
        self.assertEqual(self.one().action.since, self.now - 5)

    def test_several_tools_the_last_unfinished_one_wins(self):
        calls = [assistant(use(str(i), description=f"step {i}")) for i in (1, 2, 3)]
        self.write(user("go"), *calls, user([result("3")]))
        self.assertEqual(self.doing(), ("working", "run", "step 2"))
        self.assertEqual(self.again(user("go"), *calls, user([result("3"), result("2")])),
                         ("working", "run", "step 1"))
        self.assertEqual(self.again(user("go"), *calls,
                                    user([result("1"), result("2"), result("3")])),
                         ("working", "think", ""))

    def test_an_earlier_tool_still_running_is_found_blocks_back(self):
        big = assistant(text("x" * activity.BLOCK_BYTES), stop=None)
        self.write(user("go"), assistant(use("1", description="long one")), big,
                   assistant(use("2")), user([result("2")]))
        self.assertEqual(self.doing(), ("working", "run", "long one"))

    def test_a_turn_split_in_lines(self):
        lines = [user("go")]
        for line, wanted in (
                (assistant(THINKING, stop=None), ("working", "think", "")),
                (assistant(text(), stop=None), ("working", "think", "")),
                (assistant(use("1", "Grep", pattern="def x")), ("working", "search", "def x")),
                (user([result("1")]), ("working", "think", "")),
                (assistant(THINKING, stop="end_turn"), ("working", "think", "")),
                (assistant(text(), stop="end_turn"), ("done", None, None))):
            lines.append(line)
            self.assertEqual(self.again(*lines), wanted, line)

    def test_type_may_come_last_in_a_line(self):
        self.write('{"message": {"content": "go"}, "type": "user"}')
        self.assertEqual(self.doing(), ("working", "think", ""))

    def test_a_stop_summary_ends_the_turn(self):
        self.write(user("go"), assistant(text(), stop=None), SUMMARY, {"type": "mode"})
        self.assertEqual(self.doing(), ("done", None, None))

    def test_asking(self):
        for name in ("AskUserQuestion", "ExitPlanMode"):
            self.assertEqual(self.again(assistant(use("1", name))), ("asking", "ask", ""), name)
        self.now += activity.ASK_S - 1
        self.assertEqual(self.doing()[0], "asking")
        self.now += 2
        self.assertEqual(self.all(), [])

    def test_interrupted(self):
        for content in ("[Request interrupted by user]",
                        [text("[Request interrupted by user for tool use]")]):
            self.assertEqual(self.again(assistant(use("1")), user(content)),
                             ("done", None, None), content)

    def test_other_ends_with_no_answer_to_come(self):
        failed = {**assistant(text("API Error"), stop="stop_sequence"), "isApiErrorMessage": True}
        self.assertEqual(self.again(user("go"), failed), ("done", None, None))
        self.assertEqual(self.again(user("<command-name>/x</command-name>"), user("<local-command-stdout></local-command-stdout>")),
                         ("done", None, None))

    def test_the_path_of_a_session(self):
        self.write(user("go"))
        self.assertIsNone(self.activity.path("s1"))  # Nothing read yet.
        self.all()
        self.assertEqual(self.activity.path("s1"), self.main)
        self.now += activity.RECENT_S + 60  # No longer shown, but it can still be named.
        self.assertEqual(self.all(), [])
        self.activity.clear()
        self.assertEqual(self.activity.path("s1"), self.main)
        self.assertIsNone(self.activity.path("other"))

    def test_a_command_of_the_app_does_not_end_what_runs(self):
        self.assertEqual(self.again(user("go"), assistant(use("1", description="Build")),
                                    user("<command-name>/x</command-name>"), user("<local-command-stdout>ok</local-command-stdout>")),
                         ("working", "run", "Build"))

    def test_an_agent_of_a_workflow_that_has_handed_back(self):
        self.write(user("go"))
        for refused, left in ((True, 1), (False, 0)):
            self.now += activity.SCAN_S
            self.write(user("t"), assistant(use("1", "StructuredOutput")), user([{**result("1"), "is_error": refused}]), path=self.agent())
            self.assertEqual(len(self.one().helpers), left)

    def test_meta_and_sidechain_lines_are_ignored(self):
        self.write(user("go"), assistant(text(), stop="end_turn"),
                   user("caveat", isMeta=True), assistant(use("1"), isSidechain=True),
                   user("side", isSidechain=True))
        self.assertEqual(self.doing(), ("done", None, None))

    def test_the_verbs(self):
        cases = (
            ("Bash", {"command": "login --password x"}, "run", ""),
            ("PowerShell", {"command": "x", "description": " List\n files "}, "run", "List files"),
            ("Monitor", {"command": "tail", "description": "the log"}, "run", "the log"),
            ("Edit", {"file_path": r"C:\a\b.py"}, "edit", "b.py"),
            ("Write", {"file_path": "/a/c.py"}, "edit", "c.py"),
            ("NotebookEdit", {"notebook_path": "a/d.ipynb"}, "edit", "d.ipynb"),
            ("Read", {"file_path": r"C:\a\e.txt"}, "read", "e.txt"),
            ("Glob", {"pattern": "*.py"}, "search", "*.py"),
            ("WebSearch", {"query": "news"}, "search", "news"),
            ("WebFetch", {"url": "https://u:p@example.com:8/a?k=1"}, "web", "example.com"),
            ("WebFetch", {"url": "http://[bad"}, "web", ""),
            ("Agent", {"description": "Review"}, "agent", "Review"),
            ("Task", {"description": "y" * 500}, "agent", "y" * 200),
            ("TodoWrite", {"todos": []}, "plan", ""),
            ("mcp__x__update_plan", {}, "plan", ""),
            ("Skill", {"skill": "run"}, "use", "run"),
            ("mcp__server__read_the_page", {}, "use", "read the page"),
            ("Other", {}, "use", "Other"),
        )
        for name, given, verb, what in cases:
            self.assertEqual(self.again(assistant(use("1", name, **given))),
                             ("working", verb, what), name)

    def test_a_half_written_last_line(self):
        whole = json.dumps(assistant(use("1", description="next")))
        self.write(user("go"), whole[:-20], end="")
        self.assertEqual(self.doing(), ("working", "think", ""))
        self.assertEqual(self.again(whole[-20:], mode="a"), ("working", "run", "next"))

    def test_a_huge_file_with_nothing_useful(self):
        filler = json.dumps({"type": "mode", "pad": "x" * 1000})
        self.write(user("far back"), *[filler] * (2 * activity.MAX_BYTES // 1000))
        read = []

        def counting(*args, **kwargs):
            handle = open(*args, **kwargs)
            real = handle.read
            handle.read = lambda size: read.append(size) or real(size)
            return handle

        with mock.patch.object(activity, "open", counting, create=True):
            self.assertEqual(self.all(), [])
        self.assertEqual(sum(read), activity.MAX_BYTES)

    def test_a_line_longer_than_a_block(self):
        self.write(assistant(use("1", "Write", file_path="big.txt",
                                 content="x" * 2 * activity.BLOCK_BYTES)))
        self.assertEqual(self.doing(), ("working", "edit", "big.txt"))

    def test_helpers_with_and_without_meta(self):
        self.write(assistant(use("1", "Agent", description="Look")))
        first, second = self.agent("a"), self.agent("b", sub=os.path.join("workflows", "wf_1"))
        self.write(user("task", isSidechain=True),
                   assistant(use("2", "Read", file_path="f.py"), isSidechain=True),
                   path=first, age=60)
        self.meta(first, agentType="reviewer", description="Review changes")
        self.write(user("task", isSidechain=True), path=second)
        self.write("{}", path=self.file(os.path.join("s1", "subagents", "agent-a.record")))
        session = self.one()
        self.assertEqual([(h.kind, h.task, h.action.verb) for h in session.helpers],
                         [("", "", "think"), ("reviewer", "Review changes", "read")])
        self.assertEqual(session.state, "working")

    def test_finished_and_quiet_helpers_are_left_out(self):
        self.write(user("go"), assistant(text(), stop="end_turn"))
        self.write(user("t"), assistant(text(), stop="end_turn"), path=self.agent("done"))
        self.write(user("t"), assistant(use("1", "SubagentHandback")), user([result("1")]),
                   path=self.agent("handed"))
        self.write(user("t"), path=self.agent("quiet"), age=activity.THINK_S + 1)
        self.assertEqual(self.one().helpers, ())
        self.now += 1
        self.write(user("t"), assistant(use("1", "SubagentHandback")), user("more"),
                   path=self.agent("handed"))
        self.now += activity.SCAN_S
        self.assertEqual(len(self.one().helpers), 1)

    def test_a_session_known_only_by_its_helpers(self):
        self.write(user("t"), path=self.agent())
        session = self.one()
        self.assertEqual((session.state, session.action, len(session.helpers), session.path),
                         ("done", None, 1, self.main))
        self.now += 1
        self.write({"type": "mode"})
        self.assertEqual(self.one().state, "done")

    def test_a_helper_keeps_an_old_transcript_alive(self):
        self.write(assistant(use("1", "Agent", description="Look")), age=2 * activity.OLD_S)
        self.write(user("t"), path=self.agent())
        self.assertEqual(self.doing(), ("working", "agent", "Look"))

    def test_quiet_work_is_closed_and_old_sessions_forgotten(self):
        self.write(assistant(use("1", description="d", command="c")))
        self.assertEqual(self.doing()[0], "working")
        self.now += activity.THINK_S + 1
        self.assertEqual(self.doing()[0], "working")  # A command may take long.
        self.now += activity.CALL_S
        self.assertEqual(self.all(), [])
        self.assertEqual(self.activity.told("s1", "c"), "d")
        self.again(user("go"))
        self.now += activity.THINK_S + 1
        self.assertEqual(self.doing(), ("done", None, None))
        self.now += activity.ASK_S
        self.assertEqual(self.all(), [])
        self.assertIsNone(self.activity.told("s1", "c"))
        self.assertEqual((self.activity._found, self.activity._tails), ({}, {}))

    def test_newest_first_and_only_recent(self):
        for name, age in (("old", activity.RECENT_S + 1), ("b", 20), ("c", 10)):
            self.write(user("go"), path=self.file(name + ".jsonl", project=name), age=age)
        self.assertEqual([s.id for s in self.all()], ["c", "b"])

    def test_new_files_are_looked_for_every_ten_seconds(self):
        self.assertEqual(self.all(), [])
        self.write(user("go"))
        self.now += activity.SCAN_S - 1
        self.assertEqual(self.all(), [])
        self.now += 1
        self.assertEqual(len(self.all()), 1)

    def test_unchanged_files_are_not_opened_again(self):
        self.write(user("go"))
        self.write(user("t"), path=self.agent())
        self.meta(self.agent(), agentType="x")
        with mock.patch.object(activity, "open", wraps=open, create=True) as opening:
            self.all()
            self.assertEqual(opening.call_count, 3)
            for step in (2, activity.SCAN_S, 2):
                self.now += step
                self.assertEqual(len(self.one().helpers), 1)
            self.assertEqual(opening.call_count, 3)
            self.write(assistant(use("1")))
            self.all()
            self.assertEqual(opening.call_count, 4)

    def test_paths_beyond_260_characters(self):
        session = "s" * 100
        main = self.file(session + ".jsonl", project="p" * 120)
        agent = os.path.join(main[:-len(".jsonl")], "subagents", "agent-" + "a" * 80 + ".jsonl")
        self.assertGreater(len(main), 260)
        self.write(user("go"), path=main)
        self.write(user("t"), path=agent)
        self.meta(agent, agentType="deep")
        found = self.one()
        self.assertEqual((found.id, found.path, found.helpers[0].kind), (session, main, "deep"))

    def test_odd_content_never_raises(self):
        odd = [None, 5, "text", [], {}, [None, 5, "x", []]]
        lines = ['"user"', "[\"assistant\"]", "{\"user\"", '["user",' + "[" * 100000]
        for value in odd:
            lines += [{"type": "user", "message": value}, user(value),
                      {"type": "assistant", "message": value},
                      {"type": "assistant", "message": {"content": value}, "timestamp": value},
                      assistant({"type": value, "text": value}, stop=value),
                      assistant({"type": "tool_use", "id": value, "name": value}),
                      user([{"type": "tool_result", "tool_use_id": value}])]
            for name in ("Bash", "Read", "WebFetch", "Skill", "Grep"):
                lines.append(assistant(use("1", name, command=value, description=value,
                                           file_path=value, url=value, skill=value,
                                           pattern=value)))
            lines.append(assistant({"type": "tool_use", "id": "2", "name": "Bash", "input": value}))
        for count in range(1, len(lines) + 1):
            self.write(*lines[:count])
            activity._read_tail(self.main, True, self.now)
        self.assertEqual(self.again(*lines, assistant(use("9", "Read", file_path="ok"))),
                         ("working", "read", "ok"))
        self.write(user("t"), path=self.agent())
        self.now += activity.SCAN_S  # A new file is only seen by the next scan.
        for value in odd:
            self.write(json.dumps(value), path=self.agent()[:-len(".jsonl")] + ".meta.json")
            self.now += 1
            self.assertEqual([h.kind for h in self.one().helpers], [""], value)
        for value in odd:
            self.assertIsNone(self.activity.told(value, value))

    def test_disk_trouble_never_raises(self):
        self.write(user("go"))
        for error in (PermissionError, FileNotFoundError):
            with mock.patch.object(activity, "open", side_effect=error, create=True):
                self.assertEqual(activity_of(self), [])
        self.assertEqual(len(self.all()), 1)
        self.now += 1
        self.write(assistant(use("1")))
        with mock.patch.object(activity, "open", side_effect=PermissionError, create=True):
            self.assertEqual(self.doing(), ("working", "think", ""))  # What was known.
        self.assertEqual(self.doing()[1], "run")
        for error in (PermissionError, FileNotFoundError):
            self.now += activity.SCAN_S
            with mock.patch("os.scandir", side_effect=error):
                self.assertEqual(self.all(), [])
        os.remove(self.main)
        self.now += 1
        self.assertEqual(self.all(), [])
        self.assertEqual(activity.Activity(os.path.join(self.root, "none")).sessions(), [])

    def test_day_old_folders_are_not_opened(self):
        self.write(user("go"), age=2 * activity.OLD_S)
        self.write(user("t"), path=self.agent(), age=2 * activity.OLD_S)
        inner = os.path.dirname(self.agent())
        for folder in (inner, os.path.dirname(inner)):
            os.utime(folder, (self.now - 2 * activity.OLD_S,) * 2)
        with mock.patch("os.scandir", wraps=os.scandir) as listing:
            self.assertEqual(self.all(), [])
        self.assertFalse([c for c in listing.call_args_list if c.args[0].endswith("subagents")])
        self.now += activity.SCAN_S
        self.write(assistant(use("1", "Agent")))
        self.write(user("t"), path=self.agent())
        self.assertEqual(len(self.one().helpers), 1)

    def test_a_listing_date_lagging_behind_is_confirmed(self):
        self.write(user("go"))
        scandir, past = os.scandir, self.now - 3600

        class Lagging:
            def __init__(self, entry):
                self.name, self.path, self.is_dir = entry.name, entry.path, entry.is_dir

            def stat(self):
                return mock.Mock(st_mtime=past)

        class Listing:
            def __init__(self, folder):
                with scandir(folder) as entries:
                    self.entries = [Lagging(e) for e in entries]

            def __enter__(self):
                return iter(self.entries)

            def __exit__(self, *error):
                return False

        with mock.patch("os.scandir", Listing):
            self.assertEqual(self.one().seen, self.now)

    def test_told(self):
        command = "  " + "c" * 500 + "  "
        self.write(assistant(use("1", command=command, description="first"), at=self.now - 9),
                   assistant(use("2", "PowerShell", command="dir", description="List"),
                             at=self.now - 8))
        self.write(assistant(use("3", "Monitor", command=command, description="newer"),
                             isSidechain=True, at=self.now - 7), path=self.agent())
        self.all()
        self.assertEqual(self.activity.told("s1", command.strip()[:400]), "newer")
        self.assertEqual(self.activity.told("s1", " dir\n"), "List")
        self.assertIsNone(self.activity.told("s1", "other"))
        self.assertIsNone(self.activity.told("s2", "dir"))
        # Reading the older line again must not bring the older description back.
        self.now += 1
        self.write(assistant(use("1", command=command, description="first"), at=self.now - 10))
        self.all()
        self.assertEqual(self.activity.told("s1", command), "newer")

    def test_told_keeps_the_last_pairs(self):
        self.write(*[assistant(use(str(i), command=f"c{i}", description=f"d{i}"),
                               at=self.now - 500 + i)
                     for i in range(activity.MAX_TOLD + 1)])
        self.all()
        self.assertIsNone(self.activity.told("s1", "c0"))
        self.assertEqual(self.activity.told("s1", "c1"), "d1")

    def test_sessions_never_reads(self):
        self.write(user("go"))
        self.all()
        with mock.patch("os.stat", side_effect=AssertionError), \
                mock.patch("os.scandir", side_effect=AssertionError):
            self.assertEqual(len(self.activity.sessions()), 1)


def activity_of(case):
    """A first look, with nothing known from before."""
    fresh = activity.Activity(case.root, clock=lambda: case.now)
    fresh.refresh()
    return fresh.sessions()


if __name__ == "__main__":
    unittest.main()
