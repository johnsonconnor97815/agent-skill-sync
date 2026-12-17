"""Construct the complete target plan before modifying any client directory."""

import json
import os
import re
from pathlib import Path

from .files import Blob, safe
from .local_ignore import prepare
from .metadata import manual_policy
from .role_collisions import protect
from .source import POLICY_TAG, Library
from .transaction import MANIFEST, Plan, state


def _unique(items: list[tuple]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"{MANIFEST} 中存在重复字段 {key}")
        result[key] = value
    return result


def _manifest(plan: Plan) -> None:
    old = plan.original(MANIFEST)
    data = json.loads(old.as_text(MANIFEST), object_pairs_hook=_unique) if old else {}
    if not isinstance(data, dict) or not isinstance(data.setdefault("entries", []), list):
        raise ValueError(f"{MANIFEST} 需要包含 entries 数组")
    for entry in data["entries"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError(f"{MANIFEST} 中的条目缺少 path 字段")
        if os.path.normpath(entry["path"]) == "tools/agy-roles":
            if entry.keys() != {"path"}:
                raise ValueError(f"{MANIFEST} 已对 tools/agy-roles 设置筛选条件，请先处理冲突")
            # Include an already-satisfied manual manifest in ownership checks too.
            plan.put(MANIFEST, old, merge=True)
            return
    data["entries"].append({"path": "tools/agy-roles"})
    content = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
    plan.put(MANIFEST, Blob(content, old.mode if old else 0o644), merge=True)


def _links(plan: Plan, directory: str) -> None:
    for entry in (".agents/skills", ".claude/skills"):
        if entry == directory:
            continue
        path = safe(plan.root, entry)
        if not path.is_symlink() and path.is_dir():
            for name in plan.skills:
                item = f"{entry}/{name}"
                link = os.path.relpath(f"{directory}/{name}", entry)
                plan.put(item, Blob.symlink(link))
        else:
            plan.put(entry, Blob.symlink("../" + directory))
    if safe(plan.root, ".agents/skills.json").exists():
        plan.warnings.append("已保留现有 .agents/skills.json，请核对是否重复发现同名 Skill")
    for rel in (".pi/skills", ".codex/skills"):
        extra = safe(plan.root, rel)
        if extra.is_symlink() or (extra.is_dir() and any((extra / n).exists() for n in plan.skills)):
            plan.warnings.append(f"已有 {rel}，客户端可能重复发现同名 Skill")


def _skills(plan: Plan, library: Library, local: bool) -> None:
    if local:
        plan.relocated = library.moved_policies
    directory = library.layout["skills"] if local else "skills"
    plan.skills = sorted(library.skills)
    if plan.skills or local:
        _links(plan, directory)
    if not local:
        for rel, obj in library.files.items():
            name, path = rel.split("/", 1)
            if path == "agents/openai.yaml" and library.skills[name]:
                continue
            if (
                library.layout["skills"] != "skills"
                and path.endswith(".py")
                and re.search(rb"\.resolve\(\)\.parents\[4\]", obj.data)
            ):
                plan.warnings.append(f"{rel} 按原目录深度找仓库根，迁移后需核对")
            plan.put(f"{directory}/{rel}", obj)
    for name, manual in library.skills.items():
        if not manual:
            continue
        rel = f"{name}/agents/openai.yaml"
        target = f"{directory}/{rel}"
        merge = local or rel not in library.files
        original = plan.original(target) if merge else library.files.get(rel)
        if original and original.link:
            raise ValueError(f"策略不允许使用链接 {target}")
        value = manual_policy(original.data if original else None, target)
        if not original or value != original.data:
            value = POLICY_TAG + value
        pure_policy = value == POLICY_TAG + manual_policy(None, target)
        plan.put(
            target, Blob(value, original.mode if original else 0o644), merge=merge, replica=pure_policy
        )


def _agents(plan: Plan, library: Library, local: bool) -> None:
    plan.agents = sorted(Path(p).stem for p in library.roles if not p.startswith("_"))
    if not local:
        for file, value in library.roles.items():
            plan.put("agents/" + file, value)
    if not plan.agents:
        return
    for rel, data in library.rendered.items():
        if local and library.layout["agents"] == ".claude/agents" and rel.startswith(".claude/agents/"):
            continue
        marker = b"# Managed by agent-skill-sync\n"
        if rel.endswith(".toml"):
            data = marker + data
        else:
            if not data.startswith(b"---\n"):
                raise ValueError(f"角色配置头不完整 {rel}")
            data = b"---\n" + marker + data[4:]
        plan.put(rel, Blob(data), replica=True)
    _manifest(plan)


def make_plan(root: Path, library: Library, *, local_ignore: bool | None = None) -> Plan:
    local = root == library.root
    binding = "." if local else str(library.root)
    previous = state(root)
    if previous:
        if previous["source"] != binding:
            raise ValueError(f"项目已绑定来源 {previous['source']}，请沿用原来源，或先检查并撤销原同步")
        for kind, old in previous["layout"].items():
            if library.layout.get(kind) != old:
                raise ValueError(f"原来的 {old}/ 已丢失或被替换，为防止误删已停止同步")
    if not local:
        for base in library.layout.values():
            if root.is_relative_to(library.root / base):
                raise ValueError(f"目标项目不能放在来源 {base}/ 内")
        protected = ["agents", "skills", ".agents", ".claude", ".codex", ".pi", "tools/agy-roles"]
        outputs = library.rendered.keys() | (previous or {}).get("files", {}).keys()
        if any(rel.startswith(".opencode/agents/") for rel in outputs):
            protected.append(".opencode/agents")
        for base in protected:
            if library.root.is_relative_to(root / base):
                raise ValueError(f"来源不能放在目标的 {base}/ 内")
    plan = Plan(root, previous, warnings=list(library.warnings))
    if "skills" in library.layout:
        _skills(plan, library, local)
    if "agents" in library.layout:
        _agents(plan, library, local)
    prepare(plan, (previous or {}).get("local_ignore", False) if local_ignore is None else local_ignore)
    plan.finish(binding, library.layout)
    protect(plan)
    return plan


def initialize(root: Path, dry_run: bool = False) -> list[str]:
    changes = []
    for kind in ("skills", "agents"):
        options = [kind, ".claude/" + kind]
        if kind == "skills":
            options.append(".agents/skills")
        if not any(safe(root, rel).is_dir() for rel in options):
            if (root / kind).is_symlink() or (root / kind).exists():
                raise ValueError(f"无法创建 {kind}/，原路径已存在")
            changes.append(kind)
    if not dry_run:
        for kind in changes:
            (root / kind).mkdir()
    return changes
