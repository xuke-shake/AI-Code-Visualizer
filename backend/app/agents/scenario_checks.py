"""Check a bounded subset of Python predicates against JSON data. Never import uploaded code."""

import ast
import itertools
import json
import operator
import textwrap

OPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}

CONDITION_LIMIT = 1000


def _name_constants(node, name):
    """Collect literal comparands of comparisons that mention ``name``."""
    if isinstance(node, ast.Compare):
        operands = [node.left, *node.comparators]
        if not any(isinstance(item, ast.Name) and item.id == name for item in operands):
            return []
        return [
            item.value
            for item in operands
            if isinstance(item, ast.Constant)
            and type(item.value) in (bool, int, str, type(None))
        ]
    if isinstance(node, ast.BoolOp):
        return [value for part in node.values for value in _name_constants(part, name)]
    if isinstance(node, ast.UnaryOp):
        return _name_constants(node.operand, name)
    return []


def _mentions_name(node, name):
    if isinstance(node, ast.Compare):
        operands = [node.left, *node.comparators]
        return any(isinstance(item, ast.Name) and item.id == name for item in operands)
    if isinstance(node, ast.BoolOp):
        return any(_mentions_name(part, name) for part in node.values)
    if isinstance(node, ast.UnaryOp):
        return _mentions_name(node.operand, name)
    return False


def predicate(node, values):
    if isinstance(node, ast.Name):
        return values[node.id]
    if isinstance(node, ast.Constant) and type(node.value) in (bool, int, str, type(None)):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not predicate(node.operand, values)
    if isinstance(node, ast.BoolOp):
        terms = (predicate(part, values) for part in node.values)
        return all(terms) if isinstance(node.op, ast.And) else any(terms)
    if isinstance(node, ast.Compare):
        left = predicate(node.left, values)
        for op, comparator in zip(node.ops, node.comparators):
            # ``is`` for strings/large integers is implementation-dependent;
            # only None/True/False have reliable singleton identity from JSON.
            if isinstance(op, (ast.Is, ast.IsNot)) and not (
                isinstance(comparator, ast.Constant)
                and (comparator.value is None or type(comparator.value) is bool)
            ):
                raise ValueError("unsupported identity comparison")
            right = predicate(comparator, values)
            if not OPS[type(op)](left, right):
                return False
            left = right
        return True
    raise ValueError("unsupported expression")


def condition(path):
    text = (
        " 且 ".join(f"{s['test']} {'成立' if s['taken'] else '不成立'}" for s in path["steps"])
        or "直接进入函数"
    )
    return text[:CONDITION_LIMIT]


def signature(code, include_receiver=False):
    fn = ast.parse(textwrap.dedent(code)).body[0]
    args = fn.args
    if args.vararg or args.kwarg or args.posonlyargs:
        raise ValueError("unsupported signature")
    positional = list(args.args)
    # Methods receive self/cls from the call site; they are not user input for
    # reaching a branch.  The receiver remains optional in validation so
    # scenarios saved by earlier versions (which included it) keep working.
    if (
        not include_receiver
        and positional
        and positional[0].arg in {"self", "cls"}
    ):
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


def input_values(code, text):
    """Validate JSON input, accepting the legacy self/cls field for methods."""
    try:
        return input_map(text, signature(code))
    except ValueError:
        return input_map(text, signature(code, include_receiver=True))


def issue(source, fields, login_code):
    if source.get("unknown"):
        return "未知步骤：" + source["unknown"]
    if fields["start"] > source["line"] or fields["end"] < source["end_line"]:
        return "依据未包含本路径的结果行"
    steps = source["steps"]
    if steps and fields["start"] > steps[-1]["line"]:
        return "缺少第 %s 行的分支条件，请扩大源码依据范围" % steps[-1]["line"]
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
    try:
        values = input_values(source["code"], fields["inputs"])
        for node, step in tests(source):
            if bool(predicate(node, values)) != step["taken"]:
                return "输入与第 %s 行的分支结果矛盾，请修改输入或选择其他场景" % step["line"]
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
        return "步骤未知，请按参数名填写完整 JSON 对象，复杂表达式暂不能验证"
    if fields["condition"] != condition(source):
        return "无法证实改写后的条件，请使用源码条件：" + condition(source)
    return ""


def boundary(path, text):
    """Compute integer transition points independently of the model's free-text label."""
    try:
        values = input_values(path["code"], text)
        markers = []
        for expr, _ in tests(path):
            try:
                original = bool(predicate(expr, values))
            except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
                continue
            for name, number in values.items():
                if type(number) is not int:
                    continue
                for candidate in (number - 1, number + 1):
                    changed = dict(values)
                    changed[name] = candidate
                    try:
                        different = bool(predicate(expr, changed)) != original
                    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
                        continue
                    if different:
                        markers.append(f"{name}={number}")
                        break
        return ",".join(sorted(set(markers)))
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
        return None


def witness(code, path):
    """Find a small concrete example. No result means unknown, never 'unreachable'."""
    if path.get("unknown"):
        return None
    try:
        params = signature(code)
        if len(params) > 8:
            return None
        clauses = tests(path)
        domains = {}
        for name, kind in params.items():
            limits = [
                value
                for expr, _ in clauses
                for value in _name_constants(expr, name)
            ]
            compared = any(_mentions_name(expr, name) for expr, _ in clauses)
            if kind == "bool" or (not kind and not compared):
                options = [False, True]
            elif kind == "str" or (not kind and any(type(x) is str for x in limits)):
                options = [*limits, "", "sample"]
            elif kind in ("int", ""):
                options = [k + d for k in limits if type(k) is int for d in (0, -1, 1)]
                if kind == "":
                    options.extend(
                        value for value in limits if value is None or type(value) is bool
                    )
                options += [1, 0, 2, -1]
            else:
                return None
            domains[name] = list(dict.fromkeys(options))[:24]
        for row in itertools.islice(itertools.product(*domains.values()), 512):
            values = dict(zip(params, row))
            if all(bool(predicate(node, values)) == step["taken"] for node, step in clauses):
                return json.dumps(values, ensure_ascii=False)
    except (ValueError, TypeError, KeyError, RecursionError, SyntaxError):
        pass
    return None
