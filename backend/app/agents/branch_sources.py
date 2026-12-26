"""Check mutually exclusive source citations and prove retained Python defaults.

Use a narrow proof: both the choice producer and its positive assignment must
already have citations in the same function. Never infer a location by searching
for the label in an unrelated file.
"""
import ast
import re
from collections import defaultdict

from app.agents.source_matches import exits_path, iteration_state, python_truth as _truth_on_failure
from app.tools.diagram_evidence import MAX_SOURCE_LOCATIONS, pack_locations, read_graph, source_locations


def _choices(graph):
    groups = defaultdict(list)
    for origin, end, arrow, label in graph.links:
        if arrow == "-->":
            label = (label or "").strip().lower()
            if re.fullmatch(r"(?:失败|校验失败|生成失败|未通过|否)(?:(?:或|，|,|则)(?:回退|降级|改用规则图|沿用规则图))?", label):
                label = "否" if label.startswith("否") else "失败"
            groups[origin].append((end, label))
    signatures = graph.object_signatures()
    for origin, edges in groups.items():
        if len(edges) != 2:
            continue
        positive = [k for k, label in edges if label in ("成功", "是", "可用", "通过", "yes", "success", "true")]
        negative = [k for k, label in edges if label in ("失败", "否", "不可用", "未通过", "no", "failure", "false")]
        if positive and negative and positive != negative:
            # “失败？”的“是”意味着失败。明确标注成功/失败的边不受问法影响。
            question = re.sub(r"\s+", "", signatures.get(origin, ("",))[0])
            question = re.sub("是不是|有没有|有无", "是否", question)
            if (all(label in ("是", "否", "yes", "no", "true", "false") for _, label in edges)
                    and re.search(r"(?:失败|(?:未|不|没有)(?:能)?通过(?:校验|验证|检查)?|不成功|未成功|没有成功|不可用|无效|"
                                  r"异常|出错|报错|错误|超时|为空|空结果|(?:没有|未)(?:能)?(?:生成|返回|得到|输出)(?:有效的?)?结果|"
                                  r"failed|failure|invalid)(?:了|了吗|吗|了么|了没|么|呢)?[?？]?$", question, re.I)
                    and not re.search(r"(?:没有|未|不|不是|并非)(?:发生|出现|返回|生成)?(?:失败|异常|报错|出错|错误|超时|无效|为空|空结果)", question)):
                yield origin, negative[0], positive[0]
            else:
                yield origin, positive[0], negative[0]


def _assignment(node):
    if isinstance(node, ast.AnnAssign):
        target, value = node.target, node.value
    elif isinstance(node, ast.Assign) and len(node.targets) == 1:
        target, value = node.targets[0], node.value
    else:
        return None
    if isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple) and target.elts and value.elts:
        target, value = target.elts[0], value.elts[0]
    if isinstance(target, ast.Name) and isinstance(value, ast.Name):
        return target.id, value.id


def _rejects_value(parents, guard, choice):
    """A failed validation may clear the candidate before its final guard."""
    if not guard.body or guard.orelse:
        return False
    clear = guard.body[0]
    name = choice.test.id
    if not (isinstance(clear, ast.Assign) and len(clear.targets) == 1
            and isinstance(clear.targets[0], ast.Name) and clear.targets[0].id == name
            and isinstance(clear.value, ast.Constant) and (clear.value.value is None or clear.value.value is False)):
        return False
    # Only follow a straight fall-through path, possibly nested in other if bodies.
    # A reset in a different function, loop, or exclusive arm proves nothing.
    child = guard
    while parents.get(child) is not parents.get(choice):
        outer = parents.get(child)
        if (not isinstance(outer, ast.If) or child not in outer.body
                or not isinstance(outer.test, ast.Name) or outer.test.id != name):
            return False
        child = outer
    parent = parents[choice]
    if not any(child in suite and choice in suite and suite.index(child) < suite.index(choice)
               for suite in (getattr(parent, "body", ()), getattr(parent, "orelse", ()))):
        return False
    return not any(
        (clear.end_lineno, clear.end_col_offset) <= (n.lineno, n.col_offset) and n.lineno < choice.lineno and (
            isinstance(n, (ast.Return, ast.Raise, ast.Continue, ast.Break))
            or (isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del)))
        ) for n in parents if isinstance(n, (ast.stmt, ast.Name))
    )


def _choice(parents, producer, success):
    choices = [node for node in parents if isinstance(node, ast.If) and isinstance(node.test, ast.Name)
               and node.body[0].lineno <= success <= node.body[-1].end_lineno
               and producer <= node.lineno]
    # A decision can cite the guard itself, or the line that produced its value.
    direct = [node for node in choices if producer == node.lineno]
    if direct:
        return direct[0] if len(direct) == 1 else None
    writes = [n.id for n in parents if isinstance(n, ast.Name)
              and isinstance(n.ctx, (ast.Store, ast.Del)) and n.lineno == producer]
    # 一行内多次写入同一变量时，行号不能证明是哪一个结果进入了判断。
    candidates = [node for node in choices if writes.count(node.test.id) == 1]
    if not candidates:
        guards = [n for n in parents if isinstance(n, ast.If) and n.lineno == producer]
        candidates = [node for node in choices if any(_rejects_value(parents, g, node) for g in guards)]
    if len(candidates) != 1:
        return
    choice = candidates[0]
    # A subsequent unconditional assignment in the same block supersedes the
    # cited producer. Conditional invalidation of a result is still allowed.
    parent = parents[choice]
    if any(producer < node.lineno < choice.lineno and isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete))
           and any(isinstance(n, ast.Name) and n.id == choice.test.id and isinstance(n.ctx, (ast.Store, ast.Del))
                   for n in ast.walk(node)) for node in getattr(parent, "body", ())):
        return
    return choice


def _binds(node, name):
    if isinstance(node, ast.Name):
        return node.id == name and isinstance(node.ctx, (ast.Store, ast.Del))
    if isinstance(node, ast.alias):
        return (node.asname or node.name.partition(".")[0]) == name
    if isinstance(node, (ast.MatchAs, ast.MatchStar, ast.ExceptHandler)):
        return node.name == name
    return isinstance(node, ast.MatchMapping) and node.rest == name


def _writes(node, name):
    return any(_binds(n, name) for n in ast.walk(node))


def _case_applies(subject, pattern, failed_name):
    """Only use a truth value as a bool identity when the subject is a bool."""
    if isinstance(pattern, ast.MatchAs):
        return True if pattern.pattern is None else _case_applies(subject, pattern.pattern, failed_name)
    if isinstance(pattern, ast.MatchOr):
        options = [_case_applies(subject, part, failed_name) for part in pattern.patterns]
        return True if True in options else None if None in options else False
    if isinstance(pattern, ast.MatchSingleton):
        if isinstance(subject, ast.Constant):
            return subject.value is pattern.value
        if ((isinstance(subject, ast.Call) and isinstance(subject.func, ast.Name) and subject.func.id == "bool")
                or (isinstance(subject, ast.UnaryOp) and isinstance(subject.op, ast.Not))):
            truth = _truth_on_failure(subject, failed_name)
            return None if truth is None else truth is pattern.value


def _record_fields(parents):
    # A direct field of a local data record can carry the result. Arbitrary
    # calls (including len, bool, format and conversions) prove no such thing.
    fields = set()
    for cls, parent in parents.items():
        if not isinstance(cls, ast.ClassDef) or not isinstance(parent, ast.Module) or cls.bases:
            continue
        if not any(isinstance(d, ast.Name) and d.id == "dataclass" for d in cls.decorator_list):
            continue
        if any(isinstance(n, ast.FunctionDef) and n.name in ("__init__", "__post_init__") for n in cls.body):
            continue
        fields.update((cls.name, n.target.id) for n in cls.body
                      if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name))
    return fields


def _returns_target(value, target, failed, fields):
    if isinstance(value, ast.IfExp):
        known = _truth_on_failure(value.test, failed)
        if known is None:
            return False
        value = value.body if known else value.orelse
    if isinstance(value, ast.Call):
        if not isinstance(value.func, ast.Name):
            return False
        values = [kw.value for kw in value.keywords if (value.func.id, kw.arg) in fields]
    elif isinstance(value, (ast.List, ast.Tuple)):
        values = value.elts
    elif isinstance(value, ast.Dict):
        values = value.values
    else:
        values = [value]
    return any(isinstance(v, ast.Name) and v.id == target for v in values)


def _failure_reaches_output(parents, choice, target):
    """Keep fall-through, reassignment, return and exit distinct across finally."""
    fields = _record_fields(parents)
    failed = choice.test.id
    # Once another statement can update the tested variable its original
    # truth value is no longer a reliable fact for subsequent conditions.
    def affects_decision(node):
        # Ignore stores in another scope and paths excluded by this decision.
        child = node
        while child in parents:
            parent = parents[child]
            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                return parent is scope
            if isinstance(parent, ast.If):
                truth = _truth_on_failure(parent.test, failed)
                if (truth is False and child in parent.body) or (truth is True and child in parent.orelse):
                    return False
            child = parent
        return False

    scope = choice
    while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        scope = parents[scope]
    writes = [n.lineno for n in parents if _binds(n, failed)
              and n.lineno > choice.lineno and affects_decision(n)]
    changed_at = min(writes, default=float("inf"))

    def resume(paths, body):
        if "next" in paths:
            return (paths - {"next"}) | walk(body)
        return paths

    def cleanup(paths, finalbody):
        if not finalbody:
            return paths
        final = walk(finalbody)
        out = set()
        # A return/raise in finally overrides a pending return. Rebinding a
        # local variable alone cannot change a previously evaluated return.
        if "next" in final:
            out.update(paths)
        if "changed" in final:
            out.update("changed" if p == "next" else p for p in paths)
        if "lost" in final:
            out.add("lost")
        if "kept" in final:
            out.add("kept" if paths - {"changed"} else "lost")
        return out

    def walk(body):
        outcomes = {"next"}
        for stmt in body:
            if "next" not in outcomes:
                break
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if stmt.name == target:
                    outcomes = (outcomes - {"next"}) | {"changed"}
                continue
            outcomes.remove("next")
            known_name = failed if stmt.lineno < changed_at else None
            if isinstance(stmt, ast.If):
                if _writes(stmt.test, target):
                    outcomes.add("changed")
                    continue
                known = _truth_on_failure(stmt.test, known_name)
                if known is not False:
                    outcomes.update(walk(stmt.body))
                if known is not True:
                    outcomes.update(walk(stmt.orelse))
            elif isinstance(stmt, ast.Return):
                kept = _returns_target(stmt.value, target, known_name, fields)
                outcomes.add("kept" if kept and not _writes(stmt, target) else "lost")
            elif isinstance(stmt, (ast.Raise, ast.Break, ast.Continue)):
                outcomes.add("lost")
            elif isinstance(stmt, ast.Try):
                paths = resume(walk(stmt.body), stmt.orelse)
                # An exception that bypasses an overwrite is not evidence of
                # normal fallback. Only follow the demonstrated normal path.
                outcomes.update(cleanup(paths, stmt.finalbody))
            elif isinstance(stmt, ast.Match):
                if _writes(stmt.subject, target):
                    outcomes.add("changed")
                    continue
                for case in stmt.cases:
                    matches = _case_applies(stmt.subject, case.pattern, known_name)
                    if matches is False:
                        continue
                    if _writes(case.pattern, target) or (case.guard and _writes(case.guard, target)):
                        outcomes.add("changed")
                        break
                    guard = _truth_on_failure(case.guard, known_name) if case.guard else True
                    if guard is not False:
                        outcomes.update(walk(case.body))
                    if matches is True and guard is True:
                        break
                else:
                    outcomes.add("next")
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                state = iteration_state(stmt.iter) if isinstance(stmt, ast.For) else None
                if _writes(stmt.iter, target):
                    outcomes.add("changed")
                elif state is False:
                    outcomes.update(walk(stmt.orelse))
                elif _writes(stmt.target, target) or any(_writes(n, target) for n in stmt.body):
                    outcomes.add("changed")
                else:
                    body = walk(stmt.body)
                    if state is None and body != {"next"}:
                        # Unknown iteration count cannot prove fall-through.
                        outcomes.add("lost")
                    else:
                        outcomes.update(resume(body, stmt.orelse))
            elif isinstance(stmt, ast.While) and _truth_on_failure(stmt.test, known_name) is not None:
                if _truth_on_failure(stmt.test, known_name):
                    # Do not infer an exit or a surviving value from an unknown iteration.
                    loop = walk(stmt.body)
                    if "kept" in loop:
                        outcomes.add("kept")
                    elif any(isinstance(n, ast.Break) for n in ast.walk(stmt)) and not _writes(stmt, target):
                        outcomes.add("next")
                    else:
                        outcomes.add("lost")
                else:
                    outcomes.update(walk(stmt.orelse))
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                if any(_writes(item, target) for item in stmt.items):
                    outcomes.add("changed")
                else:
                    outcomes.update(walk(stmt.body))
            elif _writes(stmt, target):
                outcomes.add("changed")
            else:
                outcomes.add("next")
        return outcomes

    paths = walk(choice.orelse)
    child = choice
    while child in parents:
        parent = parents[child]
        if isinstance(parent, (ast.For, ast.AsyncFor, ast.While)):
            return False  # another iteration can replace this choice
        for field in ("body", "orelse", "finalbody"):
            suite = getattr(parent, field, ())
            if isinstance(suite, list) and child in suite:
                paths = resume(paths, suite[suite.index(child) + 1:])
                if isinstance(parent, ast.Try):
                    if field == "body":
                        paths = resume(paths, parent.orelse)
                    if field != "finalbody":
                        paths = cleanup(paths, parent.finalbody)
                break
        if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
            break
        child = parent
    return "kept" in paths


def _default(parents, choice, producer, success, label):
    """Find a dominating assignment unchanged along the negative path."""
    if not _assignment(choice.body[0]) or choice.body[0].lineno != success:
        return
    target, value = _assignment(choice.body[0])
    if choice.test.id != value or re.search("占位|终止|退出|抛出|placeholder", label, re.I):
        return
    if any(isinstance(n, (ast.Yield, ast.YieldFrom))
           for arm in choice.orelse for n in ast.walk(arm)):
        return
    # Walk enclosing statement lists, never crossing a function boundary.
    child = choice
    default = None
    while child in parents:
        parent = parents[child]
        body = getattr(parent, "body", None)
        if isinstance(body, list) and child in body:
            for node in reversed(body[:body.index(child)]):
                if _assignment(node) and _assignment(node)[0] == target:
                    default = node
                    break
        if default is not None or isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            break
        child = parent
    if not default or not default.lineno < producer or default.lineno != default.end_lineno:
        return
    if not _failure_reaches_output(parents, choice, target):
        return
    if "规则" in label and not re.search("rule|规则", _assignment(default)[1], re.I):
        return
    # The producer must actually assign the tested result. Refuse if the
    # default could be overwritten/deleted before the test or in its else arm.
    for n in parents:
        if _binds(n, target):
            if (default.end_lineno, default.end_col_offset) <= (n.lineno, n.col_offset) and (
                n.lineno < choice.lineno or (choice.orelse and choice.orelse[0].lineno <= n.lineno <= choice.end_lineno)
            ):
                return
    return default.lineno


def _contradictions(parents, choice, success, label):
    """Only exclude assignments demonstrably unrelated to retaining the original output."""
    first = choice.body[0]
    assignment = _assignment(first)
    if (not assignment or first.lineno != success or assignment[1] != choice.test.id
            or re.search("占位|终止|退出|抛出|placeholder", label, re.I)):
        return set()
    target = assignment[0]
    writes = {n.lineno for n in parents if _binds(n, target)}
    # A write after this decision (e.g. a second validation) is not the retained default.
    invalid = {line for line in writes if line > choice.end_lineno}
    earlier = {line for line in writes if line < choice.lineno}
    if not _failure_reaches_output(parents, choice, target):
        invalid.update(earlier)
    elif earlier:
        # Even a directly quoted assignment must still reach the choice.
        # A subsequent write invalidates any earlier value as proof.
        invalid.update(earlier - {max(earlier)})
    for stmt in choice.orelse:
        if exits_path(stmt):
            # The failure path cannot reach code following this exit.
            invalid.update(n.lineno for n in parents if isinstance(n, (ast.stmt, ast.expr)) and n.lineno > stmt.end_lineno)
            break
    return invalid


def _guarded_producer(parents, anchor, success):
    """A cited gate may wrap the producer and the final use of its value.

    Require one assignment from a call, in the same suite as the decision.
    Nested checks may clear that value but cannot stand in for its final test.
    """
    for choice, gate in parents.items():
        if not (isinstance(choice, ast.If) and isinstance(choice.test, ast.Name)
                and isinstance(gate, (ast.If, ast.FunctionDef, ast.AsyncFunctionDef, ast.Try)) and choice in gate.body
                and choice.body[0].lineno == success and _assignment(choice.body[0])):
            continue
        name = choice.test.id
        earlier = gate.body[:gate.body.index(choice)]
        # The model may cite only the initial test before validation. Require
        # the same candidate, producer and suite as the final assignment.
        activation = isinstance(gate, ast.If) and gate.lineno == anchor
        preliminary = any(isinstance(n, ast.If) and n.lineno == anchor and isinstance(n.test, ast.Name)
                          and n.test.id == name for n in earlier)
        if not (activation or preliminary):
            continue
        writes = [n for stmt in earlier for n in ast.walk(stmt)
                  if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del))]
        producers = []
        for write in writes:
            stmt = parents[write]
            if isinstance(stmt, ast.Tuple):
                stmt = parents[stmt]
            if isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add):
                # Only augmenting an already accepted candidate is compatible
                # with this proof. A standalone reassignment is not.
                ancestor = parents.get(stmt)
                while isinstance(ancestor, ast.If) and ancestor not in earlier:
                    ancestor = parents.get(ancestor)
                if (isinstance(ancestor, ast.If) and ancestor in earlier and isinstance(ancestor.test, ast.Name)
                        and ancestor.test.id == name and any(n is stmt for child in ancestor.body for n in ast.walk(child))):
                    continue
                return None
            if not isinstance(stmt, ast.Assign):
                return None
            if stmt in earlier and isinstance(stmt.value, (ast.Call, ast.Await)):
                producers.append(stmt)
            elif not (isinstance(stmt.value, ast.Constant) and stmt.value.value in (None, False)):
                return None
        if (len(producers) == 1 and writes[0].lineno == producers[0].lineno
                and (activation or producers[0].lineno < anchor)):
            return choice, producers[0].lineno


def _classify_auxiliary(row, parents):
    """Keep information about a failure distinct from the operation itself."""
    line = row.get("reference_line")
    if type(line) is not int:
        return row
    for stmt in parents:
        if not isinstance(stmt, (ast.AnnAssign, ast.Assign, ast.Expr)) or not stmt.lineno <= line <= stmt.end_lineno:
            continue
        if isinstance(stmt, ast.AnnAssign) and isinstance(parents[stmt], ast.ClassDef):
            return dict(row, evidence_role="declaration")
        value = stmt.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr in (
            "debug", "info", "warning", "error", "exception", "critical",
        ):
            return dict(row, evidence_role="notice")
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            names = (getattr(t, "id", None) or getattr(t, "attr", "") for t in targets)
            if any(re.search(r"(?:^|_)(?:reason|message|notice|description|detail|hint)$", name, re.I) for name in names):
                return dict(row, evidence_role="notice")
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id in ("print", "warn"):
            return dict(row, evidence_role="notice")
    return row


def _cited_line(row):
    offset = (row.get("reference_line") or 0) - (row.get("start_line") or 0)
    lines = (row.get("code") or "").split("\n")
    return lines[offset] if 0 <= offset < len(lines) and row.get("reference_line") else ""


_SCRIPT_NOTICE = re.compile(
    r"\b(?:(?:return|const|let|var)\s+)?"
    r"(?:(?:console|logger|toast|ElMessage)\s*\.\s*(?:log|debug|info|warn|warning|error|trace|success)\s*\("
    r"|(?:[\w$]+\.)*(?:(?:[\w$]+_)?(?:message|notice|hint|reason|description|detail)"
    r"|[\w$]+(?:Message|Notice|Hint|Reason|Description|Detail))(?:\.value)?\s*=(?!=|>))"
)


def _script_auxiliary(row):
    if not str(row.get("file_path")).lower().endswith((".ts", ".tsx", ".vue")):
        return row
    text = _cited_line(row)
    column = row.get("reference_column")
    for match in _SCRIPT_NOTICE.finditer(text):
        # A recovery and a warning can share a physical line.
        if type(column) is int and not match.start() <= column < match.end():
            continue
        return dict(row, evidence_role="notice")
    return row


def _submission_labels(rows):
    """An async submit response can select a pending arm of a status assignment."""

    if not any(re.search(r"""[(,]\s*['"]async['"]\s*[,)]|\bmode\s*[:=]\s*['"]async['"]""", _cited_line(row))
               for row in rows):
        return rows
    checked = []
    for row in rows:
        label = row.get("location_label") or ""
        text = _cited_line(row)
        if (re.search(r"就绪|完成|成功", label)
                and re.search(r"""\bstatus\s*={2,3}\s*['"]success['"]\s*\?""", text)
                and re.search(r""":\s*['"](?:running|pending|processing|parsing)['"]""", text)):
            row = dict(row, location_label="按提交结果更新状态，异步任务是否完成需另行核对",
                       evidence_role="condition")
        checked.append(row)
    return checked


def reconcile_branches(code, mapping, load_module):
    """Return an isolated mapping. The caller supplies only the matching source revision."""
    graph = read_graph(code)
    if not graph or graph.diagram_type != "flowchart" or not mapping:
        return mapping
    signatures = graph.object_signatures()
    result = dict(mapping)
    parsed = {}

    def parse_source(item):
        path = item.get("file_path")
        if not isinstance(path, str) or not path.endswith(".py") or not item.get("file_id"):
            return None
        key = (path, item.get("file_hash"))
        if key not in parsed:
            text = load_module(item)
            try:
                if text:
                    tree = ast.parse(text)
                    parents = {child: p for p in ast.walk(tree) for child in ast.iter_child_nodes(p)}
                    parsed[key] = parents, text.split("\n")
                else:
                    parsed[key] = None
            except (SyntaxError, ValueError, RecursionError):
                parsed[key] = None
        return parsed[key]

    def reject(node, reason):
        result[node] = dict(node_id=node, object_label=signatures[node][0], diagram_type="flowchart",
                            code="", file_path=None, file_id=None, symbol_id=None, file_hash=None,
                            code_version=None, start_line=None, end_line=None, unresolved=True,
                            object_type="abstract", reason=reason)

    # On history reads a cached inference is a candidate, never evidence for
    # another inference. Rebuild it from currently valid, independent anchors.
    old_defaults = {}
    for node in signatures.keys() & result.keys():
        rows = source_locations(result[node])
        checked = _submission_labels(rows)
        if checked != rows:
            rows = checked
            result[node] = pack_locations(rows)
        independent = []
        for row in rows:
            if row.get("reference_kind") == "branch_guard":
                continue
            if row.get("reference_kind") == "retained_default":
                old_defaults[node, row["file_path"], row["reference_line"]] = row
            else:
                independent.append(row)
        if len(independent) < len(rows):
            if independent:
                result[node] = pack_locations(independent)
            else:
                reject(node, "默认值的分支依据已失效")

    def pairs():
        for origin, yes, no in _choices(graph):
            for base in source_locations(result.get(origin)):
                for pos in source_locations(result.get(yes)):
                    yield origin, yes, no, base, pos

    pending = []
    decision_sites = {}
    for origin, yes, no, base, pos in pairs():
        if any(n not in signatures or not isinstance(result.get(n), dict) for n in (origin, yes, no)):
            continue
        neg = result[no]
        label = signatures[no][0]
        if not re.search(r"回退|退回|沿用|保留|降级|默认|兜底|fallback|default|retain", label, re.I):
            continue
        if not pos.get("symbol_id") or not str(pos.get("file_path")).endswith(".py"):
            continue
        if any(base.get(k) != pos.get(k) for k in ("symbol_id", "file_id", "file_path", "file_hash", "code_version")):
            continue
        if not all(item.get("reference_line") and item.get("object_label") == signatures[key][0]
                   and not item.get("unresolved") for key, item in ((origin, base), (yes, pos))):
            continue
        path = pos["file_path"]
        key = (path, pos.get("file_hash"))
        parse_source(pos)
        if not parsed[key]:
            continue
        parents, lines = parsed[key]
        if any(not all(type(n.get(k)) is int for k in ("start_line", "reference_line", "end_line"))
               or not (1 <= n["start_line"] <= n["reference_line"] <= n["end_line"] <= len(lines))
               or "\n".join(lines[n["start_line"]-1:n["end_line"]]) != n.get("code") for n in (base, pos)):
            continue
        anchor, success = base["reference_line"], pos["reference_line"]
        choice = _choice(parents, anchor, success)
        producer = anchor
        if not choice:
            gated = _guarded_producer(parents, anchor, success)
            if not gated:
                continue
            choice, producer = gated
        line = _default(parents, choice, producer, success, label)
        invalid = _contradictions(parents, choice, pos["reference_line"], label)
        rows = source_locations(neg)
        kept = [
            row for row in rows if not (
                row.get("file_path") == path and type(row.get("reference_line")) is int
                and (choice.lineno <= row["reference_line"] <= choice.body[-1].end_lineno
                     or (row.get("symbol_id") == pos["symbol_id"] and row["reference_line"] in invalid))
            )
        ]
        if len(kept) < len(rows):
            if kept:
                result[no] = pack_locations(kept)
            else:
                reject(no, "失败操作引用了成功分支或后续改写，无法确认对应关系")
        if not line:
            continue
        same_line = next((row for row in kept if row.get("file_path") == path
                          and row.get("reference_line") == line), old_defaults.get((no, path, line)))
        default = dict(pos, node_id=no, object_label=label, start_line=line, end_line=line,
                       reference_line=line, reference_kind="retained_default", guard_line=choice.lineno,
                       code=lines[line-1], evidence_nodes=[origin, yes], unresolved=False)
        default.pop("location_label", None)
        if same_line and (same_line.get("reference_kind") != "retained_default" or same_line.get("also_cited")):
            default["also_cited"] = True
        if same_line and same_line.get("location_label"):
            default["location_label"] = same_line["location_label"]
        pending.append((origin, yes, no, base, pos, default))
        if (signatures[origin][1:] == ("decision",) or signatures[origin][0].endswith(("?", "？"))):
            site = origin, yes, no, path, choice.lineno
            if site not in decision_sites or producer < decision_sites[site][0]:
                decision_sites[site] = producer, lines, parents, choice.test.id
    # A single line cited for different operations cannot by itself establish
    # which operation ran. Keep other, independent citations on the diagram.
    by_site = defaultdict(set)
    for node, item in result.items():
        if node in signatures:
            for row in source_locations(item):
                if row.get("reference_line"):
                    by_site[row["file_path"], row["reference_line"]].add(signatures[node][0])
    conflicts = {site for site, labels in by_site.items() if len(labels) > 1}
    if conflicts:
        for node in signatures.keys() & result.keys():
            rows = source_locations(result[node])
            kept = [r for r in rows if (r["file_path"], r.get("reference_line")) not in conflicts]
            if len(kept) != len(rows):
                if kept:
                    result[node] = pack_locations(kept)
                else:
                    reject(node, "不同业务动作引用同一行，无法确认对应关系")

    # Resolve conflicts before publishing derived references. Both supporting
    # rows (not merely their nodes) must survive, even with multi-site nodes.
    candidates = []
    for origin, yes, no, base, pos, default in pending:
        if base not in source_locations(result[origin]) or pos not in source_locations(result[yes]):
            continue
        site = default["file_path"], default["reference_line"]
        by_site[site].add(signatures[no][0])
        candidates.append((no, site, default))
    for no, site, default in candidates:
        if len(by_site[site]) != 1:
            continue
        origin, yes = default["evidence_nodes"]
        path, guard = default["file_path"], default["guard_line"]
        old = source_locations(result[no])
        metadata = parsed.get((path, default["file_hash"]))
        if metadata:
            old = [row for row in old if row.get("file_path") != path or row.get("symbol_id") == default["symbol_id"]
                   or _classify_auxiliary(row, metadata[0]).get("evidence_role") != "declaration"]
        result[no] = pack_locations([default, *old])
        info = decision_sites.get((origin, yes, no, path, guard))
        if not info:
            continue
        producer, lines, parents, variable = info
        refs = source_locations(result[origin])
        direct = next((r for r in refs if (r["file_path"], r["reference_line"]) == (path, guard)), None)
        if not direct and (by_site.get((path, guard)) or len(refs) >= MAX_SOURCE_LOCATIONS):
            continue
        # This is proved by the guard on the successful assignment, not by
        # assuming that every validation in the enclosing function executed.
        guard_row = direct or dict(default, node_id=origin, object_label=signatures[origin][0],
                                   start_line=guard, end_line=guard, reference_line=guard, code=lines[guard-1],
                                   reference_kind="branch_guard", evidence_nodes=[yes, no])
        if not direct:
            guard_row.pop("also_cited", None)
            guard_row["location_label"] = "决定是否采用结果的条件"
        supporting = []
        for row in refs:
            if row["file_path"] == path and row.get("symbol_id") == default["symbol_id"]:
                number = row["reference_line"]
                if number == guard:
                    continue
                if number < producer:
                    row = dict(row, evidence_role="precondition")
                elif producer < number < guard:
                    # A check inside a narrower conditional cannot establish the
                    # outcome of the general decision (it may never run).
                    if any(isinstance(n, ast.If) and producer < n.lineno <= number <= n.end_lineno
                           and not (isinstance(n.test, ast.Name) and n.test.id == variable)
                           for n in parents):
                        continue
                    row = dict(row, evidence_role="secondary_check")
            supporting.append(row)
        result[origin] = pack_locations([guard_row, *supporting])

    # Even without a provable default, a message or field declaration can
    # explain a fallback but cannot establish that it executed.
    for node, signature in signatures.items():
        if not re.search(r"回退|退回|沿用|保留|降级|默认|兜底|fallback|default|retain", signature[0], re.I):
            continue
        rows = source_locations(result.get(node))
        if rows:
            tagged = []
            for row in rows:
                info = parse_source(row)
                tagged.append(_classify_auxiliary(row, info[0]) if info else _script_auxiliary(row))
            tagged.sort(key=lambda r: r.get("evidence_role") in ("notice", "declaration"))
            result[node] = pack_locations(tagged)
    return result
