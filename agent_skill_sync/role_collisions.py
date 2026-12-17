"""Protect Pi's project role namespace, rather than only its output filenames.

The discovery and scalar rules here follow pi-subagents 0.90.0.  In particular,
its frontmatter reader is not a general YAML loader; using our strict source
YAML reader for handwritten Pi files would produce different role identities.
"""

import json
import os
import re
import stat
from pathlib import Path

from .files import Blob, snapshot

_ROOTS = (".agents", ".pi/agents")
_PRUNED = {".git", "node_modules", ".pi", "sync-backups"}
_KEY = re.compile(r"^([\w-]+):\s*(.*)$", re.ASCII)
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)*$")


def _fold(block: str) -> str:
    result = ""
    has_content = previous_indented = False
    blanks = 0
    for line in block.split("\n"):
        current = line.rstrip()
        if not current.strip():
            if has_content:
                blanks += 1
            continue
        indented = len(current) > len(current.lstrip())
        if has_content:
            result += (
                "\n" * (blanks + int(previous_indented or indented))
                if blanks
                else "\n"
                if previous_indented or indented
                else " "
            )
        result += current
        has_content, previous_indented, blanks = True, indented, 0
    return result.strip()


def _block(lines: list[str], folded: bool, literal: bool) -> str:
    if not folded and not literal:
        start = next((i for i, line in enumerate(lines) if line != ""), len(lines))
        last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), -1)
        end = next((i for i in range(last + 1, len(lines)) if lines[i] == ""), len(lines))
        lines = lines[start:end]
    raw = "\n".join(lines)
    match = re.search(r"^[ \t]+(?=\S)", raw, re.MULTILINE)
    if match:
        raw = re.sub(r"^" + re.escape(match[0]), "", raw, flags=re.MULTILINE)
        raw = raw.removeprefix("\n")
    return _fold(raw) if folded else raw


def _frontmatter(text: str) -> dict[str, str]:
    """Read Pi string scalars, including quotes, duplicate keys and block names."""
    text = text.replace("\r\n", "\n")
    end = text.find("\n---", 3)
    if not text.startswith("---") or end < 0:
        return {}
    fields = {}
    key = None
    lines: list[str] = []
    folded = literal = False
    for line in text[4:end].split("\n"):
        trimmed = line.strip()
        if trimmed.startswith("#") and not folded and not literal:
            continue
        if key is not None and (len(line) - len(line.lstrip()) > 0 or not trimmed):
            lines.append(line)
            continue
        if key is not None:
            fields[key] = _block(lines, folded, literal)
            key, lines, folded, literal = None, [], False, False
        match = _KEY.match(line)
        if not match:
            continue
        field, raw = match[1], match[2].strip()
        quote = raw[:1]
        quoted = quote in {"'", '"'} and raw.endswith(quote)
        value = raw[1:-1] if quoted else raw
        folded = not quoted and raw in {">", ">-"}
        literal = not quoted and raw in {"|", "|-"}
        if not value or folded or literal:
            key, lines = field, []
        else:
            fields[field] = value
            folded = literal = False
    if key is not None:
        fields[key] = _block(lines, folded, literal)
    return fields


def _identity(blob: Blob) -> str | None:
    # Node reads UTF-8 with replacement, without stripping a BOM.
    fields = _frontmatter(blob.data.decode("utf-8", errors="replace"))
    name = fields.get("name")
    if not name or not fields.get("description"):
        return None
    package = fields.get("package", "").strip().lower()
    package = re.sub(r"\s+", "-", package)
    package = re.sub(r"[^a-z0-9.-]", "", package)
    package = re.sub(r"-+", "-", package)
    package = re.sub(r"\.+", ".", package).strip("-.")
    if fields.get("package") and not _PACKAGE.fullmatch(package):
        return None  # Pi reports an invalid package instead of loading this role.
    return f"{package}.{name}" if package else name


def _skill_path(rel: Path) -> bool:
    parts = [part.lower() for part in rel.parts]
    return any(a == ".agents" and b == "skills" for a, b in zip(parts, parts[1:]))


def _definitions(root: Path) -> dict[str, Blob]:
    found = {}

    def open_dir(parent: int, name: str, rel: Path) -> int | None:
        try:
            before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(before.st_mode):
            raise ValueError(f"{rel}: Pi 可能读取此链接，无法排除同名角色；拒绝跟随链接，已保留原文件")
        if not stat.S_ISDIR(before.st_mode):
            return None
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        if not os.path.samestat(before, os.fstat(fd)):
            os.close(fd)
            raise ValueError(f"{rel}: 角色扫描目录检查期间已变化")
        return fd

    def visit(fd: int, rel: Path) -> None:
        # File-descriptor traversal keeps every read inside inspected directories,
        # including if another process replaces an ancestor with an external link.
        with os.scandir(fd) as entries:
            names = sorted(entry.name for entry in entries)
        for name in names:
            child_rel = rel / name
            if name in _PRUNED or _skill_path(child_rel):
                continue
            before = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(before.st_mode):
                # A non-Markdown link may be a directory. Do not stat its target.
                raise ValueError(
                    f"{child_rel}: Pi 可能读取此链接，无法排除同名角色；拒绝跟随链接，已保留原文件"
                )
            if stat.S_ISDIR(before.st_mode):
                child_fd = open_dir(fd, name, child_rel)
                if child_fd is None:
                    raise ValueError(f"{child_rel}: 角色扫描目录检查期间已变化")
                try:
                    nested = False
                    for marker in (".git", ".pi", ".agents"):
                        try:
                            marker_mode = os.stat(
                                marker, dir_fd=child_fd, follow_symlinks=False
                            ).st_mode
                        except FileNotFoundError:
                            continue
                        if stat.S_ISLNK(marker_mode):
                            raise ValueError(
                                f"{child_rel / marker}: 拒绝跟随 Pi 嵌套项目标记链接，已保留原文件"
                            )
                        if marker == ".git" or stat.S_ISDIR(marker_mode):
                            nested = True
                    if not nested:
                        visit(child_fd, child_rel)
                finally:
                    os.close(child_fd)
            elif name.endswith(".md") and not name.endswith(".chain.md"):
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError(f"{child_rel}: Pi 角色候选需要是普通文件，已保留原文件")
                opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(opened, "rb") as stream:
                    current = os.fstat(stream.fileno())
                    if not stat.S_ISREG(current.st_mode) or not os.path.samestat(before, current):
                        raise ValueError(f"{child_rel}: 角色文件检查期间已变化")
                    found[child_rel.as_posix()] = Blob(stream.read(), current.st_mode & 0o777)

    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for entry in _ROOTS:
            parent = os.dup(root_fd)
            rel = Path()
            try:
                for part in Path(entry).parts:
                    rel /= part
                    child_fd = open_dir(parent, part, rel)
                    if child_fd is None:
                        break
                    os.close(parent)
                    parent = child_fd
                else:
                    visit(parent, rel)
            finally:
                os.close(parent)
    finally:
        os.close(root_fd)
    return found


def _scope_warning(plan) -> None:
    rel = ".pi/settings.json"
    value = snapshot(plan.root, rel)
    if value is None:
        return
    warning = "Pi 同名角色检查仅覆盖默认项目目录 .agents/ 与 .pi/agents/；"
    if value.link:
        plan.warnings.append(warning + "未读取链接 .pi/settings.json，配置扩展范围未验证")
        return
    try:
        settings = json.loads(value.as_text(rel))
    except (ValueError, UnicodeError):
        plan.warnings.append(warning + ".pi/settings.json 无法解析，配置扩展范围未验证")
        return
    subagents = settings.get("subagents", {}) if isinstance(settings, dict) else {}
    if isinstance(subagents, dict) and any(
        key in subagents for key in ("agentScanDirs", "agentExcludeDirs", "projectRootResolution")
    ):
        plan.warnings.append(warning + "检测到自定义扫描或项目根配置，未读取扩展路径，也未应用排除规则")


def protect(plan) -> None:
    """Check the final namespace and recheck before writes; undo has no such guard."""
    protected = {
        rel: value
        for rel, value in plan.desired.items()
        if rel.startswith(".pi/agents/") and rel.endswith(".md")
    }
    if not protected:
        return
    before = {rel: snapshot(plan.root, rel) for rel in protected}
    overlay = {edit.rel: edit.after for edit in plan.changes}

    def check() -> None:
        for rel, value in before.items():
            if snapshot(plan.root, rel) != value:
                raise ValueError(f"{rel}: 检查期间已变化，已保留原文件，整个项目未同步")
        files = _definitions(plan.root)
        for rel, value in overlay.items():
            if rel in files:
                files.pop(rel)
            if value is not None and rel.startswith(".pi/agents/") and rel.endswith(".md"):
                files[rel] = value
        files.update(protected)
        names: dict[str, list[str]] = {}
        for rel, value in files.items():
            name = _identity(value)
            if name is not None:
                names.setdefault(name, []).append(rel)
        conflicts = []
        for name in sorted(
            {identity for value in protected.values() if (identity := _identity(value)) is not None}
        ):
            paths = sorted(names.get(name, []))
            if len(paths) > 1:
                conflicts.append(f"Pi 同名角色 {name!r}: " + "、".join(paths))
        if conflicts:
            raise ValueError("已保留原文件和同步记录，整个项目未同步\n  " + "\n  ".join(conflicts))

    check()
    _scope_warning(plan)
    plan.preflight.append(check)
