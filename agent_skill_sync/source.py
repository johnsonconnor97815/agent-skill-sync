"""Discover canonical inputs without running project scripts or reading user settings."""

import hashlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from .files import Blob, safe, snapshot, unpack
from .local_ignore import TAG as LOCAL_IGNORE_TAG
from .metadata import parse_markdown, skill_manual
from .roles import render_agents
from .transaction import state

POLICY_TAG = b"# Managed by agent-skill-sync from SKILL.md\n"

ROOTS = {
    "skills": ("skills", ".claude/skills", ".agents/skills"),
    "agents": ("agents", ".claude/agents"),
}
EXCLUDED = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".DS_Store",
    ".raw",
    ".ctagswork",
    ".cache",
}
PRIVATE_NAMES = {".env", ".envrc", "credentials", "id_rsa", "id_ed25519", ".netrc", ".npmrc", ".pypirc"}


def choose(root: Path) -> dict[str, str]:
    layout = {}
    for kind, options in ROOTS.items():
        for rel in options:
            path = safe(root, rel)
            if path.is_symlink():
                if rel == kind:
                    raise ValueError(f"{rel}/ 作为来源时必须是实际目录，不能是链接")
                continue
            if path.is_dir():
                layout[kind] = rel
                break
            if path.exists():
                raise ValueError(f"{rel} 应当是目录")
    if not layout:
        raise ValueError(f"{root} 缺少 skills/ 或 agents/，新项目请先执行 init")
    return layout


def _ignore(name: str) -> bool:
    return (
        name in EXCLUDED
        or name in PRIVATE_NAMES
        or name.endswith((".pyc", ".pyo", ".local.json", ".key", ".p12", ".pfx", ".pem"))
        or (name.startswith(".env.") and name != ".env.example")
    )


def _tree(path: Path, warnings: list[str], excluded: set[Path] | None = None) -> Iterator[Path]:
    for child in sorted(path.iterdir()):
        if excluded and child in excluded:
            continue
        if _ignore(child.name):
            if child.name not in EXCLUDED:
                warnings.append(f"未分发本地文件 {child.name}")
            continue
        if child.is_symlink():
            raise ValueError(f"Skill 中有链接，请先确认来源并改成普通文件 {child}")
        if child.is_dir():
            yield from _tree(child, warnings, excluded)
        elif child.name == ".gitignore" and _required(path, child.name).data.startswith(
            LOCAL_IGNORE_TAG
        ):
            # A copied Skill may have lost its original worktree's state directory.
            warnings.append(f"跳过本机生成的忽略文件 {child.parent.name}/.gitignore")
        else:
            yield child


def _required(root: Path, rel: str) -> Blob:
    obj = snapshot(root, rel)
    if not obj or obj.link:
        raise ValueError(f"源文件缺失或为链接 {rel}")
    return obj


@dataclass
class Library:
    root: Path
    layout: dict[str, str]
    skills: dict[str, bool] = field(default_factory=dict)
    files: dict[str, Blob] = field(default_factory=dict)
    roles: dict[str, Blob] = field(default_factory=dict)
    rendered: dict[str, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    moved_policies: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path) -> "Library":
        result = cls(root, choose(root))
        if "skills" in result.layout:
            result._skills(root / result.layout["skills"])
            result._source_policies()
        if "agents" in result.layout:
            result._agents(root / result.layout["agents"])
        return result

    def _skills(self, base: Path) -> None:
        excluded = {
            self.root / rel
            for rel, record in (state(self.root) or {}).get("files", {}).items()
            if record.get("kind") == "local-ignore"
        }
        for directory in sorted(base.iterdir()):
            name = directory.name
            if name.startswith(".") or name in EXCLUDED:
                continue
            if directory.is_symlink():
                raise ValueError(f"Skill 来源为链接，无法安全分发 {directory}")
            if not directory.is_dir():
                continue
            entry = directory / "SKILL.md"
            if not entry.exists() and not entry.is_symlink():
                self.warnings.append(f"跳过缺少 SKILL.md 的目录 {name}")
                continue
            if not re.fullmatch(r"[\w][\w.-]*", name):
                raise ValueError(f"无效的 Skill 目录名 {name!r}")
            for path in _tree(directory, self.warnings, excluded):
                rel = path.relative_to(base).as_posix()
                if path.name == "SKILL.md" and path != entry:
                    raise ValueError(f"Skill 中嵌套了另一个 SKILL.md，请移出 {rel}")
                self.files[rel] = _required(self.root, path.relative_to(self.root).as_posix())
            key = f"{name}/SKILL.md"
            self.skills[name] = skill_manual(self.files[key].as_text(key), name)

    def _source_policies(self) -> None:
        """Distribute the original metadata, not the last generated local policy."""
        existing = state(self.root)
        if not existing or existing["source"] != ".":
            return
        records = existing["files"]
        base = self.layout["skills"]
        missing = {}
        for rel, record in records.items():
            if (
                rel.startswith(base + "/")
                and rel.endswith("/agents/openai.yaml")
                and snapshot(self.root, rel) is None
            ):
                missing.setdefault(record["hash"], []).append(rel)
        for name in self.skills:
            key = f"{name}/agents/openai.yaml"
            rel = f"{base}/{key}"
            raw = self.files.get(key)
            if not raw:
                continue
            saved = records.get(rel)
            if not saved and raw.data.startswith(POLICY_TAG) and missing.get(raw.digest()):
                old = missing[raw.digest()].pop()
                self.moved_policies[old] = rel
                saved = records[old]
            if saved:
                if raw.digest() != saved["hash"]:
                    raise ValueError(f"{rel} 同步后已手改，拒绝分发")
                original = unpack(saved.get("base"))
                if original is None:
                    self.files.pop(key)
                else:
                    self.files[key] = original

    def _agents(self, base: Path) -> None:
        for path in sorted(base.glob("*.md")):
            if path.name.startswith(".") or path.name == "README.md":
                continue
            self.roles[path.name] = _required(self.root, path.relative_to(self.root).as_posix())
        names = {Path(file).stem for file in self.roles if not file.startswith("_")}
        if not self.roles:
            return
        self.rendered, warnings = render_agents(
            {file: obj.as_text(file) for file, obj in self.roles.items()}
        )
        self.warnings.extend(warnings)
        expected = {
            f"{folder}/{name}.{ext}"
            for name in names
            for folder, ext in (
                (".claude/agents", "md"),
                (".codex/agents", "toml"),
                (".pi/agents", "md"),
                ("tools/agy-roles", "md"),
            )
        }
        optional = {f".opencode/agents/{name}.md" for name in names}
        if not expected <= self.rendered.keys() <= expected | optional or not all(
            self.rendered.values()
        ):
            raise ValueError("转换结果不完整，拒绝写入项目")
        bodies = {}
        for path, value in self.rendered.items():
            name = Path(path).stem
            text = value.decode("utf-8")
            if path.endswith(".toml"):
                try:
                    doc = tomllib.loads(text)
                except tomllib.TOMLDecodeError as e:
                    raise ValueError(f"生成的 TOML 无法读取 {path}") from e
                body = doc.get("developer_instructions")
            else:
                doc, body = parse_markdown(text, path)
            if (
                doc.get("name") != name
                or not doc.get("description")
                or not isinstance(body, str)
                or not body.strip()
            ):
                raise ValueError(f"生成的角色缺少名称、描述或正文 {path}")
            if bodies.setdefault(name, body.strip()) != body.strip():
                raise ValueError(f"不同客户端的角色正文不一致 {path}")


def fingerprint(root: Path, *, only_skills: bool = False) -> str:
    """Cover folder moves, mode changes and same-size edits without following links."""
    h = hashlib.sha256()
    layout = choose(root)
    excluded = {
        root / rel
        for rel, record in (state(root) or {}).get("files", {}).items()
        if record.get("kind") == "local-ignore"
    }
    for kind, rel in layout.items():
        if only_skills and kind != "skills":
            continue
        h.update(os.fsencode(rel))
        base = root / rel
        if only_skills:
            paths = [
                p / "SKILL.md"
                for p in sorted(base.iterdir())
                if not p.is_symlink() and p.is_dir() and (p / "SKILL.md").is_file()
            ]
        elif kind == "skills":
            paths = _tree(base, [], excluded)
        else:
            paths = sorted(base.glob("*.md"))
        for path in paths:
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"来源不是普通文件 {path}")
            h.update(os.fsencode(path.relative_to(root)) + b"\0")
            h.update(str(path.stat().st_mode & 0o777).encode())
            with path.open("rb") as stream:
                h.update(hashlib.file_digest(stream, "sha256").digest())
    return h.hexdigest()
