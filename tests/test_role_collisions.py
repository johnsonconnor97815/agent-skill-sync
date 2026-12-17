"""Pi namespace checks use real discovery rules, not Markdown filename guesses."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_skill_sync.cli import batch, main
from agent_skill_sync.files import snapshot
from agent_skill_sync.role_collisions import _frontmatter, _identity
from agent_skill_sync.source import Library
from agent_skill_sync.sync import make_plan
from agent_skill_sync.transaction import STATE
from test_sync import agent, file_tree, put


class PiRoleCollisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="agent-sync-role-collisions-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.source = self.base / "source"
        self.target = self.base / "target"
        self.source.mkdir()
        self.target.mkdir()
        agent(self.source, name="report-auditor")

    def handwritten(self, rel, declaration="report-auditor", description="Manual role", root=None):
        return put(
            (root or self.target) / rel,
            f"---\nname: {declaration}\ndescription: {description}\ntools: read,write,bash\n---\nManual role\n",
        )

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([str(arg) for arg in args])
        return code, out.getvalue(), err.getvalue()

    def test_default_recursive_roots_reject_different_filename_before_any_write(self):
        for rel in (
            ".pi/agents/zz-handwritten.md",
            ".pi/agents/team/alias.md",
            ".agents/report-auditor.md",
            ".agents/agents/zz-handwritten.md",
        ):
            with self.subTest(rel=rel):
                manual = self.handwritten(rel)
                before = file_tree(self.target)
                for command in ("check", "sync"):
                    flags = ["--dry-run"] if command == "sync" else []
                    code, _, error = self.cli(
                        command, self.target, "--source", self.source, "--json", *flags
                    )
                    self.assertEqual(code, 2)
                    message = json.loads(error)["error"]
                    self.assertIn("Pi 同名角色 'report-auditor'", message)
                    self.assertIn(rel, message)
                    self.assertIn(".pi/agents/report-auditor.md", message)
                    self.assertEqual(file_tree(self.target), before)
                with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
                    batch([self.target], self.source, write=True)
                self.assertEqual(file_tree(self.target), before)
                manual.unlink()

    def test_native_scalar_forms_and_last_duplicate_key(self):
        for declaration in (
            "'report-auditor'",
            '"report-auditor"',
            ">-\n  report-auditor",
            "\n  report-auditor",
            "other\nname: report-auditor",
        ):
            with self.subTest(declaration=declaration):
                manual = self.handwritten(".pi/agents/other.md", declaration)
                manual.write_bytes(manual.read_bytes().replace(b"\n", b"\r\n"))
                with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
                    make_plan(self.target, Library.load(self.source))

    def test_nonconflicting_manual_files_and_native_alias_fields_coexist(self):
        manual = self.handwritten(".agents/agents/report-auditor.md", "different")
        # Canonical names have priority over local names and aliases in Pi.
        self.handwritten(".pi/agents/aliases.md", "other\naliases: report-auditor")
        self.handwritten(".pi/agents/package.md", "report-auditor\npackage: company")
        self.handwritten(".pi/agents/inline-comment.md", '"report-auditor" # not removed by Pi')
        self.handwritten(".pi/agents/empty-description.md", description="")
        put(self.target / ".pi/agents/notes.md", "# Plain Markdown without frontmatter\n")
        before = {path: value for path, value in file_tree(self.target).items()}
        batch([self.target], self.source, write=True)
        self.assertEqual(manual.read_text().splitlines()[1], "name: different")
        self.assertFalse(batch([self.target], self.source, write=False)[0]["pending"])
        for rel, value in before.items():
            self.assertEqual(file_tree(self.target)[rel], value)

    def test_discovery_prunes_skills_chains_and_nested_projects(self):
        for rel in (
            ".agents/skills/a/SKILL.md",
            ".agents/Skills/b/SKILL.md",
            ".pi/agents/team.chain.md",
            ".pi/agents/.git/a.md",
            ".pi/agents/node_modules/a.md",
            ".pi/agents/.pi/a.md",
            ".pi/agents/sync-backups/a.md",
            ".pi/agents/nested-git/a.md",
            ".pi/agents/nested-pi/a.md",
            ".agents/nested-agents/a.md",
        ):
            self.handwritten(rel)
        put(self.target / ".pi/agents/nested-git/.git", "gitdir: elsewhere\n")
        (self.target / ".pi/agents/nested-pi/.pi").mkdir()
        (self.target / ".agents/nested-agents/.agents").mkdir()
        external = self.base / "external-skills"
        external.mkdir()
        (self.target / ".agents/skills-link").mkdir()
        # The actual skills path may be the tool's own shared skill link.
        (self.target / ".agents/skills/external").symlink_to(external, target_is_directory=True)
        batch([self.target], self.source, write=True)

    def test_post_sync_collision_keeps_state_and_undo_remains_safe(self):
        batch([self.target], self.source, write=True)
        self.handwritten(".pi/agents/zz-handwritten.md")
        before = file_tree(self.target)
        state_before = snapshot(self.target, STATE)
        for write in (False, True):
            with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
                batch([self.target], self.source, write=write)
            self.assertEqual(snapshot(self.target, STATE), state_before)
            self.assertEqual(file_tree(self.target), before)
        batch([self.target], None, write=True, undo=True)
        self.assertTrue((self.target / ".pi/agents/zz-handwritten.md").is_file())
        self.assertFalse((self.target / ".pi/agents/report-auditor.md").exists())
        self.assertIsNone(snapshot(self.target, STATE))

    def test_removing_roles_can_clean_generated_files_despite_manual_collision(self):
        batch([self.target], self.source, write=True)
        self.handwritten(".pi/agents/zz-handwritten.md")
        (self.source / "agents/report-auditor.md").unlink()
        batch([self.target], self.source, write=True)
        self.assertFalse((self.target / ".pi/agents/report-auditor.md").exists())
        self.assertTrue((self.target / ".pi/agents/zz-handwritten.md").is_file())

    def test_generated_package_runtime_name_is_protected(self):
        source = self.source / "agents/report-auditor.md"
        source.write_text(
            source.read_text().replace(
                "description: Test agent", "description: Test agent\nPI:\n  package: company"
            )
        )
        self.handwritten(".agents/other.md", "company.report-auditor")
        before = file_tree(self.target)
        with self.assertRaisesRegex(ValueError, "Pi 同名角色 'company.report-auditor'"):
            batch([self.target], self.source, write=True)
        self.assertEqual(file_tree(self.target), before)

    def test_handwritten_source_local_legacy_layout_is_protected(self):
        source = self.source / "agents/report-auditor.md"
        moved = put(self.source / ".claude/agents/report-auditor.md", source.read_bytes())
        source.unlink()
        source.parent.rmdir()
        self.handwritten(".agents/local-alias.md", root=self.source)
        before = file_tree(self.source)
        with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
            batch([self.source], None, write=True)
        self.assertEqual(file_tree(self.source), before)
        self.assertTrue(moved.is_file())

    def test_added_collision_and_generated_drift_after_plan_are_rechecked(self):
        plan = make_plan(self.target, Library.load(self.source))
        manual = self.handwritten(".pi/agents/late.md")
        before = file_tree(self.target)
        with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
            plan.commit()
        self.assertEqual(file_tree(self.target), before)
        manual.unlink()
        batch([self.target], self.source, write=True)
        plan = make_plan(self.target, Library.load(self.source))
        generated = self.target / ".pi/agents/report-auditor.md"
        generated.write_text(generated.read_text().replace("name: report-auditor", "name: changed"))
        before = file_tree(self.target)
        with self.assertRaisesRegex(ValueError, "检查期间已变化"):
            plan.commit()  # A no-op plan must not report consistency after this drift.
        self.assertEqual(file_tree(self.target), before)

    def test_conflict_in_second_target_prevents_first_target_write(self):
        other = self.base / "second-target"
        other.mkdir()
        self.handwritten(".agents/elsewhere.md", root=other)
        before = file_tree(other)
        with self.assertRaisesRegex(ValueError, "Pi 同名角色"):
            batch([self.target, other], self.source, write=True)
        self.assertEqual(file_tree(self.target), {})
        self.assertEqual(file_tree(other), before)

    def test_links_are_not_followed_or_modified(self):
        outside = self.base / "outside"
        outside.mkdir()
        external = self.handwritten("collision.md", root=outside)
        for rel, target in (
            (".pi/agents/linked.md", external),
            (".agents/external", outside),
            (".pi/agents/directory.chain.md", outside),
        ):
            with self.subTest(rel=rel):
                link = self.target / rel
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target, target_is_directory=target.is_dir())
                before = file_tree(self.target)
                native_snapshot = snapshot
                reads = []

                def checked_snapshot(root, path):
                    reads.append(str(root / path))
                    self.assertFalse(str(root / path).startswith(str(outside)))
                    self.assertNotEqual(path, rel)
                    return native_snapshot(root, path)

                with patch("agent_skill_sync.role_collisions.snapshot", checked_snapshot):
                    with self.assertRaisesRegex(ValueError, "拒绝跟随.*链接"):
                        make_plan(self.target, Library.load(self.source))
                self.assertEqual(file_tree(self.target), before)
                self.assertEqual(external.read_text().splitlines()[1], "name: report-auditor")
                link.unlink()

    def test_custom_scan_configuration_has_explicit_scope_warning(self):
        external = self.base / "unscanned"
        external.mkdir()
        self.handwritten("alias.md", root=external)
        put(
            self.target / ".pi/settings.json",
            json.dumps(
                {"subagents": {"agentScanDirs": [str(external)], "agentExcludeDirs": ["agents"]}}
            ),
        )
        plan = make_plan(self.target, Library.load(self.source))
        self.assertTrue(any("默认项目目录" in w and "未读取扩展路径" in w for w in plan.warnings))
        plan.commit()
        settings = self.target / ".pi/settings.json"
        settings.unlink()
        settings.symlink_to(external / "settings.json")
        plan = make_plan(self.target, Library.load(self.source))
        self.assertTrue(any("未读取链接 .pi/settings.json" in w for w in plan.warnings))

    def test_native_parser_does_not_treat_yaml_anchors_or_bom_as_names(self):
        from agent_skill_sync.files import Blob

        def identity(text):
            return _identity(Blob(text.encode()))

        self.assertEqual(
            identity("---\nname: report-auditor\ndescription: test\n---\nbody"), "report-auditor"
        )
        self.assertEqual(
            identity("---\nx: &role report-auditor\nname: *role\ndescription: test\n---\n"), "*role"
        )
        self.assertIsNone(identity("\ufeff---\nname: report-auditor\ndescription: test\n---\n"))
        self.assertEqual(
            _frontmatter("---\nname: >-\n  report-auditor\ndescription: test\n---\n")["name"],
            "report-auditor",
        )


if __name__ == "__main__":
    unittest.main()
