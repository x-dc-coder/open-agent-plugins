"""纯标准库、无求值副作用的受限门禁表达式引擎。"""

from __future__ import annotations

import ast
import json
import re
from typing import Any, Mapping

from .guards import ValidationError

GATE_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<op>>=|<=|==|!=|>|<)"
    r"|(?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<string>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_@]*(?:\.[A-Za-z_][A-Za-z0-9_@]*)*)"
    r"|(?P<punct>[(),\[\].])"
    r")"
)


class _AmbiguousKeyError(ValidationError):
    """内部标记：键名在别名归一后命中多个候选键。"""


def _tokenize_gate(expression: str) -> list[tuple[str, str]]:
    if not isinstance(expression, str) or not expression.strip():
        raise ValidationError("门禁表达式不能为空")
    tokens: list[tuple[str, str]] = []
    position = 0
    text = expression.strip()
    while position < len(text):
        match = GATE_TOKEN_RE.match(text, position)
        if not match:
            raise ValidationError(f"门禁表达式包含非法字符: {text[position:position + 10]!r}")
        position = match.end()
        kind = match.lastgroup or ""
        value = match.group(kind)
        if kind == "ident" and value.lower() in {"and", "or", "not"}:
            tokens.append(("op", value.lower()))
        else:
            tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


def _string_value(token: str) -> str:
    try:
        value = ast.literal_eval(token)
    except (SyntaxError, ValueError) as exc:
        raise ValidationError("门禁字符串字面量非法") from exc
    if not isinstance(value, str):
        raise ValidationError("门禁字符串字面量非法")
    return value


def _consume_reference_parts(
    tokens: list[tuple[str, str]], start_index: int, *, label: str
) -> tuple[tuple[str, ...], int]:
    """从 start_index 开始严格解析点分与下标组合引用，返回 (parts, next_index)。"""
    index = start_index
    kind, value = tokens[index]
    if kind != "ident":
        raise ValidationError(f"门禁字段引用非法: {label}")
    parts: list[str] = value.split(".")
    index += 1
    while True:
        next_tok = tokens[index]
        if next_tok == ("punct", "."):
            index += 1
            seg_kind, seg_val = tokens[index]
            if seg_kind != "ident":
                raise ValidationError(f"门禁字段引用点号后缺少标识符: {label}")
            parts.extend(seg_val.split("."))
            index += 1
        elif next_tok == ("punct", "["):
            index += 1
            key_kind, key_val = tokens[index]
            if key_kind == "string":
                parts.append(_string_value(key_val))
            elif key_kind == "number":
                parts.append(key_val)
            else:
                raise ValidationError(f"门禁下标仅支持字符串或整数: {label}")
            index += 1
            if tokens[index] != ("punct", "]"):
                raise ValidationError(f"门禁字段引用缺少右方括号: {label}")
            index += 1
        else:
            break
    return tuple(parts), index


def parse_reference(reference: str) -> tuple[str, ...]:
    """解析点分/下标组合路径；不接触运行期上下文。"""
    if not isinstance(reference, str) or not reference.strip():
        raise ValidationError("门禁字段引用不能为空")
    text = reference.strip()
    tokens = _tokenize_gate(text)
    if any(kind == "op" for kind, _ in tokens):
        raise ValidationError(f"门禁字段引用非法: {reference}")
    parts, next_index = _consume_reference_parts(tokens, 0, label=reference)
    if tokens[next_index][0] != "eof":
        raise ValidationError(f"门禁字段引用存在多余内容: {reference}")
    return parts


def _canonical_alias_key(name: str) -> str:
    return name.replace("@", "_at_")


def alias_candidates(name: str) -> list[str]:
    return [name.replace("@", "_at_"), re.sub(r"_at_", "@", name)]


def _lookup_mapping_key(mapping: Mapping[str, Any], key: str) -> str | None:
    """精确键优先；精确键不存在时按 @ ↔ _at_ 规范键匹配，多候选时抛 _AmbiguousKeyError。"""
    if key in mapping:
        return key
    target_norm = _canonical_alias_key(key)
    candidates = sorted(
        str(existing)
        for existing in mapping
        if isinstance(existing, str) and _canonical_alias_key(existing) == target_norm
    )
    if len(candidates) > 1:
        raise _AmbiguousKeyError(f"门禁字段别名存在歧义: {key} -> {candidates}")
    if not candidates:
        return None
    return candidates[0]


def resolve_mapping_key(mapping: Mapping[str, Any], key: str) -> str:
    matched = _lookup_mapping_key(mapping, key)
    if matched is None:
        raise ValidationError(f"门禁表达式引用了未知字段: {key}")
    return matched


def _walk_path(root: Any, parts: tuple[str, ...], *, alias: bool) -> tuple[bool, Any]:
    current = root
    joined = ".".join(parts)
    if isinstance(root, Mapping):
        if joined in root:
            return True, root[joined]
        if alias and len(parts) > 1:
            matched_flat = _lookup_mapping_key(root, joined)
            if matched_flat is not None:
                return True, root[matched_flat]
    for part in parts:
        if isinstance(current, Mapping):
            key = _lookup_mapping_key(current, part) if alias else (part if part in current else None)
            if key is None:
                return False, None
            current = current[key]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def _resolve_parts(parts: tuple[str, ...], context: Mapping[str, Any], *, ref_label: str) -> Any:
    roots = [
        context,
        context.get("metrics"),
        context.get("guards"),
        context.get("params"),
        context.get("gate_results"),
    ]
    for root in roots:
        if root is None:
            continue
        found, value = _walk_path(root, parts, alias=False)
        if found:
            return value
    ambiguity: _AmbiguousKeyError | None = None
    for root in roots:
        if root is None:
            continue
        try:
            found, value = _walk_path(root, parts, alias=True)
        except _AmbiguousKeyError as exc:
            ambiguity = ambiguity or exc
            continue
        if found:
            if ambiguity is not None:
                raise ambiguity
            return value
    if ambiguity is not None:
        raise ambiguity
    raise ValidationError(f"门禁表达式引用了未知字段: {ref_label}")


def resolve_gate_reference(reference: str, context: Mapping[str, Any]) -> Any:
    ref = reference.strip()
    if ref in {"true", "True"}:
        return True
    if ref in {"false", "False"}:
        return False
    if ref in {"null", "None"}:
        return None
    parts = parse_reference(ref)
    return _resolve_parts(parts, context, ref_label=ref)


def _compare_gate(left: Any, operator: str, right: Any) -> bool:
    if operator in {"==", "!="}:
        if (isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool)) or (
            isinstance(right, bool) and isinstance(left, (int, float)) and not isinstance(left, bool)
        ):
            raise ValidationError("门禁相等比较不支持布尔与数值混用")
        if (
            isinstance(left, (int, float))
            and not isinstance(left, bool)
            and isinstance(right, (int, float))
            and not isinstance(right, bool)
        ):
            same = float(left) == float(right)
        else:
            same = left == right
        return same if operator == "==" else not same
    for value in (left, right):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValidationError("门禁顺序比较仅支持数值")
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    raise ValidationError(f"不支持的门禁比较运算符: {operator}")


class _Parser:
    def __init__(self, tokens: list[tuple[str, str]], context: Mapping[str, Any] | None):
        self.tokens = tokens
        self.context = context
        self.references: list[tuple[str, ...]] = []
        self.index = 0

    def peek(self) -> tuple[str, str]:
        return self.tokens[self.index]

    def take(self) -> tuple[str, str]:
        token = self.tokens[self.index]
        self.index += 1
        return token

    def parse_or(self) -> Any:
        left = self.parse_and()
        while self.peek() == ("op", "or"):
            self.take()
            right = self.parse_and()
            left = bool(left) or bool(right)
        return left

    def parse_and(self) -> Any:
        left = self.parse_not()
        while self.peek() == ("op", "and"):
            self.take()
            right = self.parse_not()
            left = bool(left) and bool(right)
        return left

    def parse_not(self) -> Any:
        if self.peek() == ("op", "not"):
            self.take()
            return not bool(self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self) -> Any:
        left = self.parse_primary()
        if self.peek()[0] == "op" and self.peek()[1] in {">", ">=", "<", "<=", "==", "!="}:
            operator = self.take()[1]
            right = self.parse_primary()
            return _compare_gate(left, operator, right) if self.context is not None else None
        return left

    def parse_primary(self) -> Any:
        kind, value = self.peek()
        if kind == "number":
            self.take()
            return float(value) if ("." in value or "e" in value.lower()) else int(value)
        if kind == "string":
            self.take()
            return _string_value(value)
        if kind == "ident":
            lowered = value.lower()
            next_tok = self.tokens[self.index + 1]
            if lowered in {"true", "false", "null", "none"} and next_tok not in {
                ("punct", "."),
                ("punct", "["),
            }:
                self.take()
                return {"true": True, "false": False, "null": None, "none": None}[lowered]
            if lowered in {"all", "any"} and next_tok == ("punct", "("):
                self.take()
                self.take()
                values: list[Any] = []
                if self.peek() != ("punct", ")"):
                    while True:
                        values.append(self.parse_or())
                        if self.peek() == ("punct", ","):
                            self.take()
                            continue
                        break
                if self.take() != ("punct", ")"):
                    raise ValidationError("门禁函数调用缺少右括号")
                return all(bool(item) for item in values) if lowered == "all" else any(bool(item) for item in values)
            parts, next_index = _consume_reference_parts(self.tokens, self.index, label=value)
            self.index = next_index
            self.references.append(parts)
            if self.context is None:
                return None
            return _resolve_parts(parts, self.context, ref_label=".".join(parts))
        if kind == "punct" and value == "(":
            self.take()
            inner = self.parse_or()
            if self.take() != ("punct", ")"):
                raise ValidationError("门禁表达式缺少右括号")
            return inner
        raise ValidationError("门禁表达式语法错误")

    def parse(self) -> Any:
        result = self.parse_or()
        if self.peek()[0] != "eof":
            raise ValidationError("门禁表达式存在多余内容")
        return result


def _validate_structure(condition: Any) -> list[tuple[str, ...]]:
    references: list[tuple[str, ...]] = []
    if isinstance(condition, bool):
        return references
    if isinstance(condition, Mapping):
        known = [key for key in ("all", "any", "not", "ref", "op", "operator", "value", "left", "right") if key in condition]
        if not known:
            raise ValidationError("无法识别的门禁条件结构")
        if sum(key in condition for key in ("all", "any", "not", "ref", "value")) > 1:
            raise ValidationError("门禁条件结构不能同时包含 all/any/not/ref/value")
        if "all" in condition or "any" in condition:
            items = condition.get("all" if "all" in condition else "any")
            if not isinstance(items, list):
                raise ValidationError("all/any 必须为数组")
            for item in items:
                references.extend(_validate_structure(item))
            return references
        if "not" in condition:
            return _validate_structure(condition["not"])
        if "ref" in condition:
            references.append(parse_reference(str(condition["ref"])))
            return references
        operator = condition.get("op") or condition.get("operator")
        if isinstance(operator, str):
            if operator not in {">", ">=", "<", "<=", "==", "!="}:
                raise ValidationError(f"不支持的门禁比较运算符: {operator}")
            for side in ("left", "right"):
                spec = condition.get(side)
                if isinstance(spec, Mapping):
                    references.extend(_validate_structure(spec))
                elif isinstance(spec, str):
                    references.append(parse_reference(spec))
                elif spec is not None and not isinstance(spec, (int, float, bool)):
                    raise ValidationError("门禁比较值必须为字面量或字段引用")
            return references
        if "value" in condition:
            return references
    raise ValidationError("无法识别的门禁条件结构")


def inspect_gate_condition(condition: Any) -> list[tuple[str, ...]]:
    """完整校验条件并返回显式字段路径；不解析运行期字段是否存在。"""
    try:
        if isinstance(condition, str):
            stripped = condition.strip()
            if stripped.startswith("{"):
                condition = json.loads(stripped)
                return _validate_structure(condition)
            parser = _Parser(_tokenize_gate(condition), None)
            parser.parse()
            return parser.references
        return _validate_structure(condition)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValidationError("门禁 JSON 条件不是合法 JSON") from exc


def _evaluate_structure(condition: Any, context: Mapping[str, Any]) -> bool:
    if isinstance(condition, bool):
        return condition
    if isinstance(condition, Mapping):
        if "all" in condition:
            return all(evaluate_gate_condition(item, context) for item in condition["all"])
        if "any" in condition:
            return any(evaluate_gate_condition(item, context) for item in condition["any"])
        if "not" in condition:
            return not evaluate_gate_condition(condition["not"], context)
        if "ref" in condition:
            return bool(resolve_gate_reference(str(condition["ref"]), context))
        operator = condition.get("op") or condition.get("operator")
        if isinstance(operator, str):
            def resolve_operand(spec: Any) -> Any:
                if isinstance(spec, Mapping):
                    return evaluate_gate_condition(spec, context)
                if isinstance(spec, str):
                    return resolve_gate_reference(spec, context)
                return spec

            return _compare_gate(resolve_operand(condition.get("left")), operator, resolve_operand(condition.get("right")))
        if "value" in condition:
            return bool(condition["value"])
    raise ValidationError("无法识别的门禁条件结构")


def evaluate_gate_condition(condition: Any, context: Mapping[str, Any]) -> bool:
    inspect_gate_condition(condition)
    if isinstance(condition, str) and condition.strip().startswith("{"):
        return _evaluate_structure(json.loads(condition), context)
    if isinstance(condition, str):
        return bool(_Parser(_tokenize_gate(condition), context).parse())
    return _evaluate_structure(condition, context)


def evaluate_stop_loss(
    stop_loss: Mapping[str, Any] | None,
    *,
    elapsed_seconds: float = 0.0,
    attempts: int = 0,
    failed_gate_count: int = 0,
) -> list[str]:
    reasons: list[str] = []
    if not isinstance(stop_loss, Mapping):
        return reasons
    max_hours = stop_loss.get("max_hours")
    max_seconds = stop_loss.get("max_seconds")
    if isinstance(max_hours, (int, float)) and elapsed_seconds > float(max_hours) * 3600:
        reasons.append(f"超过时间上限 {max_hours} 小时")
    if isinstance(max_seconds, (int, float)) and elapsed_seconds > float(max_seconds):
        reasons.append(f"超过时间上限 {max_seconds} 秒")
    max_attempts = stop_loss.get("max_attempts")
    if isinstance(max_attempts, int) and attempts >= max_attempts:
        reasons.append(f"达到尝试次数上限 {max_attempts}")
    max_failed = stop_loss.get("max_failed_gates")
    if isinstance(max_failed, int) and failed_gate_count >= max_failed:
        reasons.append(f"达到失败门禁上限 {max_failed}")
    return reasons

