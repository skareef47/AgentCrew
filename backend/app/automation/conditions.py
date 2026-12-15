"""Safe condition evaluation for automations (Phase 9).

Conditions are a small JSON tree evaluated by this module — never `eval`, never
a query language, never arbitrary code from the API. A condition can only read
fields from the event payload, and every comparison is a pure function of two
values. An unrecognised operator or a missing field evaluates to False with a
reason, so a malformed rule fails closed rather than running its actions.

Tree shape:
    {"all": [cond, ...]}            every child must hold
    {"any": [cond, ...]}            at least one child must hold
    {"not": cond}                   negation
    {"field": "task.status", "op": "eq", "value": "done"}
    {"field": "task.priority", "op": "in", "value": ["high", "urgent"]}

Fields: dotted path into the event payload (which contains only ids, names,
statuses and enums — never message bodies or tokens).
Operators: eq, ne, in, not_in, gt, gte, lt, lte, contains, is_set, is_not_set.
"""
from __future__ import annotations

MAX_DEPTH = 6
MAX_CLAUSES = 50

OPERATORS = {
    "eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "contains",
    "is_set", "is_not_set",
}


class ConditionError(ValueError):
    """A structurally invalid condition; raised at save time."""


def validate_condition(node, *, depth: int = 0, counter: list[int] | None = None) -> None:
    if counter is None:
        counter = [0]
    counter[0] += 1
    if counter[0] > MAX_CLAUSES:
        raise ConditionError(f"Condition has more than {MAX_CLAUSES} clauses")
    if depth > MAX_DEPTH:
        raise ConditionError(f"Condition is nested too deeply (max {MAX_DEPTH})")
    if node is None or node == {}:
        return
    if not isinstance(node, dict):
        raise ConditionError("Condition node must be an object")
    keys = set(node)
    if keys & {"all", "any"}:
        key = "all" if "all" in keys else "any"
        children = node.get(key)
        if keys - {key}:
            raise ConditionError(f"'{key}' node must not mix with leaf fields")
        if not isinstance(children, list) or not children:
            raise ConditionError(f"'{key}' must be a non-empty list")
        for child in children:
            validate_condition(child, depth=depth + 1, counter=counter)
        return
    if "not" in keys:
        if keys != {"not"}:
            raise ConditionError("'not' node must not mix with leaf fields")
        validate_condition(node["not"], depth=depth + 1, counter=counter)
        return
    field = node.get("field")
    op = node.get("op")
    if not isinstance(field, str) or not field.strip():
        raise ConditionError("Leaf condition needs a non-empty 'field'")
    if len(field) > 200 or ".." in field or field.startswith(".") or field.endswith("."):
        raise ConditionError(f"Invalid field path: {field!r}")
    if op not in OPERATORS:
        raise ConditionError(
            f"Unknown operator {op!r}. Allowed: {', '.join(sorted(OPERATORS))}"
        )
    if op not in ("is_set", "is_not_set") and "value" not in node:
        raise ConditionError(f"Operator '{op}' needs a 'value'")


def _resolve(payload: dict, path: str):
    current = payload
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None, False
    return current, True


def _compare(op: str, actual, expected) -> bool:
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "in":
        try:
            return actual in expected
        except TypeError:
            return False
    if op == "not_in":
        try:
            return actual not in expected
        except TypeError:
            return False
    if op == "contains":
        try:
            return expected in actual
        except TypeError:
            return False
    if op in ("gt", "gte", "lt", "lte"):
        try:
            if op == "gt":
                return actual > expected
            if op == "gte":
                return actual >= expected
            if op == "lt":
                return actual < expected
            return actual <= expected
        except TypeError:
            return False
    return False


def evaluate(node, payload: dict) -> tuple[bool, str]:
    """Returns (result, human-readable reason)."""
    if node is None or node == {}:
        return True, "no condition configured"
    if "all" in node:
        reasons = []
        for child in node["all"]:
            ok, reason = evaluate(child, payload)
            reasons.append(reason)
            if not ok:
                return False, f"all: failed — {reason}"
        return True, "all matched (" + "; ".join(reasons[:3]) + ")"
    if "any" in node:
        reasons = []
        for child in node["any"]:
            ok, reason = evaluate(child, payload)
            reasons.append(reason)
            if ok:
                return True, f"any: matched — {reason}"
        return False, "any: none matched (" + "; ".join(reasons[:3]) + ")"
    if "not" in node:
        ok, reason = evaluate(node["not"], payload)
        return (not ok), f"not({reason}) -> {not ok}"

    field = node.get("field", "")
    op = node.get("op", "eq")
    expected = node.get("value")
    actual, present = _resolve(payload, field)
    if not present:
        if op == "is_not_set":
            return True, f"{field} is not set"
        return False, f"{field} is missing from the event payload"
    if op == "is_set":
        return actual is not None, f"{field} is set" if actual is not None else f"{field} is null"
    if op == "is_not_set":
        return actual is None, f"{field} is {actual!r}"
    result = _compare(op, actual, expected)
    return result, f"{field} {op} {expected!r} (actual {actual!r}) -> {result}"
