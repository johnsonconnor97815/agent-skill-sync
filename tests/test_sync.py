import contextlib
import io
import json
import os
import stat
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_skill_sync import transaction
from agent_skill_sync.cli import batch, main
from agent_skill_sync.files import PRIVATE, Blob, replace, snapshot
from agent_skill_sync.metadata import parse_markdown
from agent_skill_sync.source import Library
from agent_skill_sync.sync import make_plan
from agent_skill_sync.transaction import MANIFEST, PENDING, STATE, recover

HERE = Path(__file__).resolve().parents[1]
WORK = HERE / ".work"


def put(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)
    return path


def skill(root, name="demo", *, manual=False, text="one", layout="skills"):
    flag = "disable-model-invocation: true\n" if manual else ""
    return put(root / layout / name / "SKILL.md", f"---\ndescription: Sample\n{flag}---\n{text}\n")


def agent(root, name="helper", text="one", layout="agents"):
    return put(
        root / layout / f"{name}.md", f"---\nname: {name}\ndescription: Test agent\n---\n{text}\n"
    )


def role_paths(root, name="helper"):
    return [
        root / f"{parent}/{name}.{ext}"
        for parent, ext in (
            (".claude/agents", "md"),
            (".codex/agents", "toml"),
            (".pi/agents", "md"),
            ("tools/agy-roles", "md"),
        )
    ]


def file_tree(root):
    return {
        str(p.relative_to(root)): (
            os.readlink(p) if p.is_symlink() else (p.read_bytes(), p.stat().st_mode)
        )
        for p in root.rglob("*")
        if p.is_symlink() or p.is_file()
    }


class Projects(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=WORK)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "source"
        self.dest = self.base / "project A"
        self.other = self.base / "project B"
        for path in (self.src, self.dest, self.other):
            path.mkdir()

    def sync(self, *roots, source=None, write=True, undo=False):
        return batch(list(roots or [self.src]), source, write=write, undo=undo)[0]

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main([str(a) for a in args])
        return status, out.getvalue(), err.getvalue()


class SyncTests(Projects):
    def test_first_sync_and_idempotence(self):
        primary = skill(self.src, manual=True)
        original = agent(self.src, text="保留中文和 **Markdown**。")
        before = file_tree(self.src)
        status, data, _ = self.cli("check", self.src, "--json")
        self.assertEqual(status, 1)
        self.assertTrue(json.loads(data)["projects"][0]["pending"])
        self.assertEqual(before, file_tree(self.src))
        status, _, _ = self.cli(self.src, "--dry-run")
        self.assertEqual(status, 0)
        self.assertEqual(before, file_tree(self.src))
        changes = self.sync()
        self.assertEqual(len(changes["changes"]), 8)
        for parent in (".agents", ".claude"):
            link = self.src / parent / "skills"
            self.assertEqual(os.readlink(link), "../skills")
            self.assertTrue(primary.samefile(link / "demo/SKILL.md"))
        self.assertFalse((self.src / ".agents/skills.json").exists())
        self.assertEqual(
            json.loads((self.src / MANIFEST).read_text()), {"entries": [{"path": "tools/agy-roles"}]}
        )
        for path in role_paths(self.src):
            if path.suffix == ".toml":
                doc = tomllib.loads(path.read_text())
                body = doc["developer_instructions"]
            else:
                doc, body = parse_markdown(path.read_text(), str(path))
            self.assertEqual(doc["name"], "helper")
            self.assertEqual(body.strip(), "保留中文和 **Markdown**。")
        self.assertEqual(before["agents/helper.md"][0], original.read_bytes())
        files = {p: p.stat().st_mtime_ns for p in self.src.rglob("*") if p.is_file()}
        self.assertFalse(self.sync()["pending"])
        self.assertEqual(self.cli("check", self.src)[0], 0)
        self.assertEqual({p: p.stat().st_mtime_ns for p in files}, files)

    def test_fresh_copy_recovers_exact_generated_outputs_but_no_handwritten_files(self):
        skill(self.src, manual=True)
        agent(self.src)
        self.sync()
        shutil.copytree(
            self.src,
            self.dest,
            dirs_exist_ok=True,
            symlinks=True,
            ignore=shutil.ignore_patterns(PRIVATE),
        )
        for f in role_paths(self.dest):
            f.chmod(0o664)
        self.assertEqual(self.sync(self.dest)["changes"], [])
        self.assertFalse(self.sync(self.dest)["pending"])
        agent(self.dest, text="second")
        skill(self.dest, manual=False)
        self.sync(self.dest)
        self.assertTrue(all("second" in f.read_text() for f in role_paths(self.dest)))
        self.assertFalse((self.dest / "skills/demo/agents/openai.yaml").exists())
        shutil.copytree(
            self.src,
            self.other,
            dirs_exist_ok=True,
            symlinks=True,
            ignore=shutil.ignore_patterns(PRIVATE),
        )
        first = role_paths(self.other)[0]
        first.write_text(first.read_text() + "my edit")
        with self.assertRaisesRegex(ValueError, "同名"):
            self.sync(self.other)
        self.assertTrue(first.read_text().endswith("my edit"))

    def test_legacy_layout_and_unrelated_client_files(self):
        primary = skill(self.src, layout=".claude/skills", manual=True)
        original = agent(self.src, layout=".claude/agents")
        previous = original.read_bytes()
        foreign = put(self.src / ".agents/skills/other/SKILL.md", "unrelated")
        config = put(self.src / ".codex/config.toml", "# local")
        self.sync()
        self.assertTrue(primary.samefile(self.src / ".agents/skills/demo/SKILL.md"))
        self.assertFalse((self.src / "skills").exists())
        self.assertEqual(original.read_bytes(), previous)
        self.assertIn(
            "allow_implicit_invocation: false", (primary.parent / "agents/openai.yaml").read_text()
        )
        self.assertEqual(foreign.read_text(), "unrelated")
        self.assertEqual(config.read_text(), "# local")
        self.assertFalse(self.sync()["pending"])

    def test_agents_skills_layout(self):
        primary = skill(self.src, layout=".agents/skills", manual=True)
        self.sync()
        self.assertTrue(primary.samefile(self.src / ".claude/skills/demo/SKILL.md"))
        self.assertTrue((primary.parent / "agents/openai.yaml").is_file())
        self.assertFalse(self.sync()["pending"])

    def test_shared_source_and_multiple_targets(self):
        primary = skill(self.src, layout=".claude/skills", manual=True)
        script = put(primary.parent / "scripts/show", "#!/bin/sh\nexit 42\n", 0o751)
        put(primary.parent / "docs/data.bin", b"\x00\x01\xff", 0o600)
        for name in [".env", "credentials", "settings.local.json", ".env.prod", "__pycache__/foo.pyc"]:
            put(primary.parent / name, "private fixture")
        source_role = agent(self.src, layout=".claude/agents")
        before = file_tree(self.src)
        self.sync(self.dest, self.other, source=self.src)
        self.assertEqual(file_tree(self.src), before)
        for root in (self.dest, self.other):
            self.assertEqual((root / "skills/demo/SKILL.md").read_bytes(), primary.read_bytes())
            self.assertEqual((root / "agents/helper.md").read_bytes(), source_role.read_bytes())
            self.assertEqual(stat.S_IMODE((root / "skills/demo/scripts/show").stat().st_mode), 0o751)
            self.assertEqual((root / "skills/demo/docs/data.bin").read_bytes(), b"\0\x01\xff")
            self.assertTrue(all(p.exists() for p in role_paths(root)))
            self.assertTrue((root / "skills/demo/agents/openai.yaml").exists())
            self.assertFalse(
                any(
                    p.read_bytes() == b"private fixture"
                    for p in (root / "skills").rglob("*")
                    if p.is_file()
                )
            )
        script.chmod(0o711)
        primary.write_text(primary.read_text().replace("one", "two"))
        source_role.write_text(source_role.read_text().replace("one", "two"))
        self.sync(self.dest, self.other, source=self.src)
        for root in (self.dest, self.other):
            self.assertEqual(stat.S_IMODE((root / "skills/demo/scripts/show").stat().st_mode), 0o711)
            self.assertTrue(all("two" in p.read_text() for p in role_paths(root)))
            self.assertIn("two", (root / ".agents/skills/demo/SKILL.md").read_text())
        with self.assertRaisesRegex(ValueError, "来源"):
            self.sync(self.dest)

    def test_rename_remove_and_restore(self):
        primary, role = skill(self.src), agent(self.src)
        foreign = put(self.dest / ".pi/agents/custom.md", "personal")
        self.sync(self.dest, source=self.src)
        primary.parent.rename(primary.parent.with_name("new"))
        role.unlink()
        new_role = agent(self.src, name="changed")
        self.sync(self.dest, source=self.src)
        self.assertFalse((self.dest / "skills/demo").exists())
        self.assertTrue((self.dest / ".agents/skills/new/SKILL.md").exists())
        self.assertFalse(any(p.exists() for p in role_paths(self.dest)))
        self.assertTrue(all(p.exists() for p in role_paths(self.dest, "changed")))
        new_role.unlink()
        self.sync(self.dest, source=self.src)
        self.assertFalse((self.dest / MANIFEST).exists())
        self.assertEqual(foreign.read_text(), "personal")
        self.sync(self.dest, undo=True)
        self.assertTrue((self.dest / MANIFEST).exists())
        self.assertTrue(all(p.exists() for p in role_paths(self.dest, "changed")))
        self.assertEqual(foreign.read_text(), "personal")

    def test_manual_policy_round_trip_and_manifest_merge(self):
        primary = skill(self.src, manual=True)
        role = agent(self.src)
        original = b'interface:\n  display_name: "Do stuff" # comment\n'
        path = put(primary.parent / "agents/openai.yaml", original, 0o640)
        manifest = b'{"other": true, "entries": [{"path":"personal","include_only":["abc"]}]}'
        agy = put(self.src / MANIFEST, manifest)
        self.sync()
        self.assertIn(b"# comment", path.read_bytes())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertIn("allow_implicit_invocation: false", path.read_text())
        self.assertEqual(json.loads(agy.read_bytes())["entries"][0]["path"], "personal")
        self.assertTrue(json.loads(agy.read_bytes())["other"])
        self.assertFalse(self.sync()["pending"])
        skill(self.src, manual=False)
        role.unlink()
        self.sync()
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(agy.read_bytes(), manifest)

    def test_republish_never_copies_stale_codex_policy(self):
        skill(self.src, manual=True)
        self.sync()
        self.sync(self.dest, source=self.src)
        policy = self.dest / "skills/demo/agents/openai.yaml"
        self.assertTrue(policy.is_file())
        skill(self.src, manual=False)
        self.sync(self.dest, source=self.src)
        self.assertFalse(policy.exists())
        self.assertTrue((self.src / "skills/demo/agents/openai.yaml").exists())

    def test_rename_manual_skill_then_restore_original_sidecar(self):
        old = skill(self.src, manual=True)
        first = put(old.parent / "agents/openai.yaml", "interface: {display_name: demo}\n")
        original = first.read_bytes()
        self.sync()
        renamed = old.parent.with_name("renamed")
        old.parent.rename(renamed)
        self.sync()
        self.assertFalse(old.parent.exists())
        skill(self.src, name="renamed")
        self.sync()
        self.assertEqual((renamed / "agents/openai.yaml").read_bytes(), original)
        self.assertFalse(old.parent.exists())

    def test_merge_on_external_target_without_overwriting_its_display_name(self):
        skill(self.src, manual=True)
        original = b'interface: {display_name: "local"}\n'
        path = put(self.dest / "skills/demo/agents/openai.yaml", original)
        self.sync(self.dest, source=self.src)
        self.assertIn(b'"local"', path.read_bytes())
        self.assertIn(b"allow_implicit_invocation: false", path.read_bytes())
        skill(self.src)
        self.sync(self.dest, source=self.src)
        self.assertEqual(path.read_bytes(), original)

    def test_undo_user_edits_and_read_only_preview(self):
        skill(self.src)
        agent(self.src)
        baseline = file_tree(self.src)
        self.sync()
        synced = file_tree(self.src)
        self.sync(undo=True, write=False)
        self.assertEqual(file_tree(self.src), synced)
        self.sync(undo=True)
        after = {k: v for k, v in file_tree(self.src).items() if not k.startswith(PRIVATE)}
        self.assertEqual(after, baseline)
        self.assertFalse((self.src / STATE).exists())
        self.sync()
        put(role_paths(self.src)[0], "mine")
        before = file_tree(self.src)
        with self.assertRaisesRegex(ValueError, "修改"):
            self.sync(undo=True)
        self.assertEqual(file_tree(self.src), before)

    def test_unmanaged_and_managed_conflicts_preflight_all_targets(self):
        skill(self.src)
        role = agent(self.src)
        existing = put(self.other / ".codex/agents/helper.toml", "# private")
        before = file_tree(self.other)
        with self.assertRaisesRegex(ValueError, "同名"):
            self.sync(self.dest, self.other, source=self.src)
        self.assertEqual(file_tree(self.dest), {})
        self.assertEqual(file_tree(self.other), before)
        existing.unlink()
        self.sync(self.dest, self.other, source=self.src)
        put(existing, "# user changes")
        role.unlink()
        before = file_tree(self.other)
        with self.assertRaisesRegex(ValueError, "手改"):
            self.sync(self.dest, self.other, source=self.src)
        self.assertEqual(file_tree(self.other), before)
        self.assertTrue(role_paths(self.dest)[1].is_file())

    def test_broken_input_or_source_disappearance_never_prunes(self):
        data = skill(self.src)
        agent(self.src)
        self.sync(self.dest, source=self.src)
        before = file_tree(self.dest)
        data.write_text("---\ndescription: [\n---\n")
        with self.assertRaises(ValueError):
            self.sync(self.dest, source=self.src)
        data.parents[1].rename(self.src / "moved")
        with self.assertRaisesRegex(ValueError, "丢失"):
            self.sync(self.dest, source=self.src)
        self.assertEqual(file_tree(self.dest), before)

    def test_symlinks_and_poisoned_state_cannot_escape(self):
        primary = skill(self.src)
        agent(self.src)
        outside = put(self.other / "keep", "untouched")
        (primary.parent / "link").symlink_to(outside)
        with self.assertRaises(ValueError):
            self.sync(self.dest, source=self.src)
        (primary.parent / "link").unlink()
        for rel in (".codex", "tools", PRIVATE):
            (self.dest / rel).symlink_to(self.other, target_is_directory=True)
            with self.assertRaises(ValueError):
                self.sync(self.dest, source=self.src)
            (self.dest / rel).unlink()
        self.sync(self.dest, source=self.src)
        record = json.loads((self.dest / STATE).read_text())
        record["files"]["../project B/keep"] = {"hash": Blob(b"untouched").digest()}
        (self.dest / STATE).write_text(json.dumps(record))
        with self.assertRaises(ValueError):
            self.sync(self.dest, source=self.src)
        self.assertEqual(outside.read_text(), "untouched")
        self.assertEqual(list(self.other.iterdir()), [outside])

    def test_user_edit_during_manifest_merge_is_preserved(self):
        plan = transaction.Plan(self.src, None)
        self.assertIsNone(plan.original(MANIFEST))
        plan.put(MANIFEST, Blob(b'{"entries":[]}'), merge=True)
        own = put(self.src / MANIFEST, '{"entries":[{"path":"personal"}]}')
        with self.assertRaisesRegex(ValueError, "检查期间"):
            plan.finish(".", {})
        self.assertIn("personal", own.read_text())

    def test_user_edit_between_plan_and_apply_is_preserved(self):
        agent(self.src)
        plan = make_plan(self.src, Library.load(self.src))
        last = put(self.src / plan.changes[-1].rel, "handwritten")
        with self.assertRaisesRegex(ValueError, "同步期间"):
            plan.commit()
        self.assertEqual(last.read_text(), "handwritten")
        self.assertFalse((self.src / STATE).exists())
        self.assertFalse((self.src / PENDING).exists())

    def test_interrupted_write_rolls_back_and_crash_journal_recovers(self):
        agent(self.src)
        skill(self.src)
        initial = file_tree(self.src)
        fail = ".pi/agents/helper.md"

        def broken(root, rel, value):
            if rel == fail:
                raise OSError("simulated disk error")
            replace(root, rel, value)

        with patch.object(transaction, "replace", side_effect=broken):
            with self.assertRaisesRegex(ValueError, "disk error"):
                self.sync()
        self.assertEqual(
            {k: v for k, v in file_tree(self.src).items() if not k.startswith(PRIVATE)}, initial
        )
        self.assertFalse((self.src / PENDING).exists())
        plan = make_plan(self.src, Library.load(self.src))
        journal = {
            "version": 1,
            "before": None,
            "after": "pending",
            "dirs": [],
            "edits": [c.backup() for c in plan.changes],
        }
        replace(self.src, PENDING, transaction.encoded(journal))
        for change in plan.changes[:2]:
            replace(self.src, change.rel, change.after)
        with self.assertRaisesRegex(ValueError, "recover"):
            self.sync()
        self.assertEqual(recover(self.src), 2)
        self.assertIsNone(snapshot(self.src, PENDING))
        self.assertEqual(
            {k: v for k, v in file_tree(self.src).items() if not k.startswith(PRIVATE)}, initial
        )

    def test_init_and_invalid_inputs(self):
        self.assertEqual(self.cli("init", "--dry-run", self.src)[0], 0)
        self.assertEqual(list(self.src.iterdir()), [])
        self.assertEqual(self.cli("sync", self.src)[0], 2)
        self.assertEqual(self.cli("init", self.src)[0], 0)
        self.assertTrue((self.src / "agents").is_dir())
        self.assertTrue((self.src / "skills").is_dir())
        self.assertEqual(self.cli("init", self.src)[0], 0)
        self.assertEqual(self.cli("sync", self.src)[0], 0)
        self.assertEqual(self.cli("check", self.src)[0], 0)
        self.assertEqual(self.cli("check", "/")[0], 2)
        self.assertEqual(self.cli("check", self.dest / "no-such-path")[0], 2)


if __name__ == "__main__":
    unittest.main()
