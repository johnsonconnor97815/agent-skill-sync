import unittest
from contextlib import ExitStack
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from queue import SimpleQueue
from unittest.mock import patch

import pyte

from agent_skill_sync import terminal as term

LINE = "─" * 60


def frame(prompt="> ", footer="? for shortcuts", status=""):
    return (
        f"\033[2J\033[H{status}\r\n{LINE}\r\n{prompt}\r\n{LINE}\r\n{footer}"
        f"\033[3;{1 + len(prompt)}H\033[?25h"
    ).encode()


class TerminalTests(unittest.TestCase):
    def check_launch(self, version):
        """Stop at the first project operation, before spawning a terminal."""
        with ExitStack() as stack:

            def mock(name, **kwargs):
                return stack.enter_context(patch(f"agent_skill_sync.terminal.{name}", **kwargs))

            stack.enter_context(patch.object(term.sys, "platform", "linux"))
            mock("os.isatty", return_value=True)
            mock("shutil.which", return_value=str(Path(__file__).resolve()))
            mock("subprocess.run", side_effect=[version])
            sync = mock("batch", side_effect=RuntimeError("reached sync"))
            try:
                term.launch(Path("."), None, [])
            finally:
                self.sync_calls = sync.call_count

    def test_both_verified_interactive_versions_reach_sync(self):
        for v in ("1.5.31", "1.5.32"):
            with self.subTest(version=v):
                with self.assertRaisesRegex(RuntimeError, "reached sync"):
                    self.check_launch(CompletedProcess([], 0, v + "\n"))
                self.assertEqual(self.sync_calls, 1)

    def test_unverified_or_failed_version_stops_before_sync(self):
        for code, output in [
            (0, "1.5.30"), (0, "1.5.33"), (0, "1.5.32-dev"),
            (0, "1.5.32\nother"), (0, ""), (1, "1.5.32"),
        ]:
            with self.subTest(code=code, output=output):
                with self.assertRaisesRegex(ValueError, "1[.]5[.]31.*1[.]5[.]32"):
                    self.check_launch(CompletedProcess([], code, output))
                self.assertEqual(self.sync_calls, 0)
        with self.assertRaisesRegex(ValueError, "无法确认"):
            self.check_launch(TimeoutExpired("agy", 8))
        self.assertEqual(self.sync_calls, 0)

    def test_only_empty_ordinary_prompt_is_eligible(self):
        screen = pyte.Screen(80, 16)
        stream = pyte.ByteStream(screen)
        for prompt, footer, ok in [
            ("> ", "? for shortcuts", True),
            ("> 中文草稿", "? for shortcuts", False),
            ("> ", "esc to cancel", False),
            ("> ", "enter confirm", False),
            ("> /commands", "? for shortcuts", False),
            ("> ", "", False),
        ]:
            stream.feed(frame(prompt, footer))
            self.assertEqual(term.empty_prompt(screen), ok)
        stream.feed(frame() + b"\033[?25l")
        self.assertFalse(term.empty_prompt(screen))

    def relay(self, schedule, *, foreground=True):
        """Feed both keyboard and application streams. No real terminal or timer."""
        master = 39
        events = SimpleQueue()
        events.put(("new", None))
        sent, notices = [], []
        elapsed = 0.0
        queue = iter([*schedule, (0.1, master, b"")])
        value = b""

        def select(sources, _w, _e, timeout):
            nonlocal elapsed, value
            if timeout == 0:
                return [], [], []
            delta, fd, value = next(queue)
            elapsed += delta
            return [fd] if fd is not None else [], [], []

        def write(fd, data):
            if fd == master:
                sent.append((elapsed, data))

        with ExitStack() as stack:

            def set_mock(name, **kw):
                stack.enter_context(patch(f"agent_skill_sync.terminal.{name}", **kw))

            set_mock("time.monotonic", side_effect=lambda: elapsed)
            set_mock("_size", return_value=(16, 80))
            set_mock("signal.signal")
            set_mock("termios.tcgetattr")
            set_mock("termios.tcsetattr")
            set_mock("tty.setraw")
            set_mock("os.read", side_effect=lambda *_: value)
            set_mock("select.select", side_effect=select)
            set_mock("foreground", return_value=foreground)
            set_mock("_write", side_effect=write)
            set_mock("_notice", side_effect=notices.append)
            term._relay(master, 22, Path("/unused"), "old", events)
        return sent, notices

    def test_partial_repaint_queues_new_keystrokes_until_ack(self):
        sent, notices = self.relay(
            [
                (0.1, 39, frame()),
                (0.8, None, b""),
                (0.1, 0, b"private draft"),
                (0.2, 39, frame(status="Reloading skills...")),
                (0.3, 39, b"\033[1;7Hed 26 skills: 0 added, 1 updated, 0 removed.\033[3;3H"),
                (1.0, None, b""),
            ]
        )
        self.assertEqual([b for _, b in sent], [term.RELOAD, b"private draft"])
        self.assertAlmostEqual(sent[-1][0], 1.5)
        self.assertFalse(notices)

    def test_stale_receipt_cannot_release_buffer_and_timeout_stays_passive(self):
        sent, notices = self.relay(
            [
                (0.1, 39, frame(status="Reloaded 26 skills (no changes).")),
                (0.8, None, b""),
                (0.1, 0, b"draft\r"),
                (6.2, None, b""),
                (0.1, 0, b"\x07"),
                (0.1, 0, b"safe text"),
                (0.9, None, b""),
            ]
        )
        self.assertEqual([b for _, b in sent], [term.RELOAD, b"safe text"])
        self.assertTrue(any("Ctrl+G" in n for n in notices))

    def test_no_changes_receipt_and_unrelated_foreground(self):
        stream = [
            (0.1, 39, frame()),
            (0.8, None, b""),
            (0.1, 0, b"x"),
            (0.3, 39, frame(status="Reloaded 26 skills (no changes).")),
            (0.9, None, b""),
        ]
        received, notices = self.relay(stream)
        self.assertFalse(notices)
        self.assertEqual([b for _, b in received], [term.RELOAD, b"x"])
        received, notices = self.relay(stream, foreground=False)
        self.assertEqual([b for _, b in received], [b"x"])

    def test_draft_and_running_reply_delay_the_refresh(self):
        sequence = [
            (0.1, 39, frame("> draft")),
            (1, None, b""),
            (0.1, 0, b"\r"),
            (0.1, 39, frame(footer="esc to cancel")),
            (1, None, b""),
            (0.1, 39, frame()),
            (0.5, None, b""),
            (0.1, 39, frame(status="Reloaded 26 skills (no changes).")),
        ]
        sent, notices = self.relay(sequence)
        self.assertEqual([b for _, b in sent], [b"\r", term.RELOAD])
        self.assertAlmostEqual(sent[-1][0], 2.9)
        self.assertFalse(notices)


if __name__ == "__main__":
    unittest.main()
