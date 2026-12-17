"""Run offline against the bundled executable and disposable Git repositories."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist/agent-skill-sync.pyz"


def check(tmp: Path) -> None:
    with zipfile.ZipFile(EXE) as archive:
        assert archive.testzip() is None
        assert archive.read("LICENSE") == (ROOT / "LICENSE").read_bytes()
        assert "third_party/GPL-3.0.txt" in archive.namelist()
        assert any(name.startswith("pyte-") and name.endswith("/LICENSE") for name in archive.namelist())
    env = {
        "HOME": str(tmp),
        "PATH": os.defpath,
        "LC_ALL": "C.UTF-8",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }

    def cli(*args):
        result = subprocess.run(
            [sys.executable, "-IS", EXE, *args, "--json"],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            raise RuntimeError(result.stderr)
        return json.loads(result.stdout)["projects"]

    def git(repo, *args):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
            check=True,
            env=env,
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout

    library, checkout = tmp / "library", tmp / "fresh clone"
    shutil.copytree(ROOT / "examples", library)
    git(library, "init", "-q")
    (first,) = cli(library)
    assert len(first["skills"]) == 2 and first["agents"] == ["reviewer"]
    git(library, "add", "--", ".")
    tracked = git(library, "ls-files", "-s")
    assert sum(line.startswith("120000") for line in tracked.splitlines()) == 2
    assert ".agent-skill-sync" not in tracked
    git(library, "commit", "-qm", "Local smoke fixture")
    git(library, "clone", "-q", "--no-local", library, checkout)
    assert not (checkout / ".agent-skill-sync").exists()
    assert cli(checkout)[0]["changes"] == []
    assert not cli("check", checkout)[0]["pending"]
    # A pull may replace both the source and the tracked generated files after first sync.
    upstream = library / "agents/reviewer.md"
    upstream.write_text(upstream.read_text() + "\nFROM-UPSTREAM\n")
    assert len(cli(library)[0]["changes"]) == 5
    git(library, "commit", "-qam", "Update source and generated roles together")
    git(checkout, "pull", "-q", "--ff-only")
    assert cli(checkout)[0]["changes"] == []
    assert not cli("check", checkout)[0]["pending"]
    assert not git(checkout, "status", "--porcelain")
    assert "FROM-UPSTREAM" in (checkout / ".codex/agents/reviewer.toml").read_text()
    role = checkout / "agents/reviewer.md"
    role.write_text(role.read_text() + "\nCLONE-UPDATE\n")
    skill = checkout / "skills/meeting-notes/SKILL.md"
    skill.write_text(skill.read_text().replace("true", "false"))
    edits = cli(checkout)[0]["changes"]
    assert len(edits) == 6
    assert (checkout / ".opencode/agents/reviewer.md").is_file()
    assert (
        sum(
            "CLONE-UPDATE" in (checkout / row["path"]).read_text()
            for row in edits
            if row["action"] == "update"
        )
        == 5
    )
    assert not (checkout / "skills/meeting-notes/agents/openai.yaml").exists()
    for link in (".agents/skills", ".claude/skills"):
        assert (checkout / link).resolve() == checkout / "skills"
    assert not cli("check", checkout)[0]["pending"]

    a, b = tmp / "project a", tmp / "project b"
    a.mkdir()
    b.mkdir()
    projects = cli("--source", library, a, b)
    assert len(projects) == 2 and all(row["pending"] for row in projects)
    assert all(not row["pending"] for row in cli("check", "--source", library, a, b))
    cli("undo", a, b)
    assert all(p.name == ".agent-skill-sync" for target in (a, b) for p in target.iterdir())
    local = tmp / "local ignores"
    shutil.copytree(ROOT / "examples", local)
    git(local, "init", "-q")
    git(local, "add", "--", ".")
    git(local, "commit", "-qm", "Source-only fixture")
    baseline = git(local, "status", "--porcelain", "--untracked-files=all")
    exclude = (local / ".git/info/exclude").read_bytes()
    cli("--local-ignore", local)
    assert git(local, "status", "--porcelain", "--untracked-files=all") == baseline
    assert not cli("check", local)[0]["pending"]
    assert (local / ".git/info/exclude").read_bytes() == exclude
    cli("undo", local)
    assert git(local, "status", "--porcelain", "--untracked-files=all") == baseline
    print(
        "PASS  standalone archive, fresh clone, Git update, five role targets, policy, two projects, local ignores, undo"
    )


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not use -O for the smoke test")
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as temp:
        check(Path(temp))
