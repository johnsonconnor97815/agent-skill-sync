"""Keep installation examples pinned to one verified, published release."""

import argparse
from email.parser import BytesParser
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import time
import zipfile

REPOSITORY = "johnsonconnor97815/agent-skill-sync"
URL = f"https://github.com/{REPOSITORY}"
DOWNLOAD = URL + "/releases/download/v{version}/"
ARCHIVE = "agent-skill-sync-{version}"
PROGRAM = "agent-skill-sync.pyz"
WHEEL = "agent_skill_sync-{version}-py3-none-any.whl"
NUMBER = r"(?:0|[1-9][0-9]*)"
STABLE = rf"{NUMBER}\.{NUMBER}\.{NUMBER}(?:\.post{NUMBER})?"
# Only these pins are managed. Historical notes and other projects keep their versions.
PINS = (
    "pipx install '" + DOWNLOAD + WHEEL + "'",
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


def tag_version(tag: str) -> str:
    if not tag.startswith("v") or not is_stable(tag[1:]):
        raise ValueError(f"Expected vX.Y.Z or vX.Y.Z.postN, got {tag!r}")
    return tag[1:]


def release_version(release: dict) -> str:
    if release["draft"] or release["prerelease"]:
        raise ValueError("Not a published stable release")
    return tag_version(release["tag_name"])


def asset_names(version: str) -> set[str]:
    files = {PROGRAM, WHEEL.format(version=version), ARCHIVE.format(version=version) + ".tar.gz"}
    return files | {name + ".sha256" for name in files}


def missing_assets(release: dict, version: str) -> list[str]:
    wanted = asset_names(version)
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


def check_wheel(data: bytes, version: str) -> None:
    """Inspect package metadata without installing or executing release code."""
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        meta = f"agent_skill_sync-{version}.dist-info/METADATA"
        info = BytesParser().parsebytes(wheel.read(meta), headersonly=True)
        init = wheel.read("agent_skill_sync/__init__.py").decode()
    check_metadata({"name": info["Name"], "version": info["Version"]}, init, version)


def check_published_wheel(release: dict, version: str) -> None:
    name = WHEEL.format(version=version)
    (asset,) = [item for item in release["assets"] if item["name"] == name]
    data = subprocess.check_output(
        [
            "gh",
            "api",
            "-H",
            "Accept: application/octet-stream",
            f"repos/{REPOSITORY}/releases/assets/{int(asset['id'])}",
        ],
        timeout=60,
    )
    if asset["digest"] != "sha256:" + hashlib.sha256(data).hexdigest():
        raise ValueError("Downloaded wheel does not match its GitHub digest")
    check_wheel(data, version)


def check_metadata(project: dict, init: str, version: str) -> None:
    runtime = re.findall(r"""^__version__\s*=\s*["']([^"']+)["']\s*$""", init, re.MULTILINE)
    if project["name"] != "agent-skill-sync" or project["version"] != version or runtime != [version]:
        raise ValueError(f"Package metadata or runtime version does not match v{version}")


def asset_identity(release: dict) -> set:
    return {(a["name"], a["id"], a["digest"]) for a in release["assets"]}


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
    check_published_wheel(release, version)
    if updated == original:
        print(f"README already matches v{version}")
        return True
    if not write:
        print(f"README needs an update to v{version}")
        return False
    current = latest()
    if (
        release_version(current) != version
        or missing_assets(current, version)
        or asset_identity(current) != asset_identity(release)
    ):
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
    except (ValueError, KeyError, OSError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print(f"Release check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
