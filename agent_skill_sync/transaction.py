"""Guard user-owned files, persist one undo point, and recover interrupted writes."""

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .files import PRIVATE, Blob, clean_parents, pack, replace, safe, snapshot, unpack

STATE = f"{PRIVATE}/state.json"
PENDING = f"{PRIVATE}/pending.json"
MANIFEST = ".agents/agents.json"
OUTPUT = re.compile(
    r"(?:agents/[^/]+\.md|(?:\.claude/agents|\.pi/agents|\.opencode/agents|tools/agy-roles)/[^/]+\.md"
    r"|\.codex/agents/[^/]+\.toml|\.agents/agents\.json"
    r"|(?:\.claude|\.agents)/skills(?:/[^/]+)?|skills/[^/]+/.+"
    r"|\.(?:claude|agents)/skills/[^/]+/agents/openai\.yaml)"
)
IGNORE = re.compile(
    r"(?:agents|\.(?:claude|agents)(?:/skills)?|\.(?:claude|codex|pi|opencode)/agents|tools/agy-roles"
    r"|skills/[^/]+(?:/[^/]+)*|\.(?:claude|agents)/skills/[^/]+/agents)/\.gitignore"
)


def digest(blob: Blob | None) -> str | None:
    return blob.digest() if blob is not None else None


def encoded(obj: dict) -> Blob:
    return Blob((json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(), 0o600)


def _validate(root: Path, rel: str, blob: Blob | None = None) -> None:
    if not isinstance(rel, str) or not (OUTPUT.fullmatch(rel) or IGNORE.fullmatch(rel)):
        raise ValueError(f"不是可管理的输出路径 {rel!r}")
    path = safe(root, rel)
    if blob and blob.link:
        if not re.fullmatch(r"\.(claude|agents)/skills(/[^/]+)?", rel):
            raise ValueError(f"非法链接 {rel}")
        link = os.fsdecode(blob.data)
        target = Path(os.path.normpath(path.parent / link))
        child = path.name if rel.count("/") == 2 else ""
        if os.path.isabs(link) or target not in (
            root / "skills" / child,
            root / ".claude/skills" / child,
            root / ".agents/skills" / child,
        ):
            raise ValueError(f"非法链接目标 {rel}")


def _data(root: Path, name: str) -> dict | None:
    blob = snapshot(root, name)
    if blob is None:
        return None
    obj = json.loads(blob.as_text(name))
    if not isinstance(obj, dict) or obj.get("version") != 1:
        raise ValueError(f"状态文件损坏或版本不支持 {name}")
    return obj


def state(root: Path) -> dict | None:
    if snapshot(root, PENDING):
        raise ValueError(f"上次写入中断，请先执行 recover {root}")
    return _read_state(root)


def _read_state(root: Path) -> dict | None:
    """Read and validate state, including while recovering an interrupted write."""
    obj = _data(root, STATE)
    if obj is None:
        return None
    if not isinstance(obj.get("files"), dict) or not isinstance(obj.get("layout"), dict):
        raise ValueError(f"无效的同步记录 {STATE}")
    for rel, record in obj["files"].items():
        if not isinstance(record, dict) or not isinstance(record.get("hash"), str):
            raise ValueError(f"无效的文件记录 {rel}")
        _validate(root, rel, unpack(record.get("base")))
        if record.get("kind") == "local-ignore":
            if (
                not IGNORE.fullmatch(rel)
                or record.get("base") is not None
                or obj.get("local_ignore") is not True
            ):
                raise ValueError(f"无效的本机忽略记录 {rel}")
        elif not OUTPUT.fullmatch(rel):
            raise ValueError(f"忽略文件缺少归属记录 {rel}")
    if "local_ignore" in obj and type(obj["local_ignore"]) is not bool:
        raise ValueError("无效的本机忽略策略")
    return obj


@dataclass
class Change:
    rel: str
    before: Blob | None
    after: Blob | None

    @property
    def action(self) -> str:
        if self.after is None:
            return "remove"
        return "create" if self.before is None else "update"

    def apply(self, root: Path) -> None:
        # A Git check or a preceding write may have taken place since the initial snapshot.
        if snapshot(root, self.rel) != self.before:
            raise ValueError(f"同步期间文件已变化 {self.rel}")
        replace(root, self.rel, self.after)

    def backup(self) -> dict:
        return {"path": self.rel, "before": pack(self.before), "after": digest(self.after)}


@dataclass
class Plan:
    root: Path
    previous: dict | None
    desired: dict[str, Blob] = field(default_factory=dict)
    merges: set[str] = field(default_factory=set)
    replicas: set[str] = field(default_factory=set)
    ignores: set[str] = field(default_factory=set)
    local_ignore: bool = False
    relocated: dict[str, str] = field(default_factory=dict)
    originals: dict[str, Blob | None] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    after: dict | None = None
    preflight: list[Callable[[], None]] = field(default_factory=list, repr=False)

    @property
    def managed(self) -> dict:
        records = (self.previous or {}).get("files", {})
        if not self.relocated:
            return records
        return {self.relocated.get(rel, rel): record for rel, record in records.items()}

    def original(self, rel: str) -> Blob | None:
        """Use the pre-sync document when regenerating a merged policy or manifest."""
        if rel in self.managed:
            return unpack(self.managed[rel].get("base"))
        if rel not in self.originals:
            self.originals[rel] = snapshot(self.root, rel)
        return self.originals[rel]

    def put(self, rel: str, value: Blob, *, merge: bool = False, replica: bool = False) -> None:
        _validate(self.root, rel, value)
        if rel in self.desired:
            raise ValueError(f"两份来源指向同一路径 {rel}")
        self.desired[rel] = value
        if merge:
            self.merges.add(rel)
        if replica:
            self.replicas.add(rel)

    def finish(self, source: str, layout: dict) -> None:
        records = {}
        conflicts = []
        managed = self.managed
        for rel in sorted(self.desired.keys() | managed.keys()):
            path = safe(self.root, rel)
            if not path.is_symlink() and path.is_dir():
                reason = "已有独立目录，不能替换成文件或链接"
                if rel in managed and (self.previous or {}).get("local_ignore"):
                    reason += (
                        "。请先将目录备份到项目外，恢复原文件或链接，再执行 sync --no-local-ignore"
                    )
                conflicts.append(f"{rel}（{reason}）")
                continue
            current = snapshot(self.root, rel)
            old = managed.get(rel)
            if rel in self.originals and self.originals[rel] != current:
                conflicts.append(f"{rel}（检查期间已变化）")
                continue
            value = self.desired.get(rel)
            if old and current and current.digest() != old["hash"]:
                # Fast-forward checkout of a local source updates marked replicas together.
                # Refresh the record only when bytes and executable bits still match exactly.
                if (
                    not self.local_ignore
                    and not (self.previous or {}).get("local_ignore")
                    and source == "."
                    and (self.previous or {}).get("source", ".") == "."
                    and old.get("base") is None
                    and rel in self.replicas
                    and value is not None
                    and not current.link
                    and not value.link
                    and current.data == value.data
                    and current.mode & 0o111 == value.mode & 0o111
                ):
                    records[rel] = {"hash": current.digest()}
                    continue
                conflicts.append(f"{rel}（同步后已手改）")
                continue
            base = unpack(old.get("base")) if old else current
            if value is not None:
                # A Git checkout keeps the executable bit but may change the local umask.
                # Only explicitly marked, byte-identical generated files can be reclaimed.
                if (
                    current
                    and not current.link
                    and rel in self.replicas
                    and current.mode & 0o111 == value.mode & 0o111
                ):
                    value = Blob(value.data, current.mode)
                if not old and current is not None:
                    if current == value:
                        if rel in self.replicas:
                            records[rel] = {"hash": current.digest()}
                        continue
                    if rel not in self.merges:
                        conflicts.append(f"{rel}（已有同名文件或链接）")
                        continue
                records[rel] = {"hash": value.digest()}
                if rel in self.ignores:
                    records[rel]["kind"] = "local-ignore"
                if base is not None:
                    records[rel]["base"] = pack(base)
            else:
                value = base if current is not None else None
            if current != value:
                self.changes.append(Change(rel, current, value))
        if conflicts:
            raise ValueError("已保留原文件，整个项目未同步\n  " + "\n  ".join(conflicts))
        before = {k: v for k, v in (self.previous or {}).items() if k != "undo"}
        target = {"version": 1, "source": source, "layout": layout, "files": records}
        if self.local_ignore:
            target["local_ignore"] = True
        if self.changes or (
            before != target and (before or records or source != "." or self.local_ignore)
        ):
            target["dirs"] = sorted(set(before.get("dirs", [])) | set(_missing(self.root, self.changes)))
            if not self.changes and target == before:
                self.after = self.previous
                return
            target["undo"] = {"state": before or None, "edits": [c.backup() for c in self.changes]}
            self.after = target
        else:
            self.after = self.previous

    @property
    def pending(self) -> bool:
        return bool(self.changes) or self.previous != self.after

    def commit(self) -> None:
        for check in self.preflight:
            check()
        if self.pending:
            _apply(self.root, self.changes, self.previous, self.after)

    def report(self) -> dict:
        return {
            "target": str(self.root),
            "skills": self.skills,
            "agents": self.agents,
            "pending": self.pending,
            "changes": [{"action": c.action, "path": c.rel} for c in self.changes],
            "warnings": list(dict.fromkeys(self.warnings)),
        }


def _missing(root: Path, changes: list[Change]) -> list[str]:
    missing = set()
    for edit in changes:
        if edit.after is None:
            continue
        for parent in safe(root, edit.rel).parents:
            if parent == root or parent.exists():
                break
            missing.add(parent.relative_to(root).as_posix())
    return sorted(missing)


def _restore(root: Path, edits: list[dict], *, partial: bool) -> list[Change]:
    changes = []
    for item in reversed(edits):
        rel, old = item["path"], unpack(item["before"])
        _validate(root, rel, old)
        current = snapshot(root, rel)
        if partial and current == old:
            continue
        if digest(current) != item["after"]:
            raise ValueError(f"{rel} 已被修改，拒绝覆盖，请先检查")
        changes.append(Change(rel, current, old))
    return changes


def _guard_ignored(root: Path, edited: set[str], previous: dict | None, target: dict | None) -> None:
    from .local_ignore import guard

    enabled = bool((target or {}).get("local_ignore"))
    records = (target or {}).get("files", {})
    paths = edited | records.keys() | (previous or {}).get("files", {}).keys()
    guard(root, paths, enabling=enabled)
    if enabled:
        # Restoring an ignore rule can hide a file that was never in the undo log.
        for rel in sorted(records.keys() - edited):
            if digest(snapshot(root, rel)) != records[rel]["hash"]:
                raise ValueError(f"{rel} 已变化，拒绝恢复可能隐藏手写文件的忽略规则")


def _guard_rollback(root: Path, changes: list[Change]) -> None:
    # Only re-enable the old policy if rollback actually puts an ignore file back.
    restores_rules = any(c.after is not None and c.rel.endswith("/.gitignore") for c in changes)
    target = _read_state(root) if restores_rules else None
    _guard_ignored(root, {c.rel for c in changes}, None, target)


def undo_plan(root: Path) -> Plan:
    previous = state(root)
    saved = (previous or {}).get("undo")
    if not saved:
        raise ValueError("没有可撤销的同步记录")
    if previous.get("local_ignore") or (saved.get("state") or {}).get("local_ignore"):
        _guard_ignored(root, {item["path"] for item in saved["edits"]}, previous, saved["state"])
    return Plan(
        root, previous, changes=_restore(root, saved["edits"], partial=False), after=saved["state"]
    )


def _empty_dirs(root: Path, dirs: list, changes: list[Change]) -> None:
    allowed = {str(p) for item in changes for p in Path(item.rel).parents if str(p) != "."}
    clean_parents(root, [d for d in dirs if d in allowed])


def _apply(root: Path, changes: list[Change], previous: dict | None, after: dict | None) -> None:
    if (previous or {}).get("local_ignore") or (after or {}).get("local_ignore"):
        _guard_ignored(root, {c.rel for c in changes}, previous, after)
    if state(root) != previous:
        raise ValueError("同步记录发生变化，请重新执行")
    for edit in changes:
        if snapshot(root, edit.rel) != edit.before:
            raise ValueError(f"同步期间文件已变化 {edit.rel}")
    private = safe(root, PRIVATE)
    if private.is_symlink():
        raise ValueError(f"拒绝将状态写入链接 {PRIVATE}")
    private.mkdir(mode=0o700, exist_ok=True)
    if not snapshot(root, f"{PRIVATE}/.gitignore"):
        replace(root, f"{PRIVATE}/.gitignore", Blob(b"*\n", 0o600))
    new_state = encoded(after) if after else None
    newly_created = _missing(root, changes)
    journal = {
        "version": 1,
        "before": digest(snapshot(root, STATE)),
        "after": digest(new_state),
        "edits": [c.backup() for c in changes],
        "dirs": newly_created,
    }
    if (previous or {}).get("local_ignore") or (after or {}).get("local_ignore"):
        journal["local_ignore"] = True
    replace(root, PENDING, encoded(journal))
    written = []
    try:
        for edit in changes:
            edit.apply(root)
            written.append(edit)
        replace(root, STATE, new_state)
    except BaseException:
        if digest(snapshot(root, STATE)) == journal["before"]:
            rollback = _restore(root, [e.backup() for e in written], partial=False)
            if journal.get("local_ignore"):
                _guard_rollback(root, rollback)
            for item in rollback:
                item.apply(root)
            clean_parents(root, newly_created)
            replace(root, PENDING, None)
        raise
    replace(root, PENDING, None)
    _empty_dirs(root, (previous or {}).get("dirs", []), [c for c in changes if c.after is None])


def recover(root: Path) -> int:
    journal = _data(root, PENDING)
    if not journal:
        return 0
    current = digest(snapshot(root, STATE))
    if current not in (journal["before"], journal["after"]):
        raise ValueError("状态记录已变化，拒绝覆盖")
    changes = _restore(root, journal["edits"], partial=True) if current == journal["before"] else []
    if journal.get("local_ignore"):
        _guard_rollback(root, changes)
    for item in changes:
        item.apply(root)
    if changes:
        _empty_dirs(root, journal["dirs"], changes)
    replace(root, PENDING, None)
    return len(changes)
