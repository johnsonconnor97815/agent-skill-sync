"""Assemble a deterministic executable with pinned, pure Python dependencies."""

import gzip
import hashlib
import io
import os
import sys
import tarfile
import tomllib
import zipfile
from importlib.metadata import distribution
from pathlib import Path

if __package__:
    from . import release_readme
else:
    # Isolated Python (-I) omits the script directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import release_readme
    finally:
        sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "dist/agent-skill-sync.pyz"


def collect() -> dict[str, bytes]:
    files = {
        "__main__.py": b"from agent_skill_sync.cli import main\nraise SystemExit(main())\n",
        "LICENSE": (ROOT / "LICENSE").read_bytes(),
        "ruamel/__init__.py": b"",
        "third_party/GPL-3.0.txt": (ROOT / "third_party/GPL-3.0.txt").read_bytes(),
    }
    for file in sorted((ROOT / "agent_skill_sync").glob("*.py")):
        files[file.relative_to(ROOT).as_posix()] = file.read_bytes()
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    for line in config["project"]["dependencies"]:
        name, version = line.split("==")
        pkg = distribution(name)
        if pkg.version != version:
            raise RuntimeError(f"Expected {line}, installed {pkg.version}")
        license_found = False
        for path in pkg.files or []:
            if ".." in path.parts or path.is_absolute():
                continue
            license_file = path.name.startswith(("LICENSE", "COPYING", "NOTICE"))
            if path.suffix != ".py" and not license_file and path.name != "METADATA":
                continue
            if path.as_posix() in files:
                raise RuntimeError(f"Duplicate zip path {path}")
            files[path.as_posix()] = path.read_binary()
            license_found |= license_file
        if not license_found:
            raise RuntimeError(f"No license included for {name}")
    return files


def bundle() -> None:
    """Keep the offline distribution independent of the checkout and the virtualenv."""
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    name = f"agent-skill-sync-{version}"
    destination = TARGET.parent / f"{name}.tar.gz"
    paths = {
        ROOT / f
        for f in (
            "README.md",
            "LICENSE",
            ".gitignore",
            "pyproject.toml",
            "sync",
            "third_party/GPL-3.0.txt",
        )
    }
    paths.update({TARGET, TARGET.with_suffix(".pyz.sha256")})
    for pattern in (
        "agent_skill_sync/*.py",
        "scripts/*.py",
        "examples/**/*.md",
        "tests/test_*.py",
        "docs/*.md",
    ):
        paths.update(ROOT.glob(pattern))
    with (
        destination.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, filename="", mode="wb", mtime=0) as stream,
    ):
        with tarfile.open(mode="w", fileobj=stream) as tar:
            for path in sorted(paths):
                if path.is_symlink() or not path.is_file():
                    raise RuntimeError(f"Unexpected distribution path {path}")
                item = tarfile.TarInfo(f"{name}/{path.relative_to(ROOT).as_posix()}")
                data = path.read_bytes()
                # The archive can be built before publication or from an older stable branch.
                if path == ROOT / "README.md" and release_readme.is_stable(version):
                    data = release_readme.render(data.decode(), version, for_archive=True).encode()
                item.size = len(data)
                item.mode = 0o755 if path in (ROOT / "sync", TARGET) else 0o644
                tar.addfile(item, io.BytesIO(data))
    line = f"{hashlib.sha256(destination.read_bytes()).hexdigest()}  {destination.name}\n"
    destination.with_suffix(".gz.sha256").write_text(line)
    print(line, end="")


def build() -> None:
    if sys.version_info < (3, 12):
        raise RuntimeError("Python 3.12 or newer is required")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    if release_readme.is_stable(project["version"]):
        init = (ROOT / "agent_skill_sync/__init__.py").read_text()
        release_readme.check_metadata(project, init, project["version"])
    files = collect()
    TARGET.parent.mkdir(exist_ok=True)
    tmp = TARGET.with_suffix(".tmp")
    with tmp.open("wb") as stream:
        stream.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(stream, "w") as archive:
            for name, data in sorted(files.items()):
                item = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                item.external_attr = 0o100644 << 16
                archive.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    tmp.chmod(0o755)
    os.replace(tmp, TARGET)
    digest = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    line = f"{digest}  {TARGET.name}\n"
    TARGET.with_suffix(".pyz.sha256").write_text(line)
    print(line, end="")


if __name__ == "__main__":
    build()
    bundle()
