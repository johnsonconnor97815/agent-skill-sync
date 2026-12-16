"""Exercise release selection, README changes, and archive rendering without network access."""

from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
import re
import hashlib
import zipfile
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts import build_zipapp, release_readme as pins

README = (ROOT / "README.md").read_text()
BASE = "https://github.com/johnsonconnor97815/agent-skill-sync"
CURRENT = re.search(re.escape(BASE) + r"/releases/download/v([^/]+)/agent_skill_sync-", README)[1]
FUTURE = f"{int(CURRENT.split('.')[0]) + 1}.0.0.post2"


def release(version=FUTURE):
    names = sorted(pins.asset_names(version))
    return dict(
        tag_name="v" + version,
        draft=False,
        prerelease=False,
        assets=[
            dict(
                name=name,
                id=i,
                digest="sha256:fixture",
                state="uploaded",
                size=42,
                browser_download_url=f"{BASE}/releases/download/v{version}/{name}",
            )
            for i, name in enumerate(names)
        ],
    )


def metadata(version, path):
    if path == "pyproject.toml":
        return f'[project]\nname = "agent-skill-sync"\nversion = "{version}"\n'
    if path == "agent_skill_sync/__init__.py":
        return f'__version__ = "{version}"\n'
    raise AssertionError(path)


class ReleaseReadmeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "README.md"
        self.path.write_text(README)
        self.enterContext(redirect_stdout(StringIO()))
        self.latest = self.enterContext(patch.object(pins, "latest", return_value=release()))
        self.inspect_wheel = pins.check_published_wheel
        self.file = self.enterContext(patch.object(pins, "check_published_wheel"))
        self.sleep = self.enterContext(patch.object(pins.time, "sleep"))

    def test_real_readme_updates_only_the_five_installation_references(self):
        original = README + f"\nHistory: v{CURRENT} and another-project.git@v{CURRENT}\n"
        updated = pins.render(original, FUTURE)
        self.assertIn(
            f"pipx install '{BASE}/releases/download/v{FUTURE}/agent_skill_sync-{FUTURE}-py3-none-any.whl'",
            updated,
        )
        self.assertIn(f"[v{FUTURE} 单文件程序]", updated)
        for asset in release()["assets"]:
            if asset["name"].endswith((".whl.sha256", ".tar.gz.sha256")):
                continue
            self.assertIn(asset["browser_download_url"], updated)
        self.assertIn(f"`agent-skill-sync-{FUTURE}/`", updated)
        changed = [
            (a, b) for a, b in zip(original.splitlines(), updated.splitlines(), strict=True) if a != b
        ]
        self.assertEqual(len(changed), 3)
        for old, new in changed:
            self.assertEqual(old.replace(CURRENT, FUTURE), new)
        self.assertEqual(pins.render(updated, FUTURE), updated)

    def test_repairs_a_mixed_archive_name_and_url(self):
        updated = pins.render(README, FUTURE)
        mixed = updated.replace(
            f"agent-skill-sync-{FUTURE}.tar.gz", f"agent-skill-sync-{CURRENT}.tar.gz"
        )
        self.assertNotEqual(mixed, updated)
        self.assertEqual(pins.render(mixed, FUTURE), updated)

    def test_order_is_numeric_including_post_releases(self):
        for older, newer in [
            ("0.1.1", "0.1.1.post0"),
            ("0.1.1.post2", "0.1.1.post10"),
            ("0.1.9.post3", "0.1.10"),
            ("9.0.0", "10.0.0"),
        ]:
            self.assertLess(pins.version_key(older), pins.version_key(newer))

    def test_draft_prerelease_or_unexpected_tag_never_changes_the_file(self):
        for override in [
            dict(draft=True),
            dict(prerelease=True),
            dict(tag_name="v1.2.3rc1"),
            dict(tag_name="v1.2.3.dev1"),
            dict(tag_name="main"),
            dict(tag_name="v1.2.3\nextra"),
        ]:
            with self.subTest(override=override), self.assertRaises(ValueError):
                self.latest.return_value = release() | override
                pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), README)
        self.file.assert_not_called()

    def test_older_latest_cannot_downgrade(self):
        newer = pins.render(README, FUTURE)
        self.path.write_text(newer)
        self.latest.return_value = release(CURRENT)
        with self.assertRaisesRegex(ValueError, "downgrade"):
            pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), newer)

    def test_missing_or_duplicate_example_aborts_without_partial_changes(self):
        for text in (README.replace("完整离线包", "changed"), README + README):
            self.path.write_text(text)
            with self.assertRaisesRegex(ValueError, "Expected one"):
                pins.synchronize(self.path, write=True)
            self.assertEqual(self.path.read_text(), text)

    def test_missing_or_invalid_asset_blocks_the_entire_update(self):
        for i in range(6):
            for defect in [dict(state="new"), dict(size=0), dict(browser_download_url="wrong")]:
                with self.subTest(i=i, defect=defect), self.assertRaisesRegex(ValueError, "assets"):
                    data = release()
                    data["assets"][i].update(defect)
                    self.latest.return_value = data
                    pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), README)
        self.file.assert_not_called()

    def test_late_assets_are_rechecked_and_repeat_does_not_write(self):
        self.latest.side_effect = [release() | {"assets": []}, release(), release(), release()]
        self.assertTrue(pins.synchronize(self.path, write=True, attempts=2))
        self.sleep.assert_called_once_with(15)
        self.assertEqual(self.path.read_text(), pins.render(README, FUTURE))
        with patch.object(Path, "write_bytes", side_effect=AssertionError("unnecessary write")):
            self.assertTrue(pins.synchronize(self.path, write=True))

    def test_mismatched_wheel_metadata_runtime_or_digest_fails(self):
        for wrong in ("metadata", "runtime", "digest", None):
            with self.subTest(wrong=wrong):
                blob = BytesIO()
                meta = CURRENT if wrong == "metadata" else FUTURE
                runtime = CURRENT if wrong == "runtime" else FUTURE
                with zipfile.ZipFile(blob, "w") as whl:
                    whl.writestr(
                        f"agent_skill_sync-{FUTURE}.dist-info/METADATA",
                        f"Name: agent-skill-sync\nVersion: {meta}\n",
                    )
                    whl.writestr(
                        "agent_skill_sync/__init__.py",
                        metadata(runtime, "agent_skill_sync/__init__.py"),
                    )
                data = blob.getvalue()
                r = release()
                for asset in r["assets"]:
                    if wrong != "digest":
                        asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
                with patch.object(pins.subprocess, "check_output", return_value=data):
                    if wrong:
                        with self.assertRaises(ValueError):
                            self.inspect_wheel(r, FUTURE)
                    else:
                        self.inspect_wheel(r, FUTURE)

    def test_check_only_follows_the_published_wheel_and_not_the_checkout(self):
        self.assertFalse(pins.synchronize(self.path, write=False))
        self.assertEqual(self.path.read_text(), README)
        self.file.assert_called_once_with(release(), FUTURE)

    def test_release_changes_mid_run(self):
        self.latest.side_effect = [release(), release(CURRENT)]
        with self.assertRaisesRegex(ValueError, "Latest release changed"):
            pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), README)

    def test_replaced_asset_on_same_release_prevents_the_write(self):
        changed = release()
        changed["assets"][0]["digest"] = "sha256:replacement"
        self.latest.side_effect = [release(), changed]
        with self.assertRaisesRegex(ValueError, "Latest release changed"):
            pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), README)

    def test_concurrent_readme_edit_is_not_lost(self):
        def edited():
            self.path.write_text("Concurrent change")
            return release()

        self.latest.side_effect = edited
        with self.assertRaisesRegex(ValueError, "README changed"):
            pins.synchronize(self.path, write=True)
        self.assertEqual(self.path.read_text(), "Concurrent change")

    def test_wrong_runtime_rejected_before_packaging(self):
        root = self.path.parent
        (root / "pyproject.toml").write_text(metadata(FUTURE, "pyproject.toml"))
        (root / "agent_skill_sync").mkdir()
        (root / "agent_skill_sync/__init__.py").write_text(
            metadata(CURRENT, "agent_skill_sync/__init__.py")
        )
        with patch.object(build_zipapp, "ROOT", root), patch.object(build_zipapp, "collect") as collect:
            with self.assertRaisesRegex(ValueError, "does not match"):
                build_zipapp.build()
            collect.assert_not_called()

    def test_older_archive_does_not_downgrade_the_homepage(self):
        newer = pins.render(README, FUTURE)
        self.assertEqual(pins.render(newer, CURRENT, for_archive=True), README)
        with self.assertRaisesRegex(ValueError, "downgrade"):
            pins.render(newer, CURRENT)

    def test_offline_archive_uses_its_own_version_and_preserves_source(self):
        root = self.path.parent
        target = root / "dist/agent-skill-sync.pyz"
        target.parent.mkdir()
        (root / "third_party").mkdir()
        for rel in [
            "LICENSE",
            ".gitignore",
            "sync",
            "third_party/GPL-3.0.txt",
            "dist/agent-skill-sync.pyz",
            "dist/agent-skill-sync.pyz.sha256",
        ]:
            (root / rel).write_text("fixture")
        for version in [FUTURE, "0.2.0.dev0", "0.2.0rc1"]:
            with (
                self.subTest(version=version),
                patch.object(build_zipapp, "ROOT", root),
                patch.object(build_zipapp, "TARGET", target),
            ):
                (root / "pyproject.toml").write_text(metadata(version, "pyproject.toml"))
                build_zipapp.bundle()
                name = f"agent-skill-sync-{version}"
                with tarfile.open(target.parent / (name + ".tar.gz")) as archive:
                    content = archive.extractfile(name + "/README.md").read().decode()
                self.assertEqual(content, pins.render(README, FUTURE) if version == FUTURE else README)
                self.assertEqual(self.path.read_text(), README)
        self.latest.assert_not_called()


if __name__ == "__main__":
    unittest.main()
