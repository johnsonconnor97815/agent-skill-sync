"""Exercise the foreground watcher as a real child process."""

import json
import os
import signal
import subprocess
import sys
import time
import unittest

from test_sync import HERE, Projects, agent, file_tree, put, role_paths, skill


class WatchTests(Projects):
    def test_start_add_edit_invalid_fix_move_and_delete(self):
        initial = skill(self.src)
        first = agent(self.src)
        script = put(initial.parent / "scripts/action", "one", 0o700)
        stdout = self.base / "out.jsonl"
        stderr = self.base / "err.jsonl"
        targets = (self.dest, self.other)
        with stdout.open("wb") as out, stderr.open("wb") as err:
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "agent_skill_sync",
                    "watch",
                    "--interval",
                    "0.1",
                    "--json",
                    "-s",
                    self.src,
                    *targets,
                ],
                cwd=HERE,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
            )

        def until(test):
            deadline = time.monotonic() + 9
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if test():
                        return
                except (OSError, json.JSONDecodeError):
                    pass
                time.sleep(0.03)
            self.fail(
                f"watch error {process.poll()!r}\n{stderr.read_text()[-600:]}\n{stdout.read_text()[-400:]}"
            )

        try:
            until(lambda: len(stdout.read_text().splitlines()) == 1)
            self.assertTrue(all((root / ".agents/skills/demo/SKILL.md").exists() for root in targets))
            bad = file_tree(self.dest)
            first.write_text("---\ndescription: [broken\n---\n")
            put(script, "two", 0o751)
            until(lambda: "helper.md" in stderr.read_text())
            self.assertEqual(file_tree(self.dest), bad)
            agent(self.src, text="two")
            added = skill(self.src, "another", manual=True)
            until(
                lambda: all(
                    (root / "skills/another/agents/openai.yaml").exists()
                    and "two" in role_paths(root)[-1].read_text()
                    for root in targets
                )
            )
            for root in targets:
                target = root / "skills/demo/scripts/action"
                self.assertEqual(target.read_text(), "two")
                self.assertEqual(target.stat().st_mode & 0o777, 0o751)
            added.parent.rename(added.parent.with_name("renamed"))
            skill(self.src, "renamed")
            put(self.src / "agents/pending.tmp", first.read_text().replace("two", "last")).replace(first)
            until(
                lambda: all(
                    (root / "skills/renamed/SKILL.md").exists()
                    and not (root / "skills/another").exists()
                    and all("last" in p.read_text() for p in role_paths(root))
                    for root in targets
                )
            )
            (self.src / "skills/renamed").rename(self.base / "away")
            first.unlink()
            until(
                lambda: all(
                    not (root / "skills/renamed").exists()
                    and not any(p.exists() for p in role_paths(root))
                    for root in targets
                )
            )
            self.assertTrue(all(json.loads(line)["applied"] for line in stdout.read_text().splitlines()))
        finally:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            self.assertFalse(os.path.exists(f"/proc/{process.pid}"))
        self.assertEqual(process.returncode, 130)


if __name__ == "__main__":
    unittest.main()
