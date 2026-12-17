"""Opt-in, worktree-local ignores; never edit Git's shared exclude file."""

import os
import subprocess
from collections import defaultdict
from pathlib import Path

from .files import PRIVATE, Blob, safe, snapshot

TAG = b"# Managed by agent-skill-sync --local-ignore\n"


def _git(root: Path, *args: str, optional: bool = False) -> bytes:
    # Environment overrides can otherwise select a different index or repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(
        ["git", "--no-optional-locks", "--literal-pathspecs", "-C", str(root), *args],
        env=env,
        capture_output=True,
    )
    if result.returncode and not optional:
        raise ValueError("--local-ignore 需要可读取的 Git 工作树根目录")
    return result.stdout if result.returncode == 0 else b""


def _parents(rel: str):
    while "/" in rel:
        rel = rel.rsplit("/", 1)[0]
        yield rel


def guard(root: Path, paths, *, enabling: bool = False) -> None:
    if (
        _git(root, "rev-parse", "--is-inside-work-tree") != b"true\n"
        or _git(root, "rev-parse", "--show-prefix") != b"\n"
    ):
        raise ValueError("--local-ignore 只能用于 Git 工作树根目录")
    if (
        enabling
        and _git(root, "config", "--type=bool", "--default=false", "--get", "core.ignoreCase")
        != b"false\n"
    ):
        raise ValueError("core.ignoreCase=true 可能隐藏大小写不同的手写文件，请停用 --local-ignore")

    requested = set(paths) | {PRIVATE}
    ancestors = {parent for rel in requested for parent in _parents(rel)}
    for rel in sorted(requested | ancestors):
        entry = safe(root, rel)
        # A gitfile also identifies a submodule or linked worktree. Do not follow a Skill link.
        if entry.is_symlink() or not entry.is_dir():
            continue
        bare = all(os.path.lexists(entry / marker) for marker in ("HEAD", "objects", "refs"))
        if bare or os.path.lexists(entry / ".git"):
            raise ValueError(f"{rel} 包含嵌套 Git 仓库，--local-ignore 拒绝跨仓库写入")

    # A leaf pathspec below a gitlink misses the gitlink itself, even if it is in HEAD.
    # Query each top-level prefix once, then exclude unrelated tracked siblings.
    prefixes = sorted({rel.split("/", 1)[0] for rel in requested})
    tracked = _git(root, "ls-files", "--cached", "-z", "--", *prefixes).split(b"\0")
    if _git(root, "rev-parse", "--verify", "-q", "HEAD", optional=True):
        tracked += _git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *prefixes).split(
            b"\0"
        )
    for raw in tracked:
        name = os.fsdecode(raw)
        if name in requested or name in ancestors or any(p in requested for p in _parents(name)):
            raise ValueError(f"{name} 已跟踪或暂存，--local-ignore 拒绝修改或隐藏")
    private_ignore = snapshot(root, f"{PRIVATE}/.gitignore")
    if private_ignore is not None and (private_ignore.link or private_ignore.data != b"*\n"):
        raise ValueError(f"{PRIVATE}/.gitignore 已有人工规则，请先处理冲突")
    private = root / PRIVATE
    if private_ignore is None and private.is_dir() and any(private.iterdir()):
        raise ValueError(f"{PRIVATE} 已有未归属文件，拒绝新增忽略规则")


def _pattern(name: str) -> str:
    # Escape every gitignore metacharacter and whitespace, including trailing spaces.
    if "\n" in name or "\r" in name:
        raise ValueError("--local-ignore 不支持文件名中的换行符")
    return "/" + "".join("\\" + c if c in "\\*?[]!# \t" else c for c in name)


def prepare(plan, enabled: bool) -> None:
    """Add ignores to the ordinary plan so conflicts, undo and recovery stay atomic."""
    plan.local_ignore = enabled
    if not enabled and not (plan.previous or {}).get("local_ignore"):
        return
    managed = plan.managed
    outputs = set(plan.desired) | set(managed)
    guard(plan.root, outputs, enabling=enabled)
    for rel, record in managed.items():
        if record.get("kind") == "local-ignore" and snapshot(plan.root, rel) is None:
            raise ValueError(f"{rel} 同步后已手改（忽略文件已删除）")
    for rel in sorted(outputs):
        record = managed.get(rel)
        if record and record.get("kind") == "local-ignore":
            continue
        if rel.endswith("/.gitignore"):
            raise ValueError(f"{rel} 是来源中的忽略规则，不能作为本机忽略输出接管")
        if record and record.get("base") is not None:
            raise ValueError(f"{rel} 含人工原件，--local-ignore 拒绝修改或隐藏")
        if not record and snapshot(plan.root, rel) is not None:
            raise ValueError(f"{rel} 已有未归属文件或链接，--local-ignore 拒绝接管")
    if not enabled:
        return
    parents = defaultdict(set)
    for rel in plan.desired:
        path = Path(rel)
        parents[path.parent.as_posix()].add(path.name)
    for directory, names in sorted(parents.items()):
        rel = directory + "/.gitignore"
        original = snapshot(plan.root, rel)
        record = managed.get(rel)
        if original is not None and (not record or record.get("kind") != "local-ignore"):
            raise ValueError(f"{rel} 已有未归属忽略规则，拒绝修改或隐藏")
        value = TAG + "".join(_pattern(name) + "\n" for name in sorted(names | {".gitignore"})).encode()
        plan.put(rel, Blob(value, original.mode if original else 0o644))
        plan.ignores.add(rel)
    guard(plan.root, set(plan.desired) | set(managed))
