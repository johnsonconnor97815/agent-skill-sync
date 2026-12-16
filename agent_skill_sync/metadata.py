from __future__ import annotations

from io import StringIO
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.composer import Composer
from ruamel.yaml.constructor import DuplicateKeyError, RoundTripConstructor, SafeConstructor
from ruamel.yaml.error import MarkedYAMLError, YAMLError
from ruamel.yaml.events import AliasEvent
from ruamel.yaml.nodes import ScalarNode

__all__ = ["parse_markdown", "skill_manual", "manual_policy"]

_MERGE_TAG = "tag:yaml.org,2002:merge"
_NULL_TAG = "tag:yaml.org,2002:null"
_SAFE_TAGS = frozenset(
    {
        "tag:yaml.org,2002:null",
        "tag:yaml.org,2002:bool",
        "tag:yaml.org,2002:int",
        "tag:yaml.org,2002:float",
        "tag:yaml.org,2002:str",
        "tag:yaml.org,2002:timestamp",
        "tag:yaml.org,2002:seq",
        "tag:yaml.org,2002:map",
    }
)
_DEFAULT_MANUAL_POLICY = "policy:\n  allow_implicit_invocation: false\n"
_DEFAULT_MANUAL_POLICY_BYTES = _DEFAULT_MANUAL_POLICY.encode("utf-8")


class _StrictYAMLError(YAMLError):
    def __init__(self, reason: str, mark: Any = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.problem_mark = mark


class _StrictComposer(Composer):
    root_node: Any = None
    explicit_end: bool = False
    end_index: int | None = None

    def get_single_node(self) -> Any:
        node = super().get_single_node()
        self.root_node = node
        return node

    def compose_document(self) -> Any:
        self.anchors = {}
        self.parser.get_event()
        node = self.compose_node(None, None)
        end_event = self.parser.get_event()
        self.explicit_end = bool(getattr(end_event, "explicit", False))
        start_mark = getattr(end_event, "start_mark", None)
        self.end_index = getattr(start_mark, "index", None) if self.explicit_end else None
        return node

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.parser.check_event(AliasEvent):
            event = self.parser.get_event()
            raise _StrictYAMLError("YAML aliases are not allowed", event.start_mark)

        event = self.parser.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise _StrictYAMLError("YAML anchors are not allowed", event.start_mark)

        ctag = getattr(event, "ctag", None)
        if ctag is not None:
            tag_str = str(ctag)
            if tag_str != "!":
                if tag_str == _MERGE_TAG:
                    raise _StrictYAMLError("YAML merge keys are not allowed", event.start_mark)
                if tag_str not in _SAFE_TAGS:
                    raise _StrictYAMLError("unsupported YAML tag", event.start_mark)

        node = super().compose_node(parent, index)
        if node.tag == _MERGE_TAG:
            raise _StrictYAMLError("YAML merge keys are not allowed", node.start_mark)
        if node.tag not in _SAFE_TAGS:
            raise _StrictYAMLError("unsupported YAML tag", node.start_mark)
        return node


class _StrictSafeConstructor(SafeConstructor):
    yaml_constructors = {
        tag: fn
        for tag, fn in SafeConstructor.yaml_constructors.items()
        if tag in _SAFE_TAGS
    }
    yaml_constructors[None] = SafeConstructor.construct_undefined

    def flatten_mapping(self, node: Any) -> Any:
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                raise _StrictYAMLError("YAML merge keys are not allowed", key_node.start_mark)
        return super().flatten_mapping(node)


class _StrictRoundTripConstructor(RoundTripConstructor):
    yaml_constructors = {
        tag: fn
        for tag, fn in RoundTripConstructor.yaml_constructors.items()
        if tag in _SAFE_TAGS
    }
    yaml_constructors[None] = RoundTripConstructor.construct_undefined

    def flatten_mapping(self, node: Any) -> Any:
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                raise _StrictYAMLError("YAML merge keys are not allowed", key_node.start_mark)
        return super().flatten_mapping(node)


def _build_yaml(*, roundtrip: bool) -> YAML:
    yaml = YAML(typ="rt" if roundtrip else "safe", pure=True)
    yaml.allow_duplicate_keys = False
    yaml.Composer = _StrictComposer
    yaml.Constructor = _StrictRoundTripConstructor if roundtrip else _StrictSafeConstructor
    if roundtrip:
        yaml.preserve_quotes = True
        yaml.allow_unicode = True
        yaml.width = 4096
    return yaml


def _line_suffix(mark: Any, line_offset: int) -> str:
    if mark is not None and getattr(mark, "line", None) is not None:
        return f" (line {mark.line + 1 + line_offset})"
    return ""


def _load_yaml(
    text: str,
    source: str,
    *,
    roundtrip: bool,
    line_offset: int = 0,
) -> tuple[YAML, Any, Any, int | None]:
    yaml = _build_yaml(roundtrip=roundtrip)
    try:
        loaded = yaml.load(text)
    except _StrictYAMLError as exc:
        raise ValueError(
            f"{source}: {exc.reason}{_line_suffix(exc.problem_mark, line_offset)}"
        ) from None
    except DuplicateKeyError as exc:
        raise ValueError(
            f"{source}: duplicate YAML key{_line_suffix(exc.problem_mark, line_offset)}"
        ) from None
    except MarkedYAMLError as exc:
        raise ValueError(
            f"{source}: invalid YAML{_line_suffix(exc.problem_mark, line_offset)}"
        ) from None
    except (YAMLError, ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError(f"{source}: invalid YAML") from None

    root_node = getattr(yaml._composer, "root_node", None)
    end_index = getattr(yaml._composer, "end_index", None)
    return yaml, loaded, root_node, end_index


def _is_empty_yaml_node(node: Any) -> bool:
    if node is None:
        return True
    return (
        isinstance(node, ScalarNode)
        and node.tag == _NULL_TAG
        and node.value == ""
        and node.style is None
        and getattr(node.ctag, "handle", None) is None
    )


def _validate_string_keys(value: Any, source: str) -> None:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            for key, item in current.items():
                if not isinstance(key, str):
                    raise ValueError(f"{source}: YAML mapping keys must be strings")
                if isinstance(item, (dict, list)):
                    stack.append(item)
        elif isinstance(current, list):
            for item in current:
                if isinstance(item, (dict, list)):
                    stack.append(item)


def _split_frontmatter(text: str, source: str) -> tuple[str, str]:
    if not isinstance(text, str):
        raise ValueError(f"{source}: markdown content must be a string")

    content = text.removeprefix("\ufeff")
    first_nl = content.find("\n")
    if first_nl == -1:
        raise ValueError(f"{source}: missing YAML frontmatter opening '---'")

    first_line = content[:first_nl]
    if first_line.endswith("\r"):
        first_line = first_line[:-1]
    if first_line != "---":
        raise ValueError(f"{source}: frontmatter must start with '---' on the first line")

    fm_start = first_nl + 1
    pos = fm_start
    length = len(content)
    while pos < length:
        nl = content.find("\n", pos)
        if nl == -1:
            raw_line = content[pos:]
            next_pos = length
        else:
            raw_line = content[pos:nl]
            if raw_line.endswith("\r"):
                raw_line = raw_line[:-1]
            next_pos = nl + 1

        if raw_line == "---":
            return content[fm_start:pos], content[next_pos:]

        if nl == -1:
            break
        pos = next_pos

    raise ValueError(f"{source}: missing closing '---' frontmatter delimiter")


def parse_markdown(text: str, source: str) -> tuple[dict[str, Any], str]:
    frontmatter_text, body = _split_frontmatter(text, source)
    _, loaded, _, _ = _load_yaml(frontmatter_text, source, roundtrip=False, line_offset=1)
    if not isinstance(loaded, dict):
        raise ValueError(f"{source}: frontmatter must be a mapping")
    _validate_string_keys(loaded, source)
    return loaded, body


def skill_manual(text: str, folder: str) -> bool:
    source = f"{folder}/SKILL.md" if folder else "SKILL.md"
    metadata, _ = parse_markdown(text, source)

    description = metadata.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"{source}: 'description' must be a non-empty string")

    if "name" in metadata:
        name = metadata["name"]
        if not isinstance(name, str) or name != folder:
            raise ValueError(f"{source}: 'name' must exactly match folder name")

    if "disable-model-invocation" not in metadata:
        return False

    disable = metadata["disable-model-invocation"]
    if type(disable) is not bool:
        raise ValueError(f"{source}: 'disable-model-invocation' must be a boolean")
    return disable


def manual_policy(data: bytes | None, source: str) -> bytes:
    if data is None:
        return _DEFAULT_MANUAL_POLICY_BYTES
    if not isinstance(data, bytes):
        raise ValueError(f"{source}: expected bytes or None")

    try:
        raw_text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{source}: invalid UTF-8 encoding") from None

    text = raw_text.removeprefix("\ufeff")
    yaml, loaded, root_node, end_index = _load_yaml(text, source, roundtrip=True)

    if _is_empty_yaml_node(root_node):
        if end_index is not None:
            prefix = text[:end_index]
            if prefix and not prefix.endswith("\n"):
                prefix = f"{prefix}\n"
            return (prefix + _DEFAULT_MANUAL_POLICY + text[end_index:]).encode("utf-8")
        if (root_node is None and text.strip()) or "#" in text:
            prefix = text if text.endswith("\n") else f"{text}\n"
            return (prefix + _DEFAULT_MANUAL_POLICY).encode("utf-8")
        return _DEFAULT_MANUAL_POLICY_BYTES

    if not isinstance(loaded, dict):
        raise ValueError(f"{source}: root YAML value must be a mapping")
    _validate_string_keys(loaded, source)

    if "policy" not in loaded:
        policy = CommentedMap()
        policy["allow_implicit_invocation"] = False
        loaded["policy"] = policy
    else:
        policy = loaded["policy"]
        if not isinstance(policy, dict):
            raise ValueError(f"{source}: 'policy' must be a mapping")
        if "allow_implicit_invocation" in policy:
            allow_implicit = policy["allow_implicit_invocation"]
            if type(allow_implicit) is not bool:
                raise ValueError(
                    f"{source}: 'policy.allow_implicit_invocation' must be a boolean"
                )
            if allow_implicit is True:
                raise ValueError(
                    f"{source}: 'policy.allow_implicit_invocation' is explicitly true"
                )
            return data
        policy["allow_implicit_invocation"] = False

    buf = StringIO()
    yaml.dump(loaded, buf)
    return buf.getvalue().encode("utf-8")
