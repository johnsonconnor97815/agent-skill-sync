"""Exercise the release pipeline without network access or GitHub credentials."""

from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from scripts import tag_release as release

pins = release.pins
TAG = "v1.2.3.post4"
VERSION = TAG[1:]
COMMIT = "a" * 40


def archive(files, mode="w"):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as tar:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            tar.addfile(item, io.BytesIO(content))
    return data.getvalue()


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return data.getvalue()


def add_checksum(directory, name):
    digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()
    (directory / (name + ".sha256")).write_text(f"{digest}  {name}\n")


class BuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.enterContext(redirect_stdout(io.StringIO()))
        self.source = {
            "pyproject.toml": b'[project]\nname = "agent-skill-sync"\nversion = "5.0.0.dev3"\n',
            release.INIT: b"__version__ = '5.0.0.dev3'\n",
            "README.md": (ROOT / "README.md").read_bytes(),
        }

    def test_invalid_tag_fails_before_export(self):
        for tag in ("main", "v1.02.3", "v1.2.3rc1", "v1.2.3.post", "v1.2.3\n", "1.2.3", "v1.2.3/foo"):
            with self.subTest(tag=tag), patch.object(release.subprocess, "check_output") as git:
                with self.assertRaises(ValueError):
                    release.prepare(tag, self.directory / "src")
                git.assert_not_called()

    def test_prepare_sets_both_versions_and_pins_without_reusing_a_directory(self):
        target = self.directory / "src"
        with patch.object(release.subprocess, "check_output", return_value=archive(self.source)):
            release.prepare(TAG, target)
            with self.assertRaises(FileExistsError):
                release.prepare(TAG, target)
        self.assertIn(f'version = "{VERSION}"', (target / "pyproject.toml").read_text())
        self.assertEqual((target / release.INIT).read_text(), f'__version__ = "{VERSION}"\n')
        self.assertIn(pins.PINS[0].format(version=VERSION), (target / "README.md").read_text())

    def test_prepare_rejects_ambiguous_versions(self):
        self.source["pyproject.toml"] += b'version = "1.2.3"\n'
        with patch.object(release.subprocess, "check_output", return_value=archive(self.source)):
            with self.assertRaisesRegex(ValueError, "Expected one version"):
                release.prepare(TAG, self.directory / "src")

    def make_files(self, *, offline_program=None):
        target = self.directory
        init = f'__version__ = "{VERSION}"\n'.encode()
        wheel = pins.WHEEL.format(version=VERSION)
        root = pins.ARCHIVE.format(version=VERSION)
        meta = f"Name: agent-skill-sync\nVersion: {VERSION}\n"
        (target / wheel).write_bytes(
            zipped(
                {
                    release.INIT: init,
                    f"agent_skill_sync-{VERSION}.dist-info/METADATA": meta,
                }
            )
        )
        program = zipped({release.INIT: init})
        (target / pins.PROGRAM).write_bytes(program)
        add_checksum(target, pins.PROGRAM)
        readme = pins.render(self.source["README.md"].decode(), VERSION, for_archive=True)
        bundle = {
            f"{root}/pyproject.toml": self.source["pyproject.toml"].replace(
                b"5.0.0.dev3", VERSION.encode()
            ),
            f"{root}/{release.INIT}": init,
            f"{root}/README.md": readme.encode(),
            f"{root}/dist/{pins.PROGRAM}": offline_program or program,
            f"{root}/dist/{pins.PROGRAM}.sha256": (target / (pins.PROGRAM + ".sha256")).read_bytes(),
        }
        (target / (root + ".tar.gz")).write_bytes(archive(bundle, "w:gz"))
        add_checksum(target, wheel)
        add_checksum(target, root + ".tar.gz")

    def test_checks_six_assets_and_rejects_tampering_before_contacting_github(self):
        self.make_files()
        self.assertEqual(set(release.verify(TAG, self.directory)), pins.asset_names(VERSION))
        (self.directory / pins.PROGRAM).write_bytes(b"modified")
        with patch.object(release, "gh") as gh, self.assertRaisesRegex(ValueError, "Invalid checksum"):
            release.publish(TAG, self.directory, COMMIT)
        gh.assert_not_called()

    def test_checks_offline_contents_even_with_a_valid_checksum(self):
        self.make_files(offline_program=b"old program")
        with self.assertRaisesRegex(ValueError, "different"):
            release.verify(TAG, self.directory)

    def test_wrong_asset_set_is_rejected(self):
        self.make_files()
        (self.directory / "extra").write_text("private")
        with self.assertRaisesRegex(ValueError, "exactly"):
            release.verify(TAG, self.directory)


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.expected = {name: f"sha256:{name}" for name in pins.asset_names(VERSION)}
        self.enterContext(patch.object(release, "verify", return_value=self.expected))
        self.enterContext(patch.object(release, "gh", side_effect=self.gh))
        self.enterContext(patch.object(pins, "latest", side_effect=lambda: self.latest))
        self.enterContext(patch.object(release.time, "sleep"))
        self.latest = dict(tag_name="v1.2.3", draft=False, prerelease=False)
        self.current = None
        self.commit = COMMIT
        self.writes = []
        self.hidden_draft_reads = 0
        self.stale_asset_reads = 0

    def gh(self, *args):
        if args[:2] == ("api", "--paginate"):
            if self.current and self.hidden_draft_reads:
                self.hidden_draft_reads -= 1
                return ""
            return json.dumps(self.current) if self.current else ""
        if args[:2] == ("api", f"{release.API}/commits/refs%2Ftags%2F{TAG}"):
            return self.commit
        if args == ("api", f"{release.API}/releases/12"):
            if self.stale_asset_reads:
                self.stale_asset_reads -= 1
                return json.dumps(self.current | {"assets": self.current["assets"][:-1]})
            return json.dumps(self.current)
        self.writes.append(args)
        if args[:3] == ("release", "create", TAG):
            self.assertIn("--draft", args)
            self.assertIn("--verify-tag", args)
            self.assertIsNone(self.current)
            self.current = dict(
                id=12,
                tag_name=TAG,
                draft=True,
                prerelease=False,
                body=args[args.index("--notes") + 1],
                assets=[],
            )
            return ""
        if args[:3] == ("release", "upload", TAG):
            self.assertNotIn("--clobber", args)
            self.assertTrue(self.current["draft"])
            for path in args[args.index("--repo") + 2 :]:
                name = Path(path).name
                self.current["assets"].append(
                    dict(name=name, digest=self.expected[name], state="uploaded")
                )
            return ""
        if args[:4] == ("api", "--method", "PATCH", f"{release.API}/releases/12"):
            self.assertIn("draft=false", args)
            self.assertEqual(len(self.current["assets"]), 6)
            self.current["draft"] = False
            if "make_latest=true" in args:
                self.latest = self.current
            return json.dumps(self.current)
        self.fail(f"Unexpected gh invocation: {args}")

    def publish(self):
        release.publish(TAG, Path("dist"), COMMIT)

    def test_draft_upload_verify_publish_and_repeat(self):
        self.publish()
        self.assertEqual(len(self.writes), 3)
        self.assertIn("make_latest=true", self.writes[-1])
        self.assertIn(pins.PINS[0].format(version=VERSION), self.current["body"])
        self.writes.clear()
        self.publish()
        self.assertEqual(self.writes, [])

    def test_delayed_draft_and_assets_retry_only_reads(self):
        self.hidden_draft_reads = 2
        self.stale_asset_reads = 2
        self.publish()
        self.assertEqual(
            [args[:2] for args in self.writes],
            [("release", "create"), ("release", "upload"), ("api", "--method")],
        )
        self.assertFalse(self.current["draft"])
        self.assertEqual(release.time.sleep.call_count, 4)

    def test_invisible_draft_does_not_create_a_second_one(self):
        self.hidden_draft_reads = 100
        with self.assertRaisesRegex(ValueError, "draft"):
            self.publish()
        self.assertTrue(self.current["draft"])
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(sum(c.args[0] for c in release.time.sleep.call_args_list), 30)

    def test_incomplete_upload_stays_a_draft_without_reuploading(self):
        self.stale_asset_reads = 100
        with self.assertRaisesRegex(ValueError, "uploads"):
            self.publish()
        self.assertTrue(self.current["draft"])
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(sum(c.args[0] for c in release.time.sleep.call_args_list), 30)

    def test_backfill_preserves_newer_latest(self):
        self.latest["tag_name"] = "v1.2.3.post10"
        self.publish()
        self.assertIn("make_latest=false", self.writes[-1])
        self.assertEqual(self.latest["tag_name"], "v1.2.3.post10")

    def test_only_missing_uploads_are_retried(self):
        self.publish()
        self.current["draft"] = True
        name = self.current["assets"].pop()["name"]
        self.latest = dict(tag_name="v1.2.3", draft=False, prerelease=False)
        self.writes.clear()
        self.publish()
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.writes[0][5:], (f"dist/{name}",))

    def test_foreign_draft_and_remote_digest_mismatch_are_preserved(self):
        self.publish()
        self.current["draft"] = True
        self.writes.clear()
        self.current["assets"][0]["digest"] = "sha256:different"
        with self.assertRaisesRegex(ValueError, "mismatched"):
            self.publish()
        self.current["body"] = "Human draft"
        with self.assertRaisesRegex(ValueError, "unrelated"):
            self.publish()
        self.assertEqual(self.writes, [])

    def test_incomplete_published_release_is_not_modified(self):
        self.publish()
        self.current["assets"].pop()
        self.writes.clear()
        with self.assertRaisesRegex(ValueError, "Published assets"):
            self.publish()
        self.assertEqual(self.writes, [])

    def test_moved_tag_stops_before_creating_a_release(self):
        self.commit = "b" * 40
        with self.assertRaisesRegex(ValueError, "tested commit"):
            self.publish()
        self.assertEqual(self.writes, [])

    def test_mismatched_upload_never_reaches_publication(self):
        def upload(*args):
            response = self.gh(*args)
            if args[:2] == ("release", "upload"):
                self.current["assets"][0]["digest"] = "sha256:modified"
            return response

        with patch.object(release, "gh", side_effect=upload):
            with self.assertRaisesRegex(ValueError, "mismatched"):
                self.publish()
        self.assertTrue(self.current["draft"])
        self.assertEqual(len(self.writes), 2)
        release.time.sleep.assert_not_called()

    def test_moved_tag_after_upload_stays_a_draft(self):
        with patch.object(release, "check_tag", side_effect=[None, ValueError("moved")]):
            with self.assertRaisesRegex(ValueError, "moved"):
                self.publish()
        self.assertTrue(self.current["draft"])
        self.assertEqual(len(self.writes), 2)


if __name__ == "__main__":
    unittest.main()
