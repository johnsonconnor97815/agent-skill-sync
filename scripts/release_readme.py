"""Keep installation examples pinned to one verified, published release."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

REPOSITORY = "johnsonconnor97815/agent-skill-sync"
URL = f"https://github.com/{REPOSITORY}"
DOWNLOAD = URL + "/releases/download/v{version}/"
ARCHIVE = "agent-skill-sync-{version}"
PROGRAM = "agent-skill-sync.pyz"
NUMBER = r"(?:0|[1-9][0-9]*)"
STABLE = rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:\.post{NUMBER})?"
# Only these pins are managed. Historical notes and other projects keep their versions.
PINS = (
    "pipx install 'git+" + URL + ".git@v{version}'",
    "[v{version} 单文件程序](" + DOWNLOAD + PROGRAM + ")",
    "[SHA-256 校验文件](" + DOWNLOAD + PROGRAM + ".sha256)",
    "[完整离线包](" + DOWNLOAD + ARCHIVE + ".tar.gz)",
    "`" + ARCHIVE + "/`",
)


def is_stable(version: str) -> bool:
    return re.fullmatch(STABLE, version) is not None


def version_key(version: str) -> tuple[int, ...]:
    if not is_stable(version):
        raise ValueError(f"Expected a stable X.Y.Z or X.Y.Z.postN version, got {version!r}")
    return tuple(int(part) for part in version.replace(".post", ".").split("."))


def render(text: str, version: str, *, for_archive: bool = False) -> str:
    """Refresh only unambiguous installation references, including mixed old pins."""
    target = version_key(version)
    for template in PINS:
        pattern = re.escape(template).replace(re.escape("{version}"), f"({STABLE})")
        matches = list(re.finditer(pattern, text))
        if len(matches) != 1:
            raise ValueError(f"Expected one README example for {template!r}, found {len(matches)}")
        match = matches[0]
        for old in match.groups():
            if not for_archive and version_key(old) > target:
                raise ValueError(f"Refusing to downgrade README from v{old} to v{version}")
        text = text[: match.start()] + template.format(version=version) + text[match.end() :]
    return text


def release_version(release: dict) -> str:
    tag = release["tag_name"]
    if release["draft"] or release["prerelease"] or not tag.startswith("v"):
        raise ValueError(f"Not a published stable version: {tag!r}")
    version_key(tag[1:])
    return tag[1:]


def missing_assets(release: dict, version: str) -> list[str]:
    wanted = {PROGRAM, PROGRAM + ".sha256", ARCHIVE.format(version=version) + ".tar.gz"}
    prefix = DOWNLOAD.format(version=version)
    for asset in release["assets"]:
        name = asset["name"]
        if (
            asset["state"] == "uploaded"
            and asset["size"] > 0
            and asset["browser_download_url"] == prefix + name
        ):
            wanted.discard(name)
    return sorted(wanted)


def latest() -> dict:
    return json.loads(
        subprocess.check_output(["gh", "api", f"repos/{REPOSITORY}/releases/latest"], timeout=30)
    )


def tagged_file(version: str, path: str) -> str:
    return subprocess.check_output(
        [
            "gh",
            "api",
            "-H",
            "Accept: application/vnd.github.raw+json",
            f"repos/{REPOSITORY}/contents/{path}?ref=refs/tags/v{version}",
        ],
        text=True,
        timeout=30,
    )


def check_tag(version: str) -> None:
    """Read the exact tag, never execute release code or use main's development version."""
    project = tomllib.loads(tagged_file(version, "pyproject.toml"))["project"]
    init = tagged_file(version, "agent_skill_sync/__init__.py")
    check_metadata(project, init, version)


def check_metadata(project: dict, init: str, version: str) -> None:
    runtime = re.findall(r"""^__version__\s*=\s*["']([^"']+)["']\s*$""", init, re.MULTILINE)
    if project["name"] != "agent-skill-sync" or project["version"] != version or runtime != [version]:
        raise ValueError(f"Package metadata or runtime version does not match v{version}")


def synchronize(path: Path, *, write: bool, attempts: int = 1) -> bool:
    if attempts < 1:
        raise ValueError("At least one release check is required")
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular README file")
    original = path.read_bytes()
    for attempt in range(attempts):
        release = latest()
        version = release_version(release)
        missing = missing_assets(release, version)
        if not missing:
            break
        if attempt + 1 == attempts:
            raise ValueError(f"Release v{version} is missing uploaded assets: {missing}")
        print(f"Waiting for v{version} uploads: {missing}", flush=True)
        time.sleep(15)

    updated = render(original.decode(), version).encode()
    check_tag(version)
    if updated == original:
        print(f"README already matches v{version}")
        return True
    if not write:
        print(f"README needs an update to v{version}")
        return False
    current = latest()
    if release_version(current) != version or missing_assets(current, version):
        raise ValueError("Latest release changed during verification, rerun the workflow")
    if path.read_bytes() != original:
        raise ValueError("README changed during verification")
    path.write_bytes(updated)
    print(f"Updated README to v{version}")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Update README.md after validation")
    args = parser.parse_args()
    try:
        ok = synchronize(Path("README.md"), write=args.write, attempts=9 if args.write else 1)
        return 0 if ok else 1
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print(f"Release check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
