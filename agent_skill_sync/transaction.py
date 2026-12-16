"""Guard user-owned files, persist one undo point, and recover interrupted writes."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .files import PRIVATE, Blob, clean_parents, pack, replace, safe, snapshot, unpack

STATE = f"{PRIVATE}/state.json"
PENDING = f"{PRIVATE}/pending.json"
MANIFEST = ".agents/agents.json"
OUTPUT = re.compile(
    r"(?:agents/[^/]+\.md|(?:\.claude/agents|\.pi/agents|tools/agy-roles)/[^/]+\.md"
    r"|\.codex/agents/[^/]+\.toml|\.agents/agents\.json"
    r"|(?:\.claude|\.agents)/skills(?:/[^/]+)?|skills/[^/]+/.+"
    r"|\.(?:claude|agents)/skills/[^/]+/agents/openai\.yaml)"
)


def digest(blob: Blob | None) -> str | None:
    return blob.digest() if blob is not None else None


def encoded(obj: dict) -> Blob:
    return Blob((json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(), 0o600)


def _validate(root: Path, rel: str, blob: Blob | None = None) -> None:
    if not isinstance(rel, str) or not OUTPUT.fullmatch(rel):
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
    obj = _data(root, STATE)
    if obj is None:
        return None
    if not isinstance(obj.get("files"), dict) or not isinstance(obj.get("layout"), dict):
        raise ValueError(f"无效的同步记录 {STATE}")
    for rel, record in obj["files"].items():
        if not isinstance(record, dict) or not isinstance(record.get("hash"), str):
            raise ValueError(f"无效的文件记录 {rel}")
        _validate(root, rel, unpack(record.get("base")))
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

    def backup(self) -> dict:
        return {"path": self.rel, "before": pack(self.before), "after": digest(self.after)}


@dataclass
class Plan:
    root: Path
    previous: dict | None
    desired: dict[str, Blob] = field(default_factory=dict)
    merges: set[str] = field(default_factory=set)
    replicas: set[str] = field(default_factory=set)
    relocated: dict[str, str] = field(default_factory=dict)
    originals: dict[str, Blob | None] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    agents: list[str] = field(default_factory=list)
    changes: list[Change] = field(default_factory=list)
    after: dict | None = None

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
                conflicts.append(f"{rel}（已有独立目录，不能替换成文件或链接）")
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
                    source == "."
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
        if self.changes or (before != target and (before or records or source != ".")):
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


def undo_plan(root: Path) -> Plan:
    previous = state(root)
    saved = (previous or {}).get("undo")
    if not saved:
        raise ValueError("没有可撤销的同步记录")
    return Plan(
        root, previous, changes=_restore(root, saved["edits"], partial=False), after=saved["state"]
    )


def _empty_dirs(root: Path, dirs: list, changes: list[Change]) -> None:
    allowed = {str(p) for item in changes for p in Path(item.rel).parents if str(p) != "."}
    clean_parents(root, [d for d in dirs if d in allowed])


def _apply(root: Path, changes: list[Change], previous: dict | None, after: dict | None) -> None:
    private = safe(root, PRIVATE)
    if private.is_symlink():
        raise ValueError(f"拒绝将状态写入链接 {PRIVATE}")
    private.mkdir(mode=0o700, exist_ok=True)
    if not snapshot(root, f"{PRIVATE}/.gitignore"):
        replace(root, f"{PRIVATE}/.gitignore", Blob(b"*\n", 0o600))
    if state(root) != previous:
        raise ValueError("同步记录发生变化，请重新执行")
    new_state = encoded(after) if after else None
    newly_created = _missing(root, changes)
    journal = {
        "version": 1,
        "before": digest(snapshot(root, STATE)),
        "after": digest(new_state),
        "edits": [c.backup() for c in changes],
        "dirs": newly_created,
    }
    replace(root, PENDING, encoded(journal))
    written = []
    try:
        for edit in changes:
            if snapshot(root, edit.rel) != edit.before:
                raise ValueError(f"同步期间文件已变化 {edit.rel}")
            replace(root, edit.rel, edit.after)
            written.append(edit)
        replace(root, STATE, new_state)
    except BaseException:
        if digest(snapshot(root, STATE)) == journal["before"]:
            for item in _restore(root, [e.backup() for e in written], partial=False):
                replace(root, item.rel, item.after)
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
    count = 0
    if current == journal["before"]:
        changes = _restore(root, journal["edits"], partial=True)
        for item in changes:
            replace(root, item.rel, item.after)
        _empty_dirs(root, journal["dirs"], changes)
        count = len(changes)
    elif current != journal["after"]:
        raise ValueError("状态记录已变化，拒绝覆盖")
    replace(root, PENDING, None)
    return count
