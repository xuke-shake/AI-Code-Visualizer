"""Check direct claims against complete, unconditional literal returns."""

import ast
import re
import textwrap


_NUMBER = r"[+-]?[0-9]+(?:\.[0-9]+)?"
_LITERAL = rf"{_NUMBER}|true|false|none|['\"][^'\"\r\n]{{1,80}}['\"]"
_RETURN = re.compile(rf"(?:返回(?:值)?(?:是|为)?|\breturns?\s+)(?:\s*)({_LITERAL})(?![\w.])", re.I)
_YUAN = re.compile(rf"({_NUMBER})\s*(?:元\b|元|yuan\b|CNY\b|RMB\b)", re.I)
_FEE = re.compile(r"配送|运费|费用|收费|价格|\b(?:shipping|delivery|fee|price)\b", re.I)
_FREE = re.compile(r"(?<!不)(?:免费|免(?:配送费|运费))|\b(?:is free|free (?:shipping|delivery))\b", re.I)
_STATUS = re.compile(r'(?:状态(?:是|为)|\b(?:status|state)\s+is)\s*["\']?([-\w]+)', re.I)
_NON_ASSERTIVE = re.compile(r"如果|假设|是否|可能|并非|不为|不是|不等于|不免费|\b(?:if|might|not|whether)\b", re.I)


def _complete_function_return(item):
    if item.get("kind") not in {"function", "method"} or (
        item["start_line"], item["end_line"]
    ) != (item.get("symbol_start_line"), item.get("symbol_end_line")):
        return None
    try:
        nodes = ast.parse(textwrap.dedent(item["content"])).body
        if len(nodes) != 1 or not isinstance(nodes[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
            return None
        function = nodes[0]
        doc = ast.get_docstring(function)
        statements = function.body[1:] if doc is not None else function.body
        if len(statements) != 1 or not isinstance(statements[0], ast.Return):
            return None
        expr = statements[0].value
        if not isinstance(expr, (ast.Constant, ast.UnaryOp)):
            return None
        value = ast.literal_eval(expr)
    except (TypeError, ValueError, SyntaxError, RecursionError):
        return None
    if type(value) not in {str, bool, int, float, type(None)}:
        return None
    name = set(function.name.casefold().split("_"))
    yuan = bool(name & {"yuan", "cny", "rmb"} or re.search(r"单位.{0,8}元", doc or ""))
    return value, yuan, bool(name & {"status", "state"} or "状态" in (doc or ""))


def _literal(text):
    return ast.literal_eval({"true": "True", "false": "False", "none": "None"}.get(text.lower(), text))


def _agrees(value, claim):
    if type(value) in {int, float} and type(claim) in {int, float}:
        return value == claim
    return type(value) is type(claim) and value == claim


def contradicts_literal_return(prose: str, evidence: list[dict]) -> bool:
    """Leave conditional or ambiguous conclusions to the evidence reviewer."""
    if _NON_ASSERTIVE.search(prose):
        return False
    facts = [fact for item in evidence if (fact := _complete_function_return(item)) is not None]
    numeric = [value for value, yuan, _ in facts if yuan and type(value) in {int, float}]
    if numeric and _FEE.search(prose):
        claims = [float(figure) for figure in _YUAN.findall(prose)]
        if _FREE.search(prose):
            claims.append(0)
        if len(set(numeric)) == 1 and any(value != numeric[0] for value in claims):
            return True

    states = {value for value, _, status in facts if status and isinstance(value, str)}
    if len(states) == 1 and (claim := _STATUS.search(prose)) and claim[1].isascii():
        if claim[1] != next(iter(states)):
            return True

    # Several different literal returns can support several different subjects.
    # Check only when there is a single, unambiguous cited return value.
    if facts and all(_agrees(facts[0][0], fact[0]) for fact in facts):
        try:
            return any(not _agrees(facts[0][0], _literal(match)) for match in _RETURN.findall(prose))
        except (ValueError, SyntaxError):
            pass
    return False
