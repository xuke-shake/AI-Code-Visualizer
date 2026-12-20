"""Conservative proof for explicitly bound simple branches. Never execute source."""
import ast
import operator
import re
from app.agents.qa_relations import inputs, outcome
import textwrap

from app.agents.qa_answer import InvalidAnswer, _claims, CITATION_MARK


def _result(statements, values):
    for node in statements:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.If):
            test = node.test
            negative = isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
            name = test.operand if negative else test
            if isinstance(name, ast.Name) and type(values.get(name.id)) is bool:
                choice = values[name.id]
            elif isinstance(name, ast.Compare) and len(name.ops)==1:
                operations = {ast.Gt:operator.gt, ast.Lt:operator.lt, ast.LtE:operator.le,
                              ast.GtE:operator.ge, ast.Eq:operator.eq, ast.NotEq:operator.ne}
                op=operations.get(type(name.ops[0]))
                def operand(x):
                    if isinstance(x,ast.Name):
                        return values.get(x.id)
                    if isinstance(x,ast.Constant):
                        return x.value
                a,b=operand(name.left),operand(name.comparators[0])
                if not op or type(a) is not int or type(b) is not int:
                    return None
                choice=op(a,b)
            else:
                return None
            branch = node.body if choice != negative else node.orelse
            if branch:
                return _result(branch, values)
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.Constant):
            return node.value.value
        else:
            return None
    return None


def _bindings(text):
    data = {}
    for key, value in inputs(text):
        if key in data and data[key] != value:
            raise InvalidAnswer(f"分支参数 {key} 同时取相反值")
        data[key] = value
    return data


def _decision(item, values):
    if (item.get("kind") != "function" or item.get("symbol_start_line") != item.get("start_line")
            or item.get("symbol_end_line") != item.get("end_line")):
        return None
    try:
        body = ast.parse(textwrap.dedent(item["content"])).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    if len(body) != 1 or not isinstance(body[0], ast.FunctionDef) or body[0].decorator_list:
        return None
    fn = body[0]
    if not any(isinstance(stmt, ast.If) for stmt in fn.body):
        return None
    params = {a.arg for a in fn.args.args + fn.args.posonlyargs + fn.args.kwonlyargs}
    if not values.keys() <= params:
        return None
    return _result(fn.body, values)


def validate_branches(question, answer, cited, details=None):
    """Every material claim must independently prove its result."""
    checks = [] if details is None else details
    by_id = {str(item["id"]): item for item in cited}
    if len(by_id) != len(cited):
        raise InvalidAnswer("重复引用编号")
    supplied = _bindings(question)
    for key, raw in re.findall(r"(?<![\w.])([A-Za-z_]\w*)\s*=\s*(-?\d{1,16})(?=$|[\s,、，)\x60？?])",question,re.ASCII):
        if key in supplied and (type(supplied[key]) is not int or supplied[key]!=int(raw)):
            raise InvalidAnswer("问题参数存在冲突")
        supplied[key]=int(raw)
    for claim in _claims(answer):
        ids = CITATION_MARK.findall(claim)
        prose = CITATION_MARK.sub("", claim)
        if not re.search(r"\w", prose):
            continue
        entry = {"citations": ids, "status": "unverified", "reason": "条件、参数作用域或返回值未被完整证明"}
        checks.append(entry)
        if not ids:
            continue
        if len(ids) != len(set(ids)) or set(ids) - by_id.keys():
            raise InvalidAnswer("分支结论引用缺失、重复或越界")
        try:
            explicit = _bindings(prose)
        except InvalidAnswer:
            entry["status"] = "contradicted"
            raise
        if any(k in supplied and supplied[k] != v for k, v in explicit.items()):
            entry["status"] = "contradicted"
            raise InvalidAnswer("回答给出的分支输入与问题不符")
        from app.agents.qa_facts import action_conflict
        conflict = action_conflict(prose, [by_id[i]["content"] for i in ids])
        if conflict:
            entry["status"] = "contradicted"
            raise InvalidAnswer(conflict)
        if supplied and not explicit.keys() <= supplied.keys():
            entry["reason"] = "回答附加问题未给出的条件"
            continue
        outcomes = [_decision(by_id[i], supplied | explicit) for i in ids]
        known = {(type(x),x) for x in outcomes if type(x) in (str,int,float,bool)}
        if len(known) != 1:
            continue
        from app.agents.qa_facts import facts
        literals = {ts[0] for kind,ts in facts([by_id[i]["content"] for i in ids]) if kind=="return"}
        decision = outcome(prose, next(iter(known))[1], literals)
        if decision.state == "contradicted":
            entry.update(status=decision.state, reason=decision.reason)
            raise InvalidAnswer(decision.reason)
        if all(x is not None for x in outcomes):
            entry.update(status=decision.state, reason=decision.reason)
    return "verified" if checks and all(c["status"] == "verified" for c in checks) else "unverified"
