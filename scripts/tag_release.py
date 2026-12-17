"""Build a tagged snapshot and publish only its verified GitHub release assets."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time
import tomllib
import zipfile

if __package__:
    from . import release_readme as pins
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import release_readme as pins
    finally:
        sys.path.pop(0)

API = f"repos/{pins.REPOSITORY}"
INIT = "agent_skill_sync/__init__.py"


def prepare(tag: str, directory: Path) -> None:
    """Change versions only in a fresh export of the checked-out commit."""
    version = pins.tag_version(tag)
    snapshot = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"], timeout=60)
    directory.mkdir()
    with tarfile.open(fileobj=io.BytesIO(snapshot)) as tar:
        tar.extractall(directory, filter="data")

    for name, key in [("pyproject.toml", "version"), (INIT, "__version__")]:
        path = directory / name
        pattern = rf"""^{key}[ \t]*=[ \t]*["'][^"'\n]+["'][ \t]*$"""
        updated, count = re.subn(pattern, f'{key} = "{version}"', path.read_text(), flags=re.M)
        if count != 1:
            raise ValueError(f"Expected one {key} in {name}, found {count}")
        path.write_text(updated)
    project = tomllib.loads((directory / "pyproject.toml").read_text())["project"]
    pins.check_metadata(project, (directory / INIT).read_text(), version)
    readme = directory / "README.md"
    readme.write_text(pins.render(readme.read_text(), version, for_archive=True))
    print(f"Prepared {tag} in {directory}")


def verify(tag: str, directory: Path) -> dict[str, str]:
    """Verify data without installing or executing it in the publishing job."""
    version = pins.tag_version(tag)
    names = pins.asset_names(version)
    if {p.name for p in directory.iterdir()} != names:
        raise ValueError(f"Expected exactly these release assets: {sorted(names)}")
    files = {}
    for name in sorted(names):
        path = directory / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Invalid asset: {name}")
        files[name] = path.read_bytes()
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    for name, digest in hashes.items():
        if not name.endswith(".sha256") and files[name + ".sha256"] != f"{digest}  {name}\n".encode():
            raise ValueError(f"Invalid checksum for {name}")

    pins.check_wheel(files[pins.WHEEL.format(version=version)], version)
    with zipfile.ZipFile(io.BytesIO(files[pins.PROGRAM])) as program:
        runtime = program.read(INIT)
    root = pins.ARCHIVE.format(version=version)
    with tarfile.open(fileobj=io.BytesIO(files[root + ".tar.gz"]), mode="r:gz") as tar:

        def read(name: str) -> bytes:
            item = tar.getmember(f"{root}/{name}")
            if not item.isfile():
                raise ValueError(f"Expected regular file: {name}")
            return tar.extractfile(item).read()

        project = tomllib.loads(read("pyproject.toml").decode())["project"]
        pins.check_metadata(project, runtime.decode(), version)
        readme = read("README.md").decode()
        if pins.render(readme, version, for_archive=True) != readme or read(INIT) != runtime:
            raise ValueError("Offline package metadata does not match the tag")
        for name in (pins.PROGRAM, pins.PROGRAM + ".sha256"):
            if read("dist/" + name) != files[name]:
                raise ValueError(f"Offline package contains a different {name}")
    print(f"Verified all six local assets for {tag}")
    return {name: "sha256:" + digest for name, digest in hashes.items()}


def gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], text=True, timeout=120).strip()


def check_tag(tag: str, commit: str) -> None:
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Expected the full commit SHA")
    resolved = gh("api", f"{API}/commits/refs%2Ftags%2F{tag}", "--jq", ".sha")
    if resolved != commit:
        raise ValueError(f"Remote {tag} no longer points to the tested commit")


def find_release(tag: str) -> dict | None:
    # The list endpoint includes drafts for the release writer.
    rows = gh("api", "--paginate", f"{API}/releases?per_page=100", "--jq", ".[] | @json")
    matches = [item for item in map(json.loads, rows.splitlines()) if item["tag_name"] == tag]
    if len(matches) > 1:
        raise ValueError(f"Ambiguous releases for {tag}")
    return matches[0] if matches else None


def missing(release: dict, tag: str, marker: str, expected: dict[str, str]) -> list[str]:
    if release["tag_name"] != tag or release["prerelease"] or marker not in (release["body"] or ""):
        raise ValueError(f"Refusing to modify an unrelated release for {tag}")
    remaining = expected.copy()
    for asset in release["assets"]:
        name = asset["name"]
        if asset["state"] != "uploaded" or name not in remaining or remaining[name] != asset["digest"]:
            raise ValueError(f"Unexpected or mismatched remote asset: {name}")
        del remaining[name]
    return sorted(remaining)


def draft_checks(tag: str):
    """Retry reads only. GitHub may not show a completed write immediately."""
    for delay in (0, 1, 2, 4, 8, 15):
        if delay:
            print(f"Checking the draft for {tag} again in {delay}s", flush=True)
            time.sleep(delay)
        yield


def publish(tag: str, directory: Path, commit: str) -> None:
    version = pins.tag_version(tag)
    expected = verify(tag, directory)
    check_tag(tag, commit)
    marker = f"<!-- agent-skill-sync:{commit} -->"
    release = find_release(tag)
    if release is None:
        notes = f"{marker}\n\n```sh\n{pins.PINS[0].format(version=version)}\n```\n"
        gh(
            "release",
            "create",
            tag,
            "--repo",
            pins.REPOSITORY,
            "--verify-tag",
            "--target",
            commit,
            "--draft",
            "--title",
            tag,
            "--notes",
            notes,
            "--generate-notes",
        )
        for _ in draft_checks(tag):
            release = find_release(tag)
            if release is not None:
                break
        else:
            raise ValueError("Cannot find the newly created draft")
        if not release["draft"]:
            raise ValueError("New draft was already published")

    todo = missing(release, tag, marker, expected)
    endpoint = f"{API}/releases/{int(release['id'])}"
    if release["draft"]:
        if todo:
            gh(
                "release",
                "upload",
                tag,
                "--repo",
                pins.REPOSITORY,
                *(str(directory / name) for name in todo),
            )
        for _ in draft_checks(tag):
            draft = json.loads(gh("api", endpoint))
            if not draft["draft"]:
                raise ValueError("Draft was already published")
            if not missing(draft, tag, marker, expected):
                break
        else:
            raise ValueError("Draft uploads are incomplete")
        latest = pins.release_version(pins.latest())
        promote = pins.version_key(version) > pins.version_key(latest)
        check_tag(tag, commit)
        release = json.loads(
            gh(
                "api",
                "--method",
                "PATCH",
                endpoint,
                "-F",
                "draft=false",
                "-f",
                f"make_latest={str(promote).lower()}",
            )
        )

    if pins.release_version(release) != version or missing(release, tag, marker, expected):
        raise ValueError("Published assets do not match the build")
    check_tag(tag, commit)
    for attempt in range(10):
        current = pins.release_version(pins.latest())
        if pins.version_key(current) >= pins.version_key(version):
            print(f"Verified published {tag}, latest is v{current}")
            return
        if attempt < 9:
            time.sleep(3)
    raise ValueError("GitHub has not confirmed the latest release yet")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)
    for action in (prepare, verify, publish):
        command = actions.add_parser(action.__name__)
        command.set_defaults(action=action)
        command.add_argument("tag")
        command.add_argument("directory", type=Path)
        if action is publish:
            command.add_argument("--commit", required=True)
    args = vars(parser.parse_args())
    action = args.pop("action")
    action(**args)


if __name__ == "__main__":
    main()
