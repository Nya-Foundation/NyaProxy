"""
Request body substitution: conditional ``set`` and ``remove`` rules applied
to a JSON body.
"""

import copy
import json
import logging
import re
from collections.abc import Callable
from typing import Any

import jmespath
import orjson
from jmespath.exceptions import JMESPathError

logger = logging.getLogger(__name__)

__all__ = ["apply_body_substitutions"]

_REFERENCE = re.compile(r"\$\{\{([^}]*)\}\}")
_ROOT_PATHS = ("", "$")
_NUMBER = (int, float)


def apply_body_substitutions(
    body: dict | list | str | bytes, rules: list[dict]
) -> dict | list | str | bytes:
    """
    Apply each rule whose conditions hold, in order, and return the new body.

    A rule is ``{"operation": "set" | "remove", "path": ..., "value": ...,
    "conditions": [{"field": ..., "operator": ..., "value": ...}]}``. A body
    that is not valid JSON is returned as it was given; a rule that cannot be
    applied is skipped. The input is never modified.
    """
    if isinstance(body, (str, bytes)):
        try:
            result = orjson.loads(body)
        except orjson.JSONDecodeError:
            logger.warning("Failed to decode body as JSON, returning unchanged.")
            return body
    else:
        result = copy.deepcopy(body)

    if not isinstance(result, (dict, list)):
        return result

    for rule in rules:
        try:
            if not _conditions_hold(result, rule.get("conditions") or []):
                continue
            if rule["operation"] == "remove":
                result = _remove(result, rule["path"])
            elif rule["operation"] == "set" and "value" in rule:
                result = _set(result, rule["path"], rule["value"])
        except Exception:
            logger.debug(f"Skipped body substitution rule {rule.get('name')!r}")

    return result


def _like(value: str, pattern: str) -> bool:
    """SQL ``LIKE``: ``%`` matches any run of characters, ``_`` exactly one."""
    regex = re.escape(pattern).replace("%", ".*").replace("_", ".")
    return re.fullmatch(regex, value, re.DOTALL) is not None


def _contains(value: Any, item: Any) -> bool:
    if isinstance(value, str):
        return str(item) in value
    if isinstance(value, (list, tuple, set, dict)):
        return item in value
    return value == item


def _in_range(value: Any, bounds: Any) -> bool | None:
    """None when the comparison is not meaningful, so both operators fail."""
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
        return None
    if not isinstance(value, _NUMBER):
        return None
    return bounds[0] <= value <= bounds[1]


# Each takes the field's value and the condition's value.
_OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda v, c: v == c,
    "ne": lambda v, c: v != c,
    "gt": lambda v, c: isinstance(v, _NUMBER) and v > c,
    "lt": lambda v, c: isinstance(v, _NUMBER) and v < c,
    "ge": lambda v, c: isinstance(v, _NUMBER) and v >= c,
    "le": lambda v, c: isinstance(v, _NUMBER) and v <= c,
    "in": lambda v, c: isinstance(c, (list, tuple)) and v in c,
    "nin": lambda v, c: isinstance(c, (list, tuple)) and v not in c,
    "like": lambda v, c: isinstance(v, str) and _like(v, str(c)),
    "nlike": lambda v, c: isinstance(v, str) and not _like(v, str(c)),
    "contains": _contains,
    "ncontains": lambda v, c: not _contains(v, c),
    "between": lambda v, c: _in_range(v, c) is True,
    "nbetween": lambda v, c: _in_range(v, c) is False,
    "startswith": lambda v, c: isinstance(v, str) and v.startswith(str(c)),
    "endswith": lambda v, c: isinstance(v, str) and v.endswith(str(c)),
    "exists": lambda v, c: v is not None,
    "nexists": lambda v, c: v is None,
    "isnull": lambda v, c: v is None,
    "notnull": lambda v, c: v is not None,
}
_VALUELESS_OPERATORS = {"exists", "nexists", "isnull", "notnull"}


def _conditions_hold(body: dict | list, conditions: list[dict]) -> bool:
    for condition in conditions:
        operator = condition["operator"]
        # A comparison with nothing to compare against constrains nothing.
        if "value" not in condition and operator not in _VALUELESS_OPERATORS:
            continue
        try:
            field_value = jmespath.search(condition["field"], body)
        except JMESPathError:
            field_value = None
        try:
            if not _OPERATORS[operator](field_value, condition.get("value")):
                return False
        except TypeError:
            return False
    return True


def _segments(path: str) -> list[str]:
    """``a.b[0].c`` as ``["a", "b", "0", "c"]``."""
    return [part for part in path.replace("[", ".").replace("]", "").split(".") if part]


def _set(body: dict | list, path: str, value: Any) -> Any:
    """Set the field at ``path``, creating objects and arrays along the way."""
    value = _resolve(value, body)
    if path in _ROOT_PATHS:
        return value

    segments = _segments(path)
    if not segments:
        return body

    node: Any = body
    for segment, following in zip(segments, segments[1:], strict=False):
        if isinstance(node, dict):
            node = node.setdefault(segment, [] if following.isdigit() else {})
        elif isinstance(node, list) and segment.isdigit():
            while len(node) <= int(segment):
                node.append([] if following.isdigit() else {})
            node = node[int(segment)]
        else:
            return body

    last = segments[-1]
    if isinstance(node, dict):
        node[last] = value
    elif isinstance(node, list) and last.isdigit():
        node.extend([None] * (int(last) + 1 - len(node)))
        node[int(last)] = value
    return body


def _remove(body: dict | list, path: str) -> dict | list:
    """Remove the field at ``path``; a missing or null field is left alone."""
    if path in _ROOT_PATHS:
        return {} if isinstance(body, dict) else []
    try:
        if jmespath.search(path, body) is None:
            return body
    except JMESPathError:
        return body

    *parents, last = _segments(path)
    node: Any = body
    for segment in parents:
        if isinstance(node, dict) and segment in node:
            node = node[segment]
        elif isinstance(node, list) and segment.isdigit() and int(segment) < len(node):
            node = node[int(segment)]
        else:
            return body

    if isinstance(node, dict):
        node.pop(last, None)
    elif isinstance(node, list) and last.isdigit() and int(last) < len(node):
        node.pop(int(last))
    return body


def _lookup(path: str, body: dict | list) -> Any:
    try:
        return jmespath.search(path.strip(), body)
    except JMESPathError:
        return None


def _resolve(value: Any, body: dict | list) -> Any:
    """
    Fill ``${{path}}`` references in a rule value from the body.

    A string that is one whole reference becomes the referenced value, of
    whatever type; references inside a longer string are interpolated as text.
    """
    if isinstance(value, dict):
        return {key: _resolve(item, body) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, body) for item in value]
    if not isinstance(value, str):
        return value

    whole = _REFERENCE.fullmatch(value)
    if whole:
        return copy.deepcopy(_lookup(whole.group(1), body))

    def as_text(match: re.Match) -> str:
        found = _lookup(match.group(1), body)
        if found is None:
            return ""
        return json.dumps(found) if isinstance(found, (dict, list)) else str(found)

    return _REFERENCE.sub(as_text, value)
