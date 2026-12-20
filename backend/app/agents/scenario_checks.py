"""Check a bounded subset of Python predicates against JSON data. Never import uploaded code."""

import ast
import itertools
import json
import operator
import re
import textwrap
import unicodedata
from pathlib import Path

from app.agents.scenario_exceptions import raise_warning

OPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


def predicate(node, values, comparisons=None, *, trace=None, position=()):
    """Evaluate only visited operands. Trace truth tests by AST child position, never line number."""
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Constant) and type(node.value) in (bool, int, str, type(None)):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        child = position + (0,)
        value = predicate(node.operand, values, comparisons, trace=trace, position=child)
        if trace is not None:
            trace.append((child, bool(value), False))
        return not value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        number = predicate(node.operand, values, comparisons, trace=trace, position=position + (0,))
        if type(number) is int:
            return -number if isinstance(node.op, ast.USub) else number
        raise ValueError("unsupported unary operand")
    if isinstance(node, ast.BoolOp):
        is_and = isinstance(node.op, ast.And)
        for index, part in enumerate(node.values):
            child = position + (index,)
            value = predicate(part, values, comparisons, trace=trace, position=child)
            last = index == len(node.values) - 1
            short_circuit = not last and bool(value) != is_and
            if trace is not None:
                trace.append((child, bool(value), short_circuit))
            if last or short_circuit:
                return value
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left = predicate(node.left, values, comparisons, trace=trace, position=position + (0,))
        right = predicate(node.comparators[0], values, comparisons, trace=trace, position=position + (1,))
        if comparisons is not None:
            comparisons.append((node, left, right))
        return OPS[type(node.ops[0])](left, right)
    raise ValueError("unsupported expression")


def condition(path):
    if path.get("decorator_warning"):
        return "调用装饰后的对象"
    return (
        " 且 ".join(f"{s['test']} {'成立' if s['taken'] else '不成立'}" for s in path["steps"])
        or "直接进入函数"
    )


GENERATOR_WARNING = "生成器语义暂不支持，待人工分析"


def generator_kind(fn):
    pending = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return "异步生成器" if isinstance(fn, ast.AsyncFunctionDef) else "生成器"
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # Defaults and decorators are evaluated in the enclosing scope.
            pending.extend(node.args.defaults)
            pending.extend(value for value in node.args.kw_defaults if value is not None)
            pending.extend(getattr(node, "decorator_list", []))
        elif isinstance(node, ast.ClassDef):
            pending.extend([*node.bases, *node.keywords, *node.decorator_list])
        else:
            pending.extend(ast.iter_child_nodes(node))
    return ""


def saved_generator_kind(source):
    if "generator_kind" in source:
        return source["generator_kind"]
    if "yield" not in source["code"]:
        return ""
    try:
        fn = ast.parse(textwrap.dedent(source["code"])).body[0]
        return generator_kind(fn) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) else ""
    except (SyntaxError, IndexError, RecursionError, ValueError):
        return "无法判定生成器类型"


def accessor_role(code):
    try:
        node = ast.parse(textwrap.dedent(code)).body[0]
    except (SyntaxError, ValueError, IndexError, RecursionError):
        return None
    for deco in getattr(node, "decorator_list", []):
        if isinstance(deco, ast.Name) and deco.id == "property":
            return "getter"
        if isinstance(deco, ast.Attribute) and deco.attr in ("getter", "setter", "deleter"):
            return deco.attr
    return None


def binding_kind(code, is_method):
    if not is_method:
        return "function"
    try:
        fn = ast.parse(textwrap.dedent(code)).body[0]
    except (SyntaxError, ValueError, IndexError, RecursionError):
        return "unknown"
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return "unknown"
    if not fn.decorator_list:
        return "instance"
    decorators = [ast.unparse(d) for d in fn.decorator_list]
    if decorators == ["staticmethod"]:
        return "static"
    if decorators == ["classmethod"]:
        return "class"
    accessors = {"property", f"{fn.name}.getter", f"{fn.name}.setter", f"{fn.name}.deleter"}
    if len(decorators) == 1 and decorators[0] in accessors:
        return "instance"
    return "unknown"


def saved_binding(source):
    if "binding" in source:
        return source["binding"]
    # Legacy index names are qualified for class methods.
    return binding_kind(source["code"], "." in source.get("name", ""))


def signature(code, binding="function"):
    fn = ast.parse(textwrap.dedent(code)).body[0]
    args = fn.args
    if args.vararg or args.kwarg or binding == "unknown":
        raise ValueError("unsupported signature or descriptor")
    positional = [*args.posonlyargs, *args.args]
    if binding in ("instance", "class"):
        if not positional:
            raise ValueError("bound method without receiver")
        positional = positional[1:]
    return {a.arg: getattr(a.annotation, "id", "") for a in [*positional, *args.kwonlyargs]}


def tests(path):
    return [(ast.parse(s["test"], mode="eval").body, s) for s in path["steps"]]


def input_map(text, params):
    if text.startswith("{"):
        values = json.loads(text)
    elif len(params) == 1:
        name = next(iter(params))
        values = {name: json.loads(text.removeprefix(name + "=").strip())}
    else:
        raise ValueError("expected JSON")
    if set(values) != set(params):
        raise ValueError("parameter mismatch")
    for key, value in values.items():
        if type(value) not in (int, bool, str, type(None)):
            raise ValueError("unsupported input")
        if params[key] in ("int", "bool", "str") and type(value).__name__ != params[key]:
            raise ValueError("parameter type mismatch")
    return values


_policy = json.loads(Path(__file__).with_name("expectation_policy.json").read_text(encoding="utf8"))
_PLACEHOLDER = re.compile("|".join(f"(?:{p})" for p in _policy["placeholders"]), re.IGNORECASE)
_REFUSAL = re.compile("|".join(f"(?:{p})" for p in _policy["refusals"]), re.IGNORECASE)
_OUTCOME_TOKENS = re.compile(_policy["review_literal"] + "|" + _policy["separators"])
_EMPTY_OUTCOME = re.compile("|".join(_policy["empty_outcome"]))


def unwrap(value):
    value = value.strip()
    while value:
        for left, right in _policy["wrappers"]:
            if len(value) >= len(left) + len(right) and value.startswith(left) and value.endswith(right):
                value = value[len(left):-len(right)].strip()
                break
        else:
            break
    return value


def valid_expectation(value):
    # Split presentation clauses outside quoted literals; a single status such as OK may be a real result.
    text = unicodedata.normalize("NFKC", value)
    pending = ["".join(c for c in text if unicodedata.category(c) != "Cf")]
    substantive = False
    while pending:
        part = unwrap(re.sub(r"^(?:[>#]+|[-+*](?=\s))\s*", "", pending.pop().strip()))
        if _PLACEHOLDER.fullmatch(part):
            continue
        pieces = []
        offset = 0
        for token in _OUTCOME_TOKENS.finditer(part):
            if token.lastindex:  # quoted literal
                continue
            pieces.append(part[offset:token.start()])
            offset = token.end()
        if pieces:
            pending.extend([*pieces, part[offset:]])
            continue
        compact = "".join(c for c in part if not c.isspace() and unicodedata.category(c) != "Cf")
        compact = compact.strip("*_~`")
        if _REFUSAL.fullmatch(part) or _REFUSAL.fullmatch(compact):
            return False
        if (any(c.isalnum() for c in compact) and compact not in _OUTCOME_LABELS
                and compact != _policy["review_declaration"] and not _EMPTY_OUTCOME.fullmatch(compact)
                and not _MISSING_RULE.fullmatch(compact) and not _PLACEHOLDER.fullmatch(part)
                and not _PLACEHOLDER.fullmatch(compact)):
            substantive = True
    return substantive


_LABELS = ["".join(label.split()) for label in (*_policy["field_labels"].values(), *_policy["review_labels"])]
_OUTCOME_LABELS = set(_LABELS)
_REVIEW_LABEL = re.compile(r"^(?:" + "|".join(map(re.escape, _LABELS)) + r")[:：]", re.I)
_REVIEW_WRAPPERS = [pair for pair in _policy["wrappers"] if pair not in _policy["quote_pairs"]]


_LITERAL = re.compile(_policy["review_literal"])
_LAYOUT = re.compile(_policy["review_layout"])
_RULE_PLACEHOLDERS = {v.lower() for v in _policy["review_placeholders"]}
_MISSING_RULE = re.compile(_policy["missing_rule"], re.I)


def review_text(value):
    # Only unquoted prose is normalized. Keep literals byte-for-byte in the comparison key.
    parts = _LITERAL.split(value)
    for i in range(0, len(parts), 2):
        part = unicodedata.normalize("NFKC", parts[i])
        compact = "".join(c for c in part if not c.isspace() and unicodedata.category(c) != "Cf")
        parts[i] = _LAYOUT.sub("", compact)
    text = "".join(parts)
    while text:
        stripped = _REVIEW_LABEL.sub("", text.strip(_policy["review_decoration"]))
        for left, right in _REVIEW_WRAPPERS:
            if (len(stripped) >= len(left) + len(right)
                    and stripped.startswith(left) and stripped.endswith(right)):
                stripped = stripped[len(left):-len(right)]
                break
        if stripped == text:
            break
        text = stripped
    return text


def quoted_body(text):
    # Only remove a pair enclosing the entire value. Adjacent literals are separate tokens.
    if _LITERAL.fullmatch(text):
        return text[1:-1]
    for left, right in _policy["quote_pairs"]:
        if left == right or not text.startswith(left) or not text.endswith(right):
            continue
        depth = 0
        for index, char in enumerate(text):
            depth += (char == left) - (char == right)
            if depth == 0:
                if index == len(text) - 1:
                    return text[1:-1]
                break
    return None


def quoted_forms(text):
    yield text
    while (body := quoted_body(text)) is not None:
        text = review_text(body)
        yield text


def same_review(left, right):
    # Unwrap only one operand at a time. Two distinct quoted literals stay distinct.
    return right in quoted_forms(left) or left in quoted_forms(right)


def review_requirement(source, fields):
    suggestion = review_text(source.get("suggestion", ""))
    if source.get("mode") not in ("ai", "assisted") or not suggestion or not same_review(review_text(fields["expected"]), suggestion):
        return ""
    rule = review_text(fields.get("rule", ""))
    empty_rule = any(_MISSING_RULE.fullmatch(form) or form.lower() in _RULE_PLACEHOLDERS
                     or not valid_expectation(form) for form in quoted_forms(rule))
    if (not valid_expectation(fields.get("rule", "")) or empty_rule
            or same_review(rule, suggestion)
            or same_review(rule, review_text(source.get("behavior", "")))):
        return "沿用 AI 原建议时，请填写独立业务规则或需求编号，或实质修正预期后重新核对。"
    return ""


def issue(source, fields, login_code):
    warning = path_issue(source, fields, login_code)
    if warning:
        return warning
    if not valid_expectation(fields["expected"]):
        return "请按独立业务规则补写业务预期，空白或占位建议无法确认"
    return ""


def path_issue(source, fields, login_code):
    if source.get("decorator_proved") is False:
        return source.get("owner_warning") or "装饰器可能替换调用对象，无法静态确定实际结果"
    if saved_generator_kind(source):
        return GENERATOR_WARNING
    if source.get("unknown"):
        return "未知步骤：" + source["unknown"]
    if source["behavior"] == "raise" or source["behavior"].startswith("raise "):
        # Older snapshots may predate the analysis of constructors and causes.
        try:
            statement = ast.parse(source["behavior"]).body[0]
            reason = raise_warning(statement, source.get("exception_bindings", {}))
        except (SyntaxError, ValueError, RecursionError):
            reason = "异常表达式无法静态验证"
        if reason:
            return "未知步骤：" + reason
    if not source["start"] <= fields["start"] <= fields["end"] <= source["end"]:
        return "依据超出该版本的函数范围，请恢复完整范围"
    required = [(s["line"], s.get("end_line", s["line"])) for s in source["steps"]]
    result_end = source["end"] if source.get("implicit") else source["end_line"]
    required.append((source["line"], result_end))
    for first, last in required:
        if fields["start"] > first or fields["end"] < last:
            span = str(first) if first == last else f"{first}–{last}"
            return f"依据未完整覆盖第 {span} 行，请恢复完整路径范围"
    if source["code"] == login_code and source["mode"] == "example":
        account, sep, password = fields["inputs"].partition("/")
        if not sep or not account.strip() or not password.strip():
            return "登录示例输入格式为 账号 / 密码"
        expected_line = (
            4 if account.strip() != "alice" else (7 if password.strip() == "demo-pass" else 6)
        )
        if expected_line + source["start"] - 1 != source["line"]:
            return "输入与登录路径矛盾。示例中只有 alice，密码为 demo-pass"
        expected_condition = (
            "用户列表中没有 bob" if expected_line == 4 else "账号 alice 存在，密码为 demo-pass"
        )
        if fields["condition"] != expected_condition or (
            expected_line == 4 and account.strip() != "bob"
        ):
            return "当前条件与固定示例不一致，无法核对"
        return ""
    if fields["inputs"] == "待补充":
        return "步骤未知：有限搜索未找到满足所有分支的示例，请补充输入后核对"
    try:
        binding = saved_binding(source)
        if binding == "unknown":
            return "未知步骤：装饰器的绑定方式无法静态验证"
        values = input_map(fields["inputs"], signature(source["code"], binding))
        for node, step in tests(source):
            if bool(predicate(node, values)) != step["taken"]:
                return "输入与第 %s 行的分支结果矛盾，请修改输入或选择其他场景" % step["line"]
    except KeyError:
        return "步骤未知：条件依赖未提供的对象状态、名称或不支持的运算"
    except (ValueError, TypeError, RecursionError, SyntaxError):
        return "步骤未知，请按参数名填写完整 JSON 对象，复杂表达式暂不能验证"
    if fields["condition"] != condition(source):
        return "无法证实改写后的条件，请使用源码条件：" + condition(source)
    return ""


def integer_literal(node):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = integer_literal(node.operand)
        if value is not None:
            return -value if isinstance(node.op, ast.USub) else value
    return None


def boundary(path, text, *, trace=None):
    """Classify transition points of the executed predicates, including relative thresholds."""
    try:
        values = input_map(text, signature(path["code"], saved_binding(path)))
        markers = set()
        for index, (expr, step) in enumerate(tests(path)):
            comparisons = []
            actual = predicate(expr, values, comparisons, trace=trace, position=(index,))
            if bool(actual) != step["taken"]:
                return None
            for node, left, right in comparisons:
                if type(left) is not int or type(right) is not int:
                    continue
                operands = (node.left, node.comparators[0])
                if any(not isinstance(op, ast.Name) and integer_literal(op) is None for op in operands):
                    return None
                variables = {op.id for op in operands if isinstance(op, ast.Name)}
                if abs(left - right) > 1:
                    continue
                # An adjacent change must affect this entire if, including and/or/not.
                for name in variables:
                    for offset in (-1, 1):
                        neighbor = {**values, name: values[name] + offset}
                        if bool(predicate(expr, neighbor)) != step["taken"]:
                            markers.add(f"{ast.unparse(node)}:{left - right}")
        return ",".join(sorted(markers))
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
        return None


def witness(code, path, binding="function"):
    """Find a small concrete example. No result means unknown, never 'unreachable'."""
    if path.get("unknown"):
        return None
    try:
        params = signature(code, binding)
        if len(params) > 8:
            return None
        clauses = tests(path)
        domains = {}
        for name, kind in params.items():
            counterparts = []
            for expr, _ in clauses:
                for node in ast.walk(expr):
                    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
                        continue
                    left, right = node.left, node.comparators[0]
                    for operand, other in ((left, right), (right, left)):
                        if isinstance(operand, ast.Name) and operand.id == name:
                            counterparts.append(other)
            limits = [n.value if isinstance(n, ast.Constant) else integer_literal(n)
                      for n in counterparts if isinstance(n, ast.Constant) or integer_literal(n) is not None]
            if kind == "bool" or (not kind and not counterparts):
                options = [False, True]
            elif kind == "str" or (not kind and any(type(x) is str for x in limits)):
                options = [*limits, "", "sample"]
            elif kind in ("int", ""):
                options = [k + d for k in limits if type(k) is int for d in (0, -1, 1)]
                options += [1, 0, 2, -1]
            else:
                return None
            domains[name] = list(dict.fromkeys(options))[:24]
        for row in itertools.islice(itertools.product(*domains.values()), 512):
            values = dict(zip(params, row))
            try:
                matches = all(bool(predicate(node, values)) == step["taken"] for node, step in clauses)
            except (ValueError, TypeError, KeyError):
                # A different input can short-circuit an unsupported expression.
                continue
            if matches:
                return json.dumps(values, ensure_ascii=False)
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
        pass
    return None
