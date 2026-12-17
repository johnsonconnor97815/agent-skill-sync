import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_skill_sync import transaction
from agent_skill_sync.cli import batch, main
from agent_skill_sync.files import PRIVATE, Blob, pack, replace, snapshot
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


def git(root, *args):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("GIT_")
    }
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.fileMode=true",
            *args,
        ],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )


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
    def test_opencode_source_check_only_covers_real_output_directory(self):
        library = self.src / ".opencode/share"
        agent(library)
        self.sync(self.src, source=library)
        self.assertTrue(all(path.is_file() for path in role_paths(self.src)))
        self.assertFalse((self.src / ".opencode/agents").exists())
        example = (HERE / "examples/agents/reviewer.md").read_bytes()
        put(library / "agents/reviewer.md", example)
        self.sync(self.src, source=library)
        self.assertTrue((self.src / ".opencode/agents/reviewer.md").is_file())
        nested = self.dest / ".opencode/agents/library"
        put(nested / "agents/reviewer.md", example)
        before = file_tree(self.dest)
        with self.assertRaisesRegex(ValueError, r"\.opencode/agents"):
            self.sync(self.dest, source=nested)
        self.assertEqual(file_tree(self.dest), before)

    def test_copied_skill_without_state_does_not_export_local_ignore_rules(self):
        from agent_skill_sync.source import fingerprint

        git(self.src, "init")
        skill(self.src, manual=True)
        batch([self.src], None, write=True, local_ignore=True)
        shutil.copytree(self.src / "skills", self.other / "skills")
        rule = self.other / "skills/demo/agents/.gitignore"
        self.assertTrue(rule.is_file())
        baseline = fingerprint(self.other)
        self.sync(self.dest, source=self.other)
        self.assertFalse((self.dest / "skills/demo/agents/.gitignore").exists())
        self.assertTrue((self.dest / "skills/demo/agents/openai.yaml").is_file())
        rule.unlink()
        self.assertEqual(fingerprint(self.other), baseline)
        rule.write_text("*.cache\n")
        self.assertNotEqual(fingerprint(self.other), baseline)
        self.sync(self.dest, source=self.other)
        self.assertEqual((self.dest / "skills/demo/agents/.gitignore").read_text(), "*.cache\n")

    def test_recover_after_state_commit_does_not_touch_a_later_staged_output(self):
        git(self.src, "init")
        agent(self.src)
        plan = make_plan(self.src, Library.load(self.src), local_ignore=True)
        plan.commit()
        output = ".claude/agents/helper.md"
        git(self.src, "add", "-f", "--", output)
        state_before = snapshot(self.src, STATE)
        index = git(self.src, "ls-files", "--stage").stdout
        journal = {
            "version": 1,
            "before": None,
            "after": state_before.digest(),
            "local_ignore": True,
            "dirs": [],
            "edits": [item.backup() for item in plan.changes],
        }
        put(self.src / PENDING, json.dumps(journal))
        self.assertEqual(recover(self.src), 0)
        self.assertFalse((self.src / PENDING).exists())
        self.assertEqual(snapshot(self.src, STATE), state_before)
        self.assertEqual(git(self.src, "ls-files", "--stage").stdout, index)
        self.assertEqual((self.src / output).read_text(), plan.desired[output].data.decode())

    def test_local_ignore_link_replaced_by_directory_preserves_user_files(self):
        for root, parent_ignore in [(self.src, False), (self.dest, True)]:
            with self.subTest(parent_ignore=parent_ignore):
                git(root, "init")
                skill(root)
                if parent_ignore:
                    put(root / ".gitignore", "/.claude/skills/\n")
                batch([root], None, write=True, local_ignore=True)
                link = root / ".claude/skills"
                original = os.readlink(link)
                link.unlink()
                manual = put(link / "user.txt", "manual\n")
                before = file_tree(root)
                status, _, err = self.cli("sync", "--no-local-ignore", root)
                self.assertEqual(status, 2)
                self.assertIn("--no-local-ignore", err)
                self.assertEqual(before, file_tree(root))
                saved = self.base / ("saved-" + root.name)
                link.rename(saved)
                link.symlink_to(original, target_is_directory=True)
                batch([root], None, write=True, local_ignore=False)
                link.unlink()
                saved.rename(link)
                self.assertEqual(manual.read_text(), "manual\n")
                visible = git(root, "ls-files", "--others", "--exclude-standard").stdout
                self.assertEqual(".claude/skills/user.txt" in visible, not parent_ignore)

    def test_opencode_opt_in_keeps_old_outputs_and_undo(self):
        example = (HERE / "examples/agents/reviewer.md").read_text()
        before = example.split("OPENCODE:", 1)[0] + "---\n" + example.split("\n---\n", 1)[1]
        source = put(self.src / "agents/reviewer.md", before)
        extra = self.src / ".opencode/agents/reviewer.md"
        self.sync()
        self.assertFalse(extra.exists())
        old_files = {p: p.read_bytes() for p in role_paths(self.src, "reviewer")}
        source.write_text(example)
        self.assertEqual(self.cli("check", self.src)[0], 1)
        self.assertFalse(extra.exists())
        self.assertEqual(
            self.sync()["changes"], [{"action": "create", "path": ".opencode/agents/reviewer.md"}]
        )
        self.assertEqual(old_files, {p: p.read_bytes() for p in old_files})
        fm, body = parse_markdown(extra.read_text(), str(extra))
        self.assertEqual(fm["mode"], "subagent")
        self.assertEqual(
            fm["permissions"],
            [
                {"action": "*", "resource": "*", "effect": "deny"},
                {"action": "read", "resource": "docs/*.md", "effect": "allow"},
            ],
        )
        self.assertEqual(body.strip(), example.split("\n---\n", 1)[1].strip())
        self.assertFalse(self.sync()["pending"])
        previous = extra.read_bytes()
        source.write_text(before)
        self.sync()
        self.assertFalse(extra.exists())
        self.sync(undo=True)
        self.assertEqual(extra.read_bytes(), previous)
        extra.write_text("local edit")
        with self.assertRaisesRegex(ValueError, "已手改"):
            self.sync()
        self.assertEqual(extra.read_text(), "local edit")

    def test_opencode_conflict_preserves_all_projects(self):
        put(self.src / "agents/reviewer.md", (HERE / "examples/agents/reviewer.md").read_bytes())
        target = ".opencode/agents/reviewer.md"
        conflict = put(self.other / target, "handwritten")
        with self.assertRaisesRegex(ValueError, "已有同名文件"):
            self.sync(self.dest, self.other, source=self.src)
        self.assertFalse(file_tree(self.dest))
        self.assertEqual(conflict.read_text(), "handwritten")
        conflict.unlink()
        conflict.parent.rmdir()
        conflict.parent.symlink_to(self.dest, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.sync(self.other, source=self.src)
        self.assertFalse(file_tree(self.dest))

    def test_opencode_invalid_or_unsafe_roles_fail_before_write(self):
        sample = (HERE / "examples/agents/reviewer.md").read_text()
        for name, text in (
            ("reviewer", sample.replace("effect: deny", "effect: allow")),
            ("reviewer", sample.replace("action: read", "action: shell")),
            ("reviewer", sample.replace("action: read", 'action: "*"')),
            ("reviewer", sample.replace("effect: allow", "effect: enabled")),
            ("reviewer", sample.replace("permissions:", "permission:")),
            ("reviewer", sample.replace('resource: "docs/*.md"', "other: bad")),
            ("reviewer", sample.replace("OPENCODE:", "OPENCODE:\n  mode: primary")),
            ("build", sample.replace("name: reviewer", "name: build")),
        ):
            with self.subTest(name=name, text=text):
                path = put(self.src / f"agents/{name}.md", text)
                with self.assertRaisesRegex(ValueError, "OPENCODE"):
                    self.sync(self.dest, source=self.src)
                self.assertFalse(file_tree(self.dest))
                path.unlink()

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

    def test_git_fast_forward_refreshes_local_replicas_without_rewriting(self):
        git(self.src, "init")
        agent(self.src, name="reviewer", text="version A")
        self.sync(self.src)
        tracked = [
            "agents/reviewer.md",
            *(str(p.relative_to(self.src)) for p in role_paths(self.src, "reviewer")),
        ]
        git(self.src, "add", "--", *tracked)
        git(self.src, "commit", "-m", "version A")

        work = self.base / "clone"
        git(self.base, "clone", str(self.src), str(work))
        for path in role_paths(work, "reviewer"):
            path.chmod(0o664)
        first = self.sync(work)
        self.assertEqual(first["changes"], [{"action": "create", "path": MANIFEST}])
        self.assertFalse(self.sync(work)["pending"])

        agent(self.src, name="reviewer", text="version B")
        self.sync(self.src)
        git(self.src, "add", "--", *tracked)
        git(self.src, "commit", "-m", "version B")

        git(work, "fetch", "origin")
        git(work, "merge", "--ff-only", "FETCH_HEAD")
        outputs = role_paths(work, "reviewer")
        for path in outputs:
            path.chmod(0o640)
        before_stats = {
            path: (
                path.stat().st_ino,
                path.stat().st_mtime_ns,
                stat.S_IMODE(path.stat().st_mode),
                path.read_bytes(),
            )
            for path in outputs
        }

        self.assertEqual(self.cli("check", work)[0], 1)
        refreshed = self.sync(work)
        self.assertTrue(refreshed["pending"])
        self.assertEqual(refreshed["changes"], [])
        for path in outputs:
            st = path.stat()
            self.assertEqual(
                (st.st_ino, st.st_mtime_ns, stat.S_IMODE(st.st_mode), path.read_bytes()),
                before_stats[path],
            )
            self.assertIn("version B", path.read_text())
        saved = json.loads((work / STATE).read_text())["files"]
        for path in outputs:
            rel = str(path.relative_to(work))
            self.assertNotIn("base", saved[rel])
            self.assertEqual(saved[rel]["hash"], snapshot(work, rel).digest())

        self.assertFalse(self.sync(work)["pending"])
        self.assertEqual(self.cli("check", work)[0], 0)

        agent(work, name="reviewer", text="version C")
        updated = self.sync(work)
        self.assertEqual(len(updated["changes"]), 4)
        for path in outputs:
            self.assertIn("version C", path.read_text())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)

    def test_fast_forward_guard_keeps_blocking_conflicts(self):
        # Prepare version A and version B rendered outputs in isolated reference dirs.
        ref_a = self.base / "ref-a"
        ref_b = self.base / "ref-b"
        ref_a.mkdir()
        ref_b.mkdir()
        agent(ref_a, name="reviewer", text="version A")
        self.sync(ref_a)
        agent(ref_b, name="reviewer", text="version B")
        self.sync(ref_b)

        def make_local_synced(name):
            root = self.base / name
            shutil.copytree(ref_a, root, symlinks=True, ignore=shutil.ignore_patterns(PRIVATE))
            self.sync(root)
            return root

        def apply_b(root):
            shutil.copyfile(ref_b / "agents/reviewer.md", root / "agents/reviewer.md")
            for src_path, dst_path in zip(role_paths(ref_b, "reviewer"), role_paths(root, "reviewer")):
                shutil.copyfile(src_path, dst_path)
                dst_path.chmod(0o644)

        # 1. User edit on one generated output must still fail and leave project untouched.
        edited = make_local_synced("case-edit")
        apply_b(edited)
        codex = edited / ".codex/agents/reviewer.toml"
        codex.write_text(codex.read_text() + "# user tweak\n")
        before = file_tree(edited)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(edited)
        self.assertEqual(file_tree(edited), before)

        # 2. Symlink pointing to byte-identical B output must still fail.
        linked = make_local_synced("case-link")
        apply_b(linked)
        pi_role = linked / ".pi/agents/reviewer.md"
        target_copy = put(self.base / "identical-pi.md", pi_role.read_bytes())
        pi_role.unlink()
        pi_role.symlink_to(target_copy)
        before = file_tree(linked)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(linked)
        self.assertTrue(pi_role.is_symlink())
        self.assertEqual(file_tree(linked), before)

        # 3. Executable bit change on byte-identical B output must still fail.
        for mode in (0o755, 0o744):
            exec_bit = make_local_synced(f"case-exec-{mode:o}")
            apply_b(exec_bit)
            agy_role = exec_bit / "tools/agy-roles/reviewer.md"
            agy_role.chmod(mode)
            before = file_tree(exec_bit)
            with self.assertRaisesRegex(ValueError, "同步后已手改"):
                self.sync(exec_bit)
            self.assertEqual(stat.S_IMODE(agy_role.stat().st_mode), mode)
            self.assertEqual(file_tree(exec_bit), before)

        # 4. External source (--source) must never fast-forward claim modified outputs.
        ext_src = self.base / "ext-src"
        ext_dest = self.base / "ext-dest"
        ext_src.mkdir()
        ext_dest.mkdir()
        agent(ext_src, name="reviewer", text="version A")
        self.sync(ext_dest, source=ext_src)
        agent(ext_src, name="reviewer", text="version B")
        apply_b(ext_dest)
        before = file_tree(ext_dest)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(ext_dest, source=ext_src)
        self.assertEqual(file_tree(ext_dest), before)

        # 5. Non-replica manifest: both mode-only change and handwritten edit must fail.
        manifest_mode = self.base / "case-manifest-mode"
        manifest_mode.mkdir()
        agent(manifest_mode, name="reviewer", text="version A")
        self.sync(manifest_mode)
        (manifest_mode / MANIFEST).chmod(0o664)
        before = file_tree(manifest_mode)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(manifest_mode)
        self.assertEqual(file_tree(manifest_mode), before)

        manifest_base = self.base / "case-manifest-base"
        manifest_base.mkdir()
        agent(manifest_base, name="reviewer", text="version A")
        put(manifest_base / MANIFEST, '{"entries":[{"path":"personal"}]}\n')
        self.sync(manifest_base)
        put(manifest_base / MANIFEST, '{"entries":[{"path":"personal"},{"path":"extra"}]}\n')
        before = file_tree(manifest_base)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(manifest_base)
        self.assertEqual(file_tree(manifest_base), before)

        # 6. Handwritten base in state stays protected even for byte-identical local replicas.
        with_base = self.base / "case-handwritten-base"
        with_base.mkdir()
        rel = ".claude/agents/reviewer.md"
        rendered_b = (ref_b / rel).read_bytes()
        put(with_base / rel, rendered_b, 0o644)
        previous = {
            "version": 1,
            "source": ".",
            "layout": {"agents": "agents"},
            "files": {
                rel: {
                    "hash": Blob(b"older generated content", 0o644).digest(),
                    "base": pack(Blob(b"handwritten original\n", 0o644)),
                }
            },
        }
        plan = transaction.Plan(with_base, previous)
        plan.put(rel, Blob(rendered_b, 0o644), replica=True)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            plan.finish(".", {"agents": "agents"})

        # 7. Previous non-local source in state must stay protected even if finish() receives '.'.
        prev_ext = {
            "version": 1,
            "source": str(ext_src),
            "layout": {"agents": "agents"},
            "files": {rel: {"hash": Blob(b"older generated content", 0o644).digest()}},
        }
        plan_ext = transaction.Plan(with_base, prev_ext)
        plan_ext.put(rel, Blob(rendered_b, 0o644), replica=True)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            plan_ext.finish(".", {"agents": "agents"})

        # 8. Deleted source with modified generated output must still block pruning.
        pruned = make_local_synced("case-deleted-source")
        (pruned / "agents/reviewer.md").unlink()
        edited_out = pruned / ".claude/agents/reviewer.md"
        edited_out.write_text(edited_out.read_text() + "# keep me\n")
        before = file_tree(pruned)
        with self.assertRaisesRegex(ValueError, "同步后已手改"):
            self.sync(pruned)
        self.assertEqual(file_tree(pruned), before)


if __name__ == "__main__":
    unittest.main()
