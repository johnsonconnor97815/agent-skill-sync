from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from ruamel.yaml.comments import CommentedMap
from supagents.config import DEFAULT_TARGETS
from supagents.render import render

from .metadata import parse_markdown

__all__ = ["render_agents"]

_TARGET_OUTPUT_TEMPLATES: dict[str, str] = {
    "CLAUDE": ".claude/agents/{name}.md",
    "CODEX": ".codex/agents/{name}.toml",
    "PI": ".pi/agents/{name}.md",
    "AGY": "tools/agy-roles/{name}.md",
    "OPENCODE": ".opencode/agents/{name}.md",
}

_ROLE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_ROLE_FILENAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*\.md$")
_TEMPLATE_FILENAME_RE = re.compile(r"^_[a-z0-9][a-z0-9_-]*\.md$")

_BODY_SLOT = "{{BODY}}"
_FORBIDDEN_OVERRIDE_KEYS = frozenset({"name", "description", "developer_instructions"})
_FORBIDDEN_OUTPUT_PATH_KEYS = frozenset(
    {"output", "output_path", "outputpath", "project_path", "global_path"}
)

_PI_TOOL_MAP: dict[str, str] = {
    "Read": "read",
    "Grep": "grep",
    "Glob": "find",
    "Bash": "bash",
    "Edit": "edit",
    "Write": "write",
}
_PI_TOOL_ORDER: tuple[str, ...] = ("read", "grep", "find", "bash", "edit", "write")
_PI_READONLY_ORDER: tuple[str, ...] = ("read", "grep", "find")

_AGY_TOOL_MAP: dict[str, str] = {
    "Read": "read_file",
    "Grep": "read_file",
    "Glob": "read_file",
    "Bash": "run_command",
    "Edit": "edit_file",
    "Write": "write_file",
    "WebSearch": "search_web",
}
_AGY_TOOL_ORDER: tuple[str, ...] = (
    "read_file",
    "run_command",
    "edit_file",
    "write_file",
    "search_web",
)
_AGY_LOCAL_ORDER: tuple[str, ...] = (
    "read_file",
    "run_command",
    "edit_file",
    "write_file",
)
_AGY_READONLY_ORDER: tuple[str, ...] = ("read_file",)
_AGY_MODELS = frozenset({"inherit", "flash", "pro"})
_AGY_COMMAND_EXECUTION_POLICIES = frozenset({"off", "auto", "eager", "sandbox"})

_CLAUDE_WRITE_TOOLS = frozenset({"Write", "Edit", "NotebookEdit", "MultiEdit"})
_CLAUDE_SHELL_TOOLS = frozenset({"Bash"})
_CLAUDE_MUTATING_TOOLS = _CLAUDE_WRITE_TOOLS | _CLAUDE_SHELL_TOOLS


@dataclass(frozen=True, slots=True)
class _ParsedDoc:
    filename: str
    is_template: bool
    extends: tuple[str, ...]
    frontmatter: dict[str, Any]
    body: str


def _validate_filename(filename: Any) -> bool:
    if not isinstance(filename, str) or not filename:
        raise ValueError(f"非法角色文件名: {filename!r}")
    if filename != filename.strip() or "/" in filename or "\\" in filename or "\0" in filename or ".." in filename:
        raise ValueError(f"{filename}: 不允许路径或越界文件名")
    if filename.startswith("_"):
        if not _TEMPLATE_FILENAME_RE.match(filename):
            raise ValueError(f"{filename}: 非法模板文件名，仅支持 _[a-z0-9][a-z0-9_-]*.md")
        return True
    if not _ROLE_FILENAME_RE.match(filename):
        raise ValueError(f"{filename}: 非法角色文件名，仅支持 [a-z0-9][a-z0-9_-]*.md")
    return False


def _to_plain_value(value: Any, source: str) -> Any:
    if isinstance(value, Mapping):
        plain: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{source}: 配置头映射键必须为字符串，收到 {key!r}")
            plain[key] = _to_plain_value(item, source)
        return plain
    if isinstance(value, list):
        return [_to_plain_value(item, source) for item in value]
    return deepcopy(value)


def _parse_extends(raw: Any, source: str) -> tuple[str, ...]:
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, list) and raw and all(isinstance(item, str) for item in raw):
        items = raw
    else:
        raise ValueError(f"{source}: 字段 extends 必须是模板名字符串或非空字符串列表")

    refs: list[str] = []
    for item in items:
        if not item or item != item.strip() or "/" in item or "\\" in item or "\0" in item or ".." in item:
            raise ValueError(f"{source}: 字段 extends 包含非法或越界模板引用 {item!r}")
        normalized = item if item.endswith(".md") else f"{item}.md"
        if not _TEMPLATE_FILENAME_RE.match(normalized):
            raise ValueError(f"{source}: 字段 extends 只能引用 _*.md 模板，收到 {item!r}")
        refs.append(normalized)
    return tuple(refs)


def _validate_target_block(source: str, target: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{source}: 目标块 {target} 必须是键值对映射")
    block: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ValueError(f"{source}: 目标块 {target} 的字段名必须为字符串")
        key_lower = key.lower()
        if key in _FORBIDDEN_OVERRIDE_KEYS:
            raise ValueError(f"{source}: 目标块 {target} 禁止覆盖字段 {key!r}")
        if key_lower in _FORBIDDEN_OUTPUT_PATH_KEYS:
            raise ValueError(f"{source}: 目标块 {target} 禁止覆盖输出路径字段 {key!r}")
        if key.isupper():
            raise ValueError(f"{source}: 目标块 {target} 不允许大写指令字段 {key!r}")
        block[key] = _to_plain_value(value, source)
    return _validate_target_override_fields(source, target, block)


def _parse_source_doc(filename: str, text: Any) -> _ParsedDoc:
    is_template = _validate_filename(filename)
    if not isinstance(text, str):
        raise ValueError(f"{filename}: 角色内容必须是 UTF-8 字符串")

    try:
        raw_fm, raw_body = parse_markdown(text, filename)
    except ValueError as exc:
        msg = str(exc)
        if filename in msg:
            raise
        raise ValueError(f"{filename}: {msg}") from exc
    except Exception as exc:
        raise ValueError(f"{filename}: 解析 Markdown 失败: {exc}") from exc

    if not isinstance(raw_fm, Mapping):
        raise ValueError(f"{filename}: YAML 配置头必须是映射")
    if not isinstance(raw_body, str):
        raise ValueError(f"{filename}: Markdown 正文必须是字符串")

    extends: tuple[str, ...] = ()
    frontmatter: dict[str, Any] = {}
    for key, value in raw_fm.items():
        if not isinstance(key, str):
            raise ValueError(f"{filename}: 配置头字段名必须为字符串，收到 {key!r}")
        if key == "extends":
            extends = _parse_extends(value, filename)
            continue
        if key == "developer_instructions":
            raise ValueError(f"{filename}: 禁止覆盖字段 'developer_instructions'")
        if key.lower() in _FORBIDDEN_OUTPUT_PATH_KEYS:
            raise ValueError(f"{filename}: 禁止覆盖输出路径字段 {key!r}")
        if key.isupper():
            if key not in _TARGET_OUTPUT_TEMPLATES:
                raise ValueError(f"{filename}: 不支持的大写目标块 {key!r}")
            frontmatter[key] = _validate_target_block(filename, key, value)
            continue
        frontmatter[key] = _to_plain_value(value, filename)

    body = raw_body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if is_template and body.count(_BODY_SLOT) > 1:
        raise ValueError(f"{filename}: 模板正文最多包含一个 {_BODY_SLOT} 占位符")

    return _ParsedDoc(
        filename=filename,
        is_template=is_template,
        extends=extends,
        frontmatter=frontmatter,
        body=body,
    )


def _merge_mappings(base: Mapping[str, Any], child: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = deepcopy(dict(base))
    for key, value in child.items():
        if key in merged and isinstance(merged[key], Mapping) and isinstance(value, Mapping):
            merged[key] = _merge_mappings(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def _merge_bodies(base_body: str, child_body: str, *, source: str, is_template: bool) -> str:
    base_non_empty = bool(base_body.strip())
    child_non_empty = bool(child_body.strip())
    if not base_non_empty:
        return child_body if child_non_empty else ""
    if _BODY_SLOT not in base_body:
        if not child_non_empty:
            return base_body
        return f"{base_body}\n\n{child_body}"
    if not child_non_empty:
        if not is_template:
            raise ValueError(f"{source}: 模板包含 {_BODY_SLOT} 占位符，角色正文不能为空")
        return base_body
    if is_template and _BODY_SLOT not in child_body:
        return base_body.replace(_BODY_SLOT, f"{child_body}\n\n{_BODY_SLOT}").strip("\n")
    return base_body.replace(_BODY_SLOT, child_body).strip("\n")


def _resolve_doc(doc: _ParsedDoc, docs: Mapping[str, _ParsedDoc]) -> tuple[dict[str, Any], str]:
    if not doc.extends:
        return deepcopy(doc.frontmatter), doc.body

    ordered_ancestors: list[_ParsedDoc] = []
    seen: set[str] = set()

    def visit(ref: str, visiting: tuple[str, ...]) -> None:
        if ref in visiting:
            cycle = " -> ".join((*visiting, ref))
            raise ValueError(f"{doc.filename}: 字段 extends 存在循环继承: {cycle}")
        if ref not in docs:
            raise ValueError(f"{doc.filename}: 字段 extends 引用了未知模板 {ref!r}")
        if ref in seen:
            return
        ancestor = docs[ref]
        next_visiting = (*visiting, ref)
        for parent_ref in ancestor.extends:
            visit(parent_ref, next_visiting)
        seen.add(ref)
        ordered_ancestors.append(ancestor)

    root_visiting = (doc.filename,)
    for ref in doc.extends:
        visit(ref, root_visiting)

    merged_fm: dict[str, Any] = {}
    merged_body = ""
    for ancestor in ordered_ancestors:
        merged_fm = _merge_mappings(merged_fm, ancestor.frontmatter)
        merged_body = _merge_bodies(
            merged_body,
            ancestor.body,
            source=doc.filename,
            is_template=True,
        )
    merged_fm = _merge_mappings(merged_fm, doc.frontmatter)
    merged_body = _merge_bodies(
        merged_body,
        doc.body,
        source=doc.filename,
        is_template=doc.is_template,
    )
    return merged_fm, merged_body


def _parse_claude_tool_list(raw: Any, source: str, field: str) -> list[str]:
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")]
        if not parts or any(not part for part in parts):
            raise ValueError(f"{source}: 字段 {field} 必须是非空逗号分隔工具列表")
        return list(dict.fromkeys(parts))
    if isinstance(raw, list):
        if not raw:
            raise ValueError(f"{source}: 字段 {field} 不能为空列表")
        items: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"{source}: 字段 {field} 列表元素必须是非空字符串")
            items.append(item.strip())
        return list(dict.fromkeys(items))
    raise ValueError(f"{source}: 字段 {field} 必须是逗号分隔字符串或字符串列表")


def _base_tool_name(tool: str) -> str:
    return tool.split("(", 1)[0].strip()


def _dedup_preserve(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _normalize_pi_tools_override(raw: Any, source: str) -> str:
    if isinstance(raw, str):
        if not raw.strip():
            raise ValueError(f"{source}: 字段 PI.tools 不能为空字符串")
        return raw.strip()
    if isinstance(raw, list) and raw and all(isinstance(item, str) and item.strip() for item in raw):
        return ",".join(_dedup_preserve([item.strip() for item in raw]))
    raise ValueError(f"{source}: 字段 PI.tools 必须是非空字符串或非空字符串列表")


def _normalize_agy_tools_override(raw: Any, source: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise ValueError(f"{source}: 字段 AGY.tools 必须是字符串列表")
    return _dedup_preserve([item.strip() for item in raw])


def _validate_target_override_fields(source: str, target: str, override: dict[str, Any]) -> dict[str, Any]:
    normalized = deepcopy(override)
    if "model" in normalized:
        raw_model = normalized["model"]
        if not isinstance(raw_model, str) or not raw_model.strip():
            raise ValueError(f"{source}: 字段 {target}.model 必须为非空字符串")
        if target == "OPENCODE" and not re.fullmatch(r"[^/#]+/[^#]+(?:#[^#]+)?", raw_model):
            raise ValueError(f"{source}: OPENCODE.model 需要 provider/model 或 provider/model#variant")
        if target == "AGY" and raw_model not in _AGY_MODELS:
            raise ValueError(
                f"{source}: 字段 AGY.model 不支持 {raw_model!r}，仅允许 inherit、flash、pro"
            )
    if target == "OPENCODE":
        if (
            set(normalized) - {"mode", "model", "permissions"}
            or normalized.get("mode", "subagent") != "subagent"
        ):
            raise ValueError(f"{source}: OPENCODE 只支持 mode: subagent、model 和 permissions")
        rules = normalized.get("permissions")
        default = {"action": "*", "resource": "*", "effect": "deny"}
        if not isinstance(rules, list) or not rules or rules[0] != default:
            raise ValueError(f"{source}: OPENCODE.permissions 首条必须拒绝所有操作 (* / * / deny)")
        for rule in rules:
            if (
                not isinstance(rule, dict)
                or rule.keys() != default.keys()
                or not all(isinstance(v, str) and v.strip() == v and v for v in rule.values())
                or rule["effect"] not in ("allow", "ask", "deny")
                or (rule["effect"] != "deny" and any(c in rule["action"] for c in "*?"))
            ):
                raise ValueError(
                    f"{source}: OPENCODE.permissions 需要有效的 action、resource、effect，放行须指明操作"
                )
    elif target == "PI":
        if "advertise" in normalized and type(normalized["advertise"]) is not bool:
            raise ValueError(f"{source}: 字段 PI.advertise 必须是布尔值")
        if "tools" in normalized:
            normalized["tools"] = _normalize_pi_tools_override(normalized["tools"], source)
    elif target == "AGY":
        for bool_field in ("mainAgent", "subagent", "excludeDefaultComponents"):
            if bool_field in normalized and type(normalized[bool_field]) is not bool:
                raise ValueError(f"{source}: 字段 AGY.{bool_field} 必须是布尔值")
        if "commandExecutionPolicy" in normalized:
            policy = normalized["commandExecutionPolicy"]
            if not isinstance(policy, str) or policy not in _AGY_COMMAND_EXECUTION_POLICIES:
                raise ValueError(
                    f"{source}: 字段 AGY.commandExecutionPolicy 不支持 {policy!r}，"
                    "仅允许 off、auto、eager、sandbox"
                )
        if "tools" in normalized:
            normalized["tools"] = _normalize_agy_tools_override(normalized["tools"], source)
    return normalized


def _check_opencode_access(source: str, config: dict[str, Any], rules: list[dict[str, str]]) -> None:
    """For a read-only role, even an 'ask' rule must stay within the allowed tools."""
    tools = _parse_claude_tool_list(config["tools"], source, "tools") if "tools" in config else None
    blocked = (
        _parse_claude_tool_list(config["disallowedTools"], source, "disallowedTools")
        if "disallowedTools" in config
        else []
    )
    denied = {_base_tool_name(tool) for tool in blocked}
    read_actions = {"Read": "read", "Grep": "grep", "Glob": "glob"}
    allowed = {_base_tool_name(tool) for tool in tools or ()} - denied
    readonly_list = tools is not None and allowed <= read_actions.keys()
    if not (readonly_list or denied & _CLAUDE_WRITE_TOOLS):
        return
    permitted = {
        action
        for tool, action in read_actions.items()
        if (tools is None or tool in tools) and tool not in denied
    }
    if any(rule["effect"] != "deny" and rule["action"] not in permitted for rule in rules):
        raise ValueError(f"{source}: OPENCODE.permissions 超出源角色的只读工具范围")


def _derive_target_tools(
    *,
    source: str,
    target: str,
    claude_tools: list[str] | None,
    disallowed_tools: list[str],
    is_readonly_source: bool,
    tool_map: Mapping[str, str],
    canonical_order: tuple[str, ...],
    fallback_order: tuple[str, ...],
    readonly_order: tuple[str, ...],
    warnings: list[str],
) -> list[str]:
    disallowed_exact = set(disallowed_tools)
    disallowed_bases = {_base_tool_name(tool) for tool in disallowed_tools}
    disallowed_mapped = {tool_map[base] for base in disallowed_bases if base in tool_map}

    if claude_tools is not None:
        mapped: set[str] = set()
        omitted_readonly: list[str] = []
        unmapped: list[str] = []
        omitted_by_disallowed_overlap: list[str] = []

        for tool in claude_tools:
            base = _base_tool_name(tool)
            if tool in disallowed_exact or base in disallowed_bases:
                continue
            if is_readonly_source and (tool in _CLAUDE_MUTATING_TOOLS or base in _CLAUDE_MUTATING_TOOLS):
                omitted_readonly.append(tool)
                continue
            mapped_tool = tool_map.get(tool)
            if mapped_tool is None:
                unmapped.append(tool)
                continue
            if mapped_tool in disallowed_mapped:
                omitted_by_disallowed_overlap.append(tool)
                continue
            mapped.add(mapped_tool)

        result = [item for item in canonical_order if item in mapped]
        if not result:
            raise ValueError(
                f"{source}: 无法从 Claude 工具配置为 {target} 推导安全工具集，"
                f"请通过 {target}.tools 显式覆盖"
            )
        summary = ",".join(result) if target == "PI" else ", ".join(result)
        if omitted_readonly:
            warnings.append(
                f"{source}: 源角色禁止写工具，已保守省略 {target} 的 shell/编辑工具"
                f"（{'、'.join(_dedup_preserve(omitted_readonly))}）；如需启用请显式配置 {target}.tools"
            )
        if omitted_by_disallowed_overlap:
            warnings.append(
                f"{source}: 因 disallowedTools 与 {target} 工具映射冲突，已保守省略"
                f"（{'、'.join(_dedup_preserve(omitted_by_disallowed_overlap))}）"
            )
        if unmapped:
            warnings.append(
                f"{source}: {target} 无法映射 Claude 工具（{'、'.join(_dedup_preserve(unmapped))}），"
                f"已保守忽略并限制为 {summary}"
            )
        return result

    if is_readonly_source:
        result = [item for item in readonly_order if item not in disallowed_mapped]
        if not result:
            raise ValueError(
                f"{source}: 仅配置 disallowedTools 且无法为 {target} 推导安全只读工具集，"
                f"请通过 {target}.tools 显式覆盖"
            )
        summary = ",".join(result) if target == "PI" else ", ".join(result)
        warnings.append(
            f"{source}: 源角色仅配置 disallowedTools 且禁止写工具，已将 {target} 保守限制为只读工具（{summary}）；"
            f"如需调整请显式配置 {target}.tools"
        )
        return result

    unknown_disallowed = [tool for tool in disallowed_tools if _base_tool_name(tool) not in tool_map]
    if unknown_disallowed:
        raise ValueError(
            f"{source}: disallowedTools 包含 {target} 无法映射的工具"
            f"（{'、'.join(_dedup_preserve(unknown_disallowed))}），"
            f"无法推导安全工具集，请通过 {target}.tools 显式覆盖"
        )
    result = [item for item in fallback_order if item not in disallowed_mapped]
    if not result:
        raise ValueError(
            f"{source}: disallowedTools 排除了 {target} 全部可映射工具，"
            f"请通过 {target}.tools 显式覆盖"
        )
    summary = ",".join(result) if target == "PI" else ", ".join(result)
    warnings.append(
        f"{source}: 源角色仅配置 disallowedTools，已将 {target} 保守映射为 {summary}；"
        f"如需调整请显式配置 {target}.tools"
    )
    return result


def _build_role_frontmatters(
    source: str,
    merged_fm: dict[str, Any],
    warnings: list[str],
) -> tuple[str, dict[str, CommentedMap]]:
    stem = source[:-3]
    if "name" in merged_fm:
        raw_name = merged_fm["name"]
        if not isinstance(raw_name, str) or not _ROLE_NAME_RE.match(raw_name) or raw_name != stem:
            raise ValueError(f"{source}: 字段 name（{raw_name!r}）必须为合法角色名且与文件名干名 {stem!r} 一致")
        name = raw_name
    else:
        name = stem

    description = merged_fm.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{source}: 字段 description 必须为非空字符串")

    target_overrides: dict[str, dict[str, Any]] = {}
    claude_extra: dict[str, Any] = {}
    for key, value in merged_fm.items():
        if key in ("name", "description"):
            continue
        if key in _TARGET_OUTPUT_TEMPLATES:
            target_overrides[key] = _validate_target_block(source, key, value)
            continue
        claude_extra[key] = deepcopy(value)

    if "model" in claude_extra:
        raw_model = claude_extra["model"]
        if not isinstance(raw_model, str) or not raw_model.strip():
            raise ValueError(f"{source}: 字段 model 必须为非空字符串")
        missing_model_targets = [
            target for target in ("CODEX", "PI", "AGY") if "model" not in target_overrides.get(target, {})
        ]
        if missing_model_targets:
            warnings.append(
                f"{source}: 未将 Claude 的 model（{raw_model}）传递到 {'、'.join(missing_model_targets)}，"
                f"且不猜测默认模型；如需指定请使用对应目标块显式配置"
            )

    has_tools = "tools" in claude_extra
    has_disallowed = "disallowedTools" in claude_extra
    has_tool_restrictions = has_tools or has_disallowed
    claude_tools = _parse_claude_tool_list(claude_extra["tools"], source, "tools") if has_tools else None
    disallowed_tools = (
        _parse_claude_tool_list(claude_extra["disallowedTools"], source, "disallowedTools")
        if has_disallowed
        else []
    )
    disallowed_bases = {_base_tool_name(tool) for tool in disallowed_tools}
    is_readonly_source = bool(disallowed_bases & _CLAUDE_WRITE_TOOLS)

    claude_override = target_overrides.get("CLAUDE", {})
    codex_override = target_overrides.get("CODEX", {})
    pi_override = target_overrides.get("PI", {})
    agy_override = target_overrides.get("AGY", {})

    claude_fm: dict[str, Any] = {"name": name, "description": description}
    claude_fm.update(claude_extra)
    claude_fm.update(claude_override)

    codex_fm: dict[str, Any] = {"name": name, "description": description}
    codex_fm.update(codex_override)
    if has_tool_restrictions:
        warnings.append(
            f"{source}: Codex 权限由父会话决定，无法等效施加 Claude 工具限制（sandbox_mode 不具强制隔离效果）"
        )
    elif "sandbox_mode" in codex_override:
        warnings.append(
            f"{source}: Codex 权限由父会话决定，显式配置的 sandbox_mode 不具强制隔离效果"
        )

    pi_fm: dict[str, Any] = {"name": name, "description": description, "advertise": True}
    if has_tool_restrictions and "tools" not in pi_override:
        pi_tools = _derive_target_tools(
            source=source,
            target="PI",
            claude_tools=claude_tools,
            disallowed_tools=disallowed_tools,
            is_readonly_source=is_readonly_source,
            tool_map=_PI_TOOL_MAP,
            canonical_order=_PI_TOOL_ORDER,
            fallback_order=_PI_TOOL_ORDER,
            readonly_order=_PI_READONLY_ORDER,
            warnings=warnings,
        )
        pi_fm["tools"] = ",".join(pi_tools)
    pi_fm.update(pi_override)

    agy_fm: dict[str, Any] = {
        "name": name,
        "description": description,
        "mainAgent": True,
        "subagent": True,
    }
    if has_tool_restrictions and "tools" not in agy_override:
        agy_fm["tools"] = _derive_target_tools(
            source=source,
            target="AGY",
            claude_tools=claude_tools,
            disallowed_tools=disallowed_tools,
            is_readonly_source=is_readonly_source,
            tool_map=_AGY_TOOL_MAP,
            canonical_order=_AGY_TOOL_ORDER,
            fallback_order=_AGY_LOCAL_ORDER,
            readonly_order=_AGY_READONLY_ORDER,
            warnings=warnings,
        )
    if has_tool_restrictions or "tools" in agy_override:
        agy_fm["excludeDefaultComponents"] = True
    agy_fm.update(agy_override)
    # CLI 1.5.32 can expose task controls and parent-approved MCP calls even
    # when the only explicitly rendered tool is read_file.
    if agy_fm.get("tools") and set(agy_fm["tools"]) <= set(_AGY_READONLY_ORDER):
        warnings.append(
            f"{source}: agy 1.5.32 的只读工具清单仍可能允许任务控制和已获授权的 MCP 调用。"
            "严格只读请隔离其他任务、禁用可写 MCP，并核对文件权限"
        )

    frontmatters = {
        "CLAUDE": CommentedMap(claude_fm),
        "CODEX": CommentedMap(codex_fm),
        "PI": CommentedMap(pi_fm),
        "AGY": CommentedMap(agy_fm),
    }
    # OpenCode v2 applies the last matching permission. Never infer grants from Claude tools.
    if "OPENCODE" in target_overrides:
        opencode = target_overrides["OPENCODE"]
        if name in {"build", "plan", "explore", "general", "title", "summary", "compaction"}:
            raise ValueError(f"{source}: OPENCODE 角色与内置名称 {name} 冲突")
        _check_opencode_access(source, claude_extra, opencode["permissions"])
        if claude_override:
            _check_opencode_access(source, claude_fm, opencode["permissions"])
        frontmatters["OPENCODE"] = CommentedMap(
            {"name": name, "description": description, "mode": "subagent", **opencode}
        )
    return name, frontmatters


def render_agents(sources: dict[str, str]) -> tuple[dict[str, bytes], list[str]]:
    if not isinstance(sources, Mapping):
        raise ValueError("sources 必须是文件名到 Markdown 内容的映射")

    for filename in sources:
        _validate_filename(filename)

    parsed_docs: dict[str, _ParsedDoc] = {}
    for filename in sorted(sources):
        parsed_docs[filename] = _parse_source_doc(filename, sources[filename])

    for filename in sorted(parsed_docs):
        doc = parsed_docs[filename]
        if doc.is_template:
            _resolve_doc(doc, parsed_docs)

    outputs: dict[str, bytes] = {}
    warnings: list[str] = []

    for filename in sorted(parsed_docs):
        doc = parsed_docs[filename]
        if doc.is_template:
            continue
        merged_fm, body = _resolve_doc(doc, parsed_docs)
        if not body.strip():
            raise ValueError(f"{filename}: 角色正文不能为空")

        name, target_frontmatters = _build_role_frontmatters(filename, merged_fm, warnings)
        rel_source = Path(filename)
        for target, frontmatter in target_frontmatters.items():
            out_path = _TARGET_OUTPUT_TEMPLATES[target].format(name=name)
            try:
                rendered = render(
                    rel_source,
                    frontmatter,
                    body,
                    DEFAULT_TARGETS[target],
                )
            except Exception as exc:
                raise ValueError(f"{filename}: 渲染目标 {target} 失败: {exc}") from exc
            outputs[out_path] = rendered.encode("utf-8")

    return outputs, _dedup_preserve(warnings)
