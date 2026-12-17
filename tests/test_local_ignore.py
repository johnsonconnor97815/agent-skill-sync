import json
import os
from unittest.mock import patch

from agent_skill_sync import transaction
from agent_skill_sync.cli import batch
from agent_skill_sync.files import replace, snapshot
from agent_skill_sync.local_ignore import TAG
from agent_skill_sync.source import Library
from agent_skill_sync.sync import make_plan
from agent_skill_sync.transaction import MANIFEST, PENDING, STATE, recover
from test_sync import Projects, agent, file_tree, git, put, role_paths, skill


class LocalIgnoreTests(Projects):
    def repository(self, root=None, *, legacy=False):
        root = root or self.src
        git(root, "init")
        skill(root, manual=True, layout=".claude/skills" if legacy else "skills")
        agent(root)
        put(root / "tracked.txt", "base\n")
        put(root / ".gitignore", "/unrelated-cache\n")
        git(root, "add", ".")
        git(root, "commit", "-m", "sources")
        return root

    def status(self, root):
        return git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout

    def local(self, root=None, enabled=True, source=None):
        return batch([root or self.src], source, write=True, local_ignore=enabled)[0]

    def test_git_status_index_and_exact_rules_remain_local(self):
        root = self.repository()
        put(root / "tracked.txt", "dirty\n")
        put(root / "staged.txt", "staged\n")
        git(root, "add", "staged.txt")
        put(root / ".claude/agents/handwritten.md", "mine")
        put(root / "untracked.txt", "mine")
        status = self.status(root)
        index = git(root, "ls-files", "--stage", "-z").stdout
        exclude = (root / ".git/info/exclude").read_bytes()
        root_rules = (root / ".gitignore").read_bytes()
        result = self.local()
        self.assertTrue(result["pending"])
        self.assertEqual(status, self.status(root))
        self.assertEqual(index, git(root, "ls-files", "--stage", "-z").stdout)
        self.assertEqual(exclude, (root / ".git/info/exclude").read_bytes())
        self.assertEqual(root_rules, (root / ".gitignore").read_bytes())
        self.assertEqual(
            (root / ".claude/agents/.gitignore").read_bytes(), TAG + b"/.gitignore\n/helper.md\n"
        )
        self.assertEqual(
            (root / ".agents/.gitignore").read_bytes(), TAG + b"/.gitignore\n/agents.json\n/skills\n"
        )
        self.assertTrue((root / ".claude/skills").is_symlink())
        self.assertFalse((root / ".opencode").exists())
        put(root / ".claude/agents/helper.md.bak", "visible")
        self.assertIn("helper.md.bak", self.status(root))
        self.assertIn("handwritten.md", self.status(root))
        self.assertIn(
            ".claude/agents/.gitignore:3:/helper.md",
            git(root, "check-ignore", "-v", ".claude/agents/helper.md").stdout,
        )

    def test_cli_check_0_1_2_and_old_command_retains_choice(self):
        root = self.repository()
        before = file_tree(root)
        self.assertEqual(self.cli("check", "--local-ignore", root)[0], 1)
        self.assertEqual(before, file_tree(root))
        self.assertEqual(self.cli("sync", "--local-ignore", "--dry-run", root)[0], 0)
        self.assertEqual(before, file_tree(root))
        self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 0)
        self.assertEqual(self.cli("check", root)[0], 0)
        self.assertEqual(self.cli("check", "--local-ignore", root)[0], 0)
        synced = file_tree(root)
        self.assertEqual(self.cli("sync", root)[0], 0)
        self.assertEqual(synced, file_tree(root))
        self.assertTrue(json.loads((root / STATE).read_text())["local_ignore"])
        put(root / ".codex/agents/.gitignore", "# manual edit\n")
        before = file_tree(root)
        self.assertEqual(self.cli("check", root)[0], 2)
        self.assertEqual(self.cli("sync", root)[0], 2)
        self.assertEqual(before, file_tree(root))

    def test_reject_non_git_and_subdirectory_without_writes(self):
        agent(self.dest)
        self.assertEqual(self.cli("sync", "--local-ignore", self.dest)[0], 2)
        self.assertFalse((self.dest / STATE).exists())
        root = self.repository()
        nested = root / "nested"
        nested.mkdir()
        agent(nested)
        before = file_tree(root)
        self.assertEqual(self.cli("check", "--local-ignore", nested)[0], 2)
        self.assertEqual(self.cli("sync", "--local-ignore", nested)[0], 2)
        self.assertEqual(before, file_tree(root))

    def test_linked_worktrees_do_not_share_ignore_rules(self):
        root = self.repository()
        linked = self.base / "linked"
        git(root, "worktree", "add", "-b", "linked", str(linked))
        exclude = (root / ".git/info/exclude").read_bytes()
        sibling_before = file_tree(linked)
        sibling_status = self.status(linked)
        self.local()
        self.assertEqual(sibling_before, file_tree(linked))
        self.assertEqual(sibling_status, self.status(linked))
        handwritten = put(linked / ".claude/agents/helper.md", "handwritten")
        self.assertIn(".claude/agents/helper.md", self.status(linked))
        self.assertEqual(handwritten.read_text(), "handwritten")
        self.assertEqual(self.cli("sync", "--local-ignore", linked)[0], 2)
        handwritten.unlink()
        self.local(linked)
        self.assertEqual("", self.status(linked))
        self.assertEqual("", self.status(root))
        self.assertEqual(exclude, (root / ".git/info/exclude").read_bytes())

    def test_old_managed_links_upgrade_without_source_or_target_changes(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                root = self.base / f"upgrade-{legacy}"
                root.mkdir()
                self.repository(root, legacy=legacy)
                self.sync(root)
                links = [
                    root / rel
                    for rel in (".claude/skills", ".agents/skills")
                    if (root / rel).is_symlink()
                ]
                stats = {p: (p.lstat().st_ino, os.readlink(p)) for p in links}
                self.local(root)
                self.assertEqual(stats, {p: (p.lstat().st_ino, os.readlink(p)) for p in links})
                self.assertEqual("", self.status(root))
                self.assertFalse(self.sync(root)["pending"])

    def test_unmanaged_files_and_ignores_are_never_claimed_even_if_identical(self):
        root = self.repository()
        reference = self.base / "reference"
        reference.mkdir()
        agent(reference)
        self.sync(reference)
        cases = [
            (MANIFEST, b'{"entries":[{"path":"tools/agy-roles"}]}'),
            (".claude/agents/helper.md", (reference / ".claude/agents/helper.md").read_bytes()),
            (".agents/.gitignore", TAG + b"/.gitignore\n/agents.json\n/skills\n"),
            ("skills/demo/agents/openai.yaml", b"policy: {allow_implicit_invocation: false}\n"),
        ]
        for rel, value in cases:
            with self.subTest(rel=rel):
                path = put(root / rel, value)
                before = file_tree(root)
                self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
                self.assertEqual(before, file_tree(root))
                path.unlink()
        (root / ".claude/skills").symlink_to("../skills")
        before = file_tree(root)
        self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
        self.assertEqual(before, file_tree(root))

    def test_merged_manual_manifest_cannot_be_hidden_when_enabling(self):
        root = self.repository()
        put(root / MANIFEST, '{"entries":[{"path":"personal"}]}')
        self.sync(root)
        before = file_tree(root)
        self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
        self.assertEqual(before, file_tree(root))

    def test_tracked_staged_and_staged_deleted_outputs_are_protected(self):
        for index, mode in enumerate(("committed", "staged", "deleted")):
            root = self.base / ("repo-" + str(index))
            root.mkdir()
            self.repository(root)
            self.sync(root)
            target = ".codex/agents/helper.toml"
            git(root, "add", "--", target)
            if mode != "staged":
                git(root, "commit", "-m", "generated")
            if mode == "deleted":
                git(root, "rm", "--", target)
            before, status = file_tree(root), self.status(root)
            self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
            self.assertEqual(before, file_tree(root))
            self.assertEqual(status, self.status(root))

    def test_new_staging_after_enable_or_plan_is_rejected_before_writes(self):
        root = self.repository()
        self.local()
        agent(root, text="two")
        plan = make_plan(root, Library.load(root))
        git(root, "add", "-f", ".claude/agents/helper.md")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "暂存"):
            plan.commit()
        self.assertEqual(before, file_tree(root))
        self.assertEqual(self.cli("sync", root)[0], 2)
        self.assertEqual(self.cli("undo", root)[0], 2)

    def test_nested_repositories_and_gitfiles_block_local_ignores(self):
        for root, subdir in [
            (self.src, ".claude"),
            (self.dest, "tools/agy-roles"),
            (self.other, ".agent-skill-sync"),
        ]:
            with self.subTest(subdir=subdir):
                self.repository(root)
                nested = root / subdir
                if root == self.src:
                    git(root, "init", subdir)
                else:
                    put(nested / ".git", "gitdir: ../missing\n")
                before = file_tree(root)
                with self.assertRaisesRegex(ValueError, "嵌套"):
                    self.local(root)
                self.assertEqual(file_tree(root), before)

    def test_gitlinks_in_index_or_head_without_checkout_are_protected(self):
        for mode, root in [("staged", self.src), ("committed", self.dest), ("removed", self.other)]:
            with self.subTest(mode=mode):
                self.repository(root)
                oid = git(root, "rev-parse", "HEAD").stdout.strip()
                git(root, "update-index", "--add", "--cacheinfo", f"160000,{oid},.claude")
                if mode != "staged":
                    git(root, "commit", "-m", "Record a submodule")
                if mode == "removed":
                    git(root, "update-index", "--force-remove", ".claude")
                self.assertFalse((root / ".claude").exists())
                before = file_tree(root)
                with self.assertRaisesRegex(ValueError, r"\.claude.*跟踪"):
                    self.local(root)
                self.assertEqual(file_tree(root), before)

    def test_tracked_siblings_are_allowed_but_late_nested_repo_blocks_writes(self):
        root = self.repository()
        sibling = put(root / ".claude/agents/user.md", "manual")
        git(root, "add", "--", ".claude")
        git(root, "commit", "-m", "Manual role")
        plan = make_plan(root, Library.load(root), local_ignore=True)
        git(root, "init", "tools")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "嵌套"):
            plan.commit()
        self.assertEqual(file_tree(root), before)
        (root / "tools").rename(self.base / "nested")
        self.local(root)
        self.assertEqual(sibling.read_text(), "manual")
        self.assertEqual(self.status(root), "")
        git(root, "init", ".claude")
        before = file_tree(root)
        self.assertEqual(self.cli("undo", root)[0], 2)
        self.assertEqual(file_tree(root), before)

    def test_nested_repository_blocks_recovery_before_rollback(self):
        root = self.repository()
        plan = make_plan(root, Library.load(root), local_ignore=True)
        edit = next(c for c in plan.changes if c.rel == ".pi/agents/helper.md")
        replace(root, ".agent-skill-sync/.gitignore", transaction.Blob(b"*\n"))
        journal = {
            "version": 1,
            "before": None,
            "after": "pending",
            "dirs": [],
            "local_ignore": True,
            "edits": [edit.backup()],
        }
        replace(root, PENDING, transaction.encoded(journal))
        replace(root, edit.rel, edit.after)
        git(root, "init", ".pi")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "嵌套"):
            recover(root)
        self.assertEqual(file_tree(root), before)

    def test_ignorecase_cannot_hide_handwritten_files_and_allows_disabling(self):
        root = self.repository()
        manual = put(root / ".claude/agents/Helper.md", "keep me")
        plan = make_plan(root, Library.load(root), local_ignore=True)
        git(root, "config", "core.ignoreCase", "true")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "core.ignoreCase"):
            plan.commit()
        self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
        self.assertEqual(file_tree(root), before)
        self.assertIn("Helper.md", self.status(root))
        git(root, "config", "core.ignoreCase", "false")
        self.local(root)
        self.assertIn("Helper.md", self.status(root))
        git(root, "config", "core.ignoreCase", "true")
        self.assertEqual(self.cli("check", root)[0], 2)
        self.assertEqual(self.cli("sync", "--no-local-ignore", root)[0], 0)
        self.assertIn("Helper.md", self.status(root))
        self.assertEqual(manual.read_text(), "keep me")
        self.assertEqual(self.cli("undo", root)[0], 2)
        self.assertFalse((manual.parent / ".gitignore").exists())

    def test_nested_bare_repository_is_not_an_output_directory(self):
        root = self.repository()
        git(root, "init", "--bare", ".claude")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "嵌套"):
            self.local(root)
        self.assertEqual(file_tree(root), before)

    def test_undo_and_late_edits_cannot_hide_handwritten_output(self):
        root = self.repository()
        self.local()
        self.local(enabled=False)
        plan = transaction.undo_plan(root)
        manual = put(root / ".claude/agents/helper.md", "manual")
        before = file_tree(root)
        self.assertEqual(self.cli("undo", "--dry-run", root)[0], 2)
        self.assertEqual(self.cli("undo", root)[0], 2)
        with self.assertRaisesRegex(ValueError, "helper.md"):
            plan.commit()
        self.assertEqual(file_tree(root), before)
        self.assertIn(".claude/agents/helper.md", self.status(root))
        self.assertEqual(manual.read_text(), "manual")

    def interrupted_disable(self, root):
        self.local(root)
        plan = make_plan(root, Library.load(root), local_ignore=False)
        journal = {
            "version": 1,
            "before": snapshot(root, STATE).digest(),
            "after": transaction.encoded(plan.after).digest(),
            "dirs": [],
            "local_ignore": True,
            "edits": [change.backup() for change in plan.changes],
        }
        replace(root, PENDING, transaction.encoded(journal))
        return plan.changes

    def test_recovery_checks_unchanged_outputs_before_restoring_ignore_rules(self):
        root = self.repository()
        for change in self.interrupted_disable(root):
            replace(root, change.rel, change.after)
        role = root / ".claude/agents/helper.md"
        saved = role.read_bytes()
        role.write_text("manual")
        before = file_tree(root)
        with self.assertRaisesRegex(ValueError, "helper.md"):
            recover(root)
        self.assertEqual(file_tree(root), before)
        self.assertIn(".claude/agents/helper.md", self.status(root))
        role.write_bytes(saved)
        self.assertGreater(recover(root), 0)
        self.assertEqual(self.status(root), "")

    def test_recovery_before_first_edit_allows_disabling_after_case_change(self):
        root = self.repository()
        self.interrupted_disable(root)
        git(root, "config", "core.ignoreCase", "true")
        self.assertEqual(recover(root), 0)
        self.assertFalse((root / PENDING).exists())
        self.assertEqual(self.cli("sync", "--no-local-ignore", root)[0], 0)

    def test_identical_handwritten_manifest_stays_unmanaged(self):
        root = self.repository()
        doc = {"entries": [{"path": "tools/agy-roles"}]}
        manifest = put(root / MANIFEST, json.dumps(doc))
        self.sync(root)
        self.assertNotIn(MANIFEST, json.loads((root / STATE).read_text())["files"])
        doc["entries"].append({"path": "personal"})
        manifest.write_text(json.dumps(doc))
        self.assertEqual(self.cli("check", root)[0], 0)
        self.assertEqual(self.cli("sync", "--local-ignore", root)[0], 2)
        self.assertEqual(manifest.read_text(), json.dumps(doc))

    def test_recovery_rechecks_rule_after_git_checks(self):
        from agent_skill_sync.local_ignore import guard

        root = self.repository()
        changes = self.interrupted_disable(root)
        for change in changes:
            replace(root, change.rel, change.after)
        rule = root / changes[-1].rel
        self.assertEqual(rule.name, ".gitignore")

        def late_edit(*args, **kwargs):
            guard(*args, **kwargs)
            put(rule, "/manual\n")

        with patch("agent_skill_sync.local_ignore.guard", side_effect=late_edit):
            with self.assertRaisesRegex(ValueError, "已变化"):
                recover(root)
        self.assertEqual(rule.read_text(), "/manual\n")
        self.assertTrue((root / PENDING).exists())
        rule.unlink()
        self.assertGreater(recover(root), 0)
        self.assertEqual(self.status(root), "")

    def test_ignore_disable_remove_and_undo_only_touch_owned_rules(self):
        root = self.repository()
        self.local()
        user = put(root / ".pi/agents/custom.md", "personal")
        original = (root / ".gitignore").read_bytes()
        self.assertEqual(self.cli("check", "--no-local-ignore", root)[0], 1)
        self.assertEqual(self.cli("sync", "--no-local-ignore", root)[0], 0)
        self.assertTrue(all(p.exists() for p in role_paths(root)))
        self.assertFalse((root / ".pi/agents/.gitignore").exists())
        self.assertEqual(user.read_text(), "personal")
        self.assertEqual(original, (root / ".gitignore").read_bytes())
        self.assertEqual(self.cli("undo", root)[0], 0)
        self.assertTrue((root / ".pi/agents/.gitignore").exists())
        self.assertEqual(self.cli("check", root)[0], 0)
        (root / "agents/helper.md").unlink()
        self.assertEqual(self.cli("sync", root)[0], 0)
        self.assertFalse((root / ".pi/agents/.gitignore").exists())
        self.assertFalse((root / MANIFEST).exists())
        self.assertEqual(user.read_text(), "personal")
        self.assertEqual(self.cli("undo", root)[0], 0)
        self.assertTrue((root / MANIFEST).exists())

    def test_initial_undo_and_manual_ignore_changes_are_preserved(self):
        root = self.repository()
        baseline = self.status(root)
        self.local()
        self.assertEqual(self.cli("undo", root)[0], 0)
        self.assertEqual(baseline, self.status(root))
        self.assertFalse((root / ".claude").exists())
        self.assertFalse((root / STATE).exists())
        self.local()
        owned = root / ".pi/agents/.gitignore"
        original = owned.read_bytes()
        for change in ("content", "mode", "deleted"):
            with self.subTest(change=change):
                if change == "content":
                    owned.write_bytes(original + b"/private\n")
                elif change == "mode":
                    owned.chmod(0o755)
                else:
                    owned.unlink()
                before = file_tree(root)
                for args in (("sync",), ("check",), ("sync", "--no-local-ignore"), ("undo",)):
                    self.assertEqual(self.cli(*args, root)[0], 2)
                    self.assertEqual(before, file_tree(root))
                owned.write_bytes(original)
                owned.chmod(0o644)

    def test_recovery_and_rollback_include_ignore_files(self):
        root = self.repository()
        before = self.status(root)
        plan = make_plan(root, Library.load(root), local_ignore=True)
        fail = ".pi/agents/helper.md"

        def broken(root, rel, value):
            if rel == fail:
                raise OSError("simulated disk error")
            replace(root, rel, value)

        with patch.object(transaction, "replace", side_effect=broken):
            with self.assertRaisesRegex(OSError, "disk error"):
                plan.commit()
        self.assertEqual(before, self.status(root))
        self.assertFalse((root / ".claude").exists())
        journal = {
            "version": 1,
            "before": None,
            "after": "pending",
            "dirs": [],
            "local_ignore": True,
            "edits": [c.backup() for c in plan.changes],
        }
        replace(root, PENDING, transaction.encoded(journal))
        for change in plan.changes[:4]:
            replace(root, change.rel, change.after)
        self.assertEqual(recover(root), 4)
        self.assertEqual(before, self.status(root))
        self.assertIsNone(snapshot(root, PENDING))

    def test_generated_ignores_are_not_distributed_as_skill_sources(self):
        self.repository()
        self.local()
        self.assertNotIn("demo/agents/.gitignore", Library.load(self.src).files)
        self.sync(self.dest, source=self.src)
        self.assertFalse((self.dest / "skills/demo/agents/.gitignore").exists())
        git(self.other, "init")
        before = self.status(self.other)
        self.local(self.other, source=self.src)
        self.assertEqual(before, self.status(self.other))
        self.assertFalse(batch([self.other], self.src, write=False)[0]["pending"])

    def test_gitignore_patterns_escape_arbitrary_skill_attachment_names(self):
        root = self.repository()
        for name in ("[draft].txt", "notes*.txt", "trailing ", "#comment", "!literal"):
            put(root / "skills/demo/references" / name, "fixture")
        git(root, "add", "skills")
        git(root, "commit", "-m", "attachments")
        git(self.dest, "init")
        self.local(self.dest, source=root)
        self.assertEqual("", self.status(self.dest))
        put(self.dest / "skills/demo/references/draft.txt", "must stay visible")
        self.assertIn("draft.txt", self.status(self.dest))

    def test_changed_output_blocks_all_writes_even_if_it_matches_new_render(self):
        root = self.repository()
        self.local()
        agent(root, text="two")
        rendered = Library.load(root).rendered[".claude/agents/helper.md"]
        rendered = b"---\n# Managed by agent-skill-sync\n" + rendered[4:]
        put(root / ".claude/agents/helper.md", rendered)
        before = file_tree(root)
        self.assertEqual(self.cli("sync", root)[0], 2)
        self.assertEqual(self.cli("sync", "--no-local-ignore", root)[0], 2)
        self.assertEqual(before, file_tree(root))

    def test_existing_skill_entry_directories_get_only_per_skill_link_rules(self):
        root = self.repository()
        original = put(root / ".claude/skills/personal/SKILL.md", "personal")
        before = self.status(root)
        self.local()
        self.assertEqual(original.read_text(), "personal")
        self.assertTrue((root / ".claude/skills/demo").is_symlink())
        self.assertEqual(
            (root / ".claude/skills/.gitignore").read_bytes(), TAG + b"/.gitignore\n/demo\n"
        )
        self.assertEqual(before, self.status(root))
        self.assertEqual(self.cli("check", root)[0], 0)

    def test_empty_project_remembers_opt_in_for_later_outputs(self):
        root = self.src
        git(root, "init")
        (root / "agents").mkdir()
        self.local()
        self.assertTrue(json.loads((root / STATE).read_text())["local_ignore"])
        self.assertEqual("", self.status(root))
        agent(root)
        before = self.status(root)
        self.assertEqual(self.cli("sync", root)[0], 0)
        self.assertEqual(before, self.status(root))
        self.assertEqual(self.cli("check", root)[0], 0)

    def test_tracked_literal_glob_name_and_ignored_private_state_are_protected(self):
        self.repository()
        put(self.src / "skills/demo/references/[draft].txt", "fixture")
        git(self.dest, "init")
        self.local(self.dest, source=self.src)
        target = "skills/demo/references/[draft].txt"
        git(self.dest, "add", "-f", "--", target)
        before = file_tree(self.dest)
        self.assertEqual(self.cli("check", "--source", self.src, self.dest)[0], 2)
        self.assertEqual(before, file_tree(self.dest))
        git(self.dest, "rm", "--cached", "--", target)
        git(self.dest, "add", "-f", "--", STATE)
        before = file_tree(self.dest)
        self.assertEqual(self.cli("sync", "--source", self.src, self.dest)[0], 2)
        self.assertEqual(before, file_tree(self.dest))


if __name__ == "__main__":
    import unittest

    unittest.main()
