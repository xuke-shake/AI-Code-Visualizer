"""Validate model excerpts against executable tokens of the original indexed module."""
import ast
import re
from html import unescape

from tree_sitter import Language, Parser

from app.parsing.tree_parser import PY_LANGUAGE
from app.parsing.vue_parser import empty_iteration, event_attributes, literal_state, type_only, typescript_tree, vue_runtime


def _hide_dead_script(root, visible):
    """Exclude known dead statements without crossing function boundaries."""
    exited = set()
    breakable = set()
    pending = [(root, False)]

    def hide(node):
        visible[node.start_byte:node.end_byte] = bytes(node.end_byte - node.start_byte)

    while pending:
        node, visited = pending.pop()
        if not visited:
            pending.append((node, True))
            pending.extend((child, False) for child in node.named_children)
            continue
        if node.type in ("return_statement", "throw_statement", "break_statement", "continue_statement"):
            exited.add(node.id)
            if node.type == "break_statement":
                owner = node.parent
                while owner and owner.type not in ("switch_statement", "while_statement", "do_statement",
                                                   "for_statement", "for_in_statement"):
                    owner = owner.parent
                if owner:
                    breakable.add(owner.id)
        elif node.type in ("program", "statement_block", "else_clause", "switch_case", "switch_default"):
            for stmt in node.named_children:
                if node.id in exited:
                    # A declared function is hoisted, even after a return.
                    if stmt.type not in ("function_declaration", "generator_function_declaration"):
                        hide(stmt)
                elif stmt.id in exited:
                    exited.add(node.id)
        elif node.type in ("finally_clause", "catch_clause"):
            body = node.child_by_field_name("body")
            if body and body.id in exited:
                exited.add(node.id)
        elif node.type == "try_statement":
            final = node.child_by_field_name("finalizer")
            handler = node.child_by_field_name("handler")
            body = node.child_by_field_name("body")
            if ((final and final.id in exited)
                    or (body and body.id in exited and (not handler or handler.id in exited))):
                exited.add(node.id)
        elif node.type == "switch_statement":
            body = node.child_by_field_name("body")
            cases = [c for c in body.named_children if c.type in ("switch_case", "switch_default")] if body else []
            # Even a conditional break permits execution after the switch.
            if (node.id not in breakable and any(c.type == "switch_default" for c in cases)
                    and all(c.id in exited for c in cases)):
                exited.add(node.id)
        elif node.type == "binary_expression":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            op = node.child_by_field_name("operator")
            if op and right and op.type in ("&&", "||", "??"):
                truth, nullish = literal_state(left)
                if ((op.type == "&&" and truth is False) or (op.type == "||" and truth is True)
                        or (op.type == "??" and nullish is False)):
                    hide(right)
        elif node.type == "ternary_expression":
            value, _ = literal_state(node.child_by_field_name("condition"))
            if value is not None:
                unreachable = node.child_by_field_name("alternative" if value else "consequence")
                if unreachable:
                    hide(unreachable)
        elif node.type in ("for_statement", "for_in_statement"):
            if node.type == "for_statement":
                empty = literal_state(node.child_by_field_name("condition"))[0] is False
            else:
                empty = empty_iteration(node.child_by_field_name("right"))
            if empty:
                for field in ("body", "increment"):
                    part = node.child_by_field_name(field)
                    if part:
                        hide(part)
        elif node.type in ("if_statement", "while_statement"):
            cond = node.child_by_field_name("condition")
            truth, _ = literal_state(cond)
            yes = node.child_by_field_name("consequence" if node.type == "if_statement" else "body")
            no = node.child_by_field_name("alternative")
            if not cond or not yes:
                continue
            if truth is False:
                hide(yes)
                if no and no.id in exited:
                    exited.add(node.id)
            elif node.type == "while_statement" and truth is True and node.id not in breakable:
                exited.add(node.id)
            elif node.type == "if_statement":
                if truth is True and no:
                    hide(no)
                if yes.id in exited and (truth is True or (no and no.id in exited)):
                    exited.add(node.id)


def _mask(raw, root):
    # Keep byte offsets intact even for non-ASCII text and multiline strings.
    visible = bytearray(raw)
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in ("string", "template_string"):
            visible[node.start_byte:node.end_byte] = b"\0" * (node.end_byte - node.start_byte)
            for part in node.named_children:
                if part.type not in ("interpolation", "template_substitution"):
                    continue
                for expr in part.named_children:
                    if expr.type in ("type_conversion", "format_specifier"):
                        continue
                    visible[expr.start_byte:expr.end_byte] = raw[expr.start_byte:expr.end_byte]
                    stack.append(expr)
        elif type_only(node) or node.type in {
            "type", "type_annotation", "type_arguments", "type_parameters", "type_identifier", "type_query",
            "comment", "regex", "import_statement",
            "import_from_statement", "future_import_statement", "jsx_text", "ERROR",
        }:
            visible[node.start_byte:node.end_byte] = b"\0" * (node.end_byte - node.start_byte)
        else:
            stack.extend(node.named_children)
    if root.type == "program":
        _hide_dead_script(root, visible)
    return visible


_ENTITY = re.compile(rb"&(?:#[xX][0-9A-Fa-f]+|#[0-9]+|[A-Za-z][A-Za-z0-9]+);?")


def _event_mask(value, parser):
    # Parse the same decoded expression Vue sees, then project its mask back to the
    # original bytes. A quote entity can delimit a string containing a fake call.
    decoded = bytearray()
    spans = []
    last = 0
    for entity in _ENTITY.finditer(value):
        decoded.extend(value[last:entity.start()])
        replacement = unescape(entity.group().decode()).encode()
        spans.append((entity.start(), entity.end(), len(decoded), len(replacement)))
        decoded.extend(replacement)
        last = entity.end()
    decoded.extend(value[last:])
    source = bytes(decoded)
    visible = _mask(source, parser.parse(source).root_node)
    result = bytearray()
    last = 0
    for begin, end, offset, size in spans:
        result.extend(visible[last:offset])
        result.extend(value[begin:end] if any(visible[offset:offset + size]) else bytes(end - begin))
        last = offset + size
    result.extend(visible[last:])
    return result


def iteration_state(expr):
    """True for a nonempty literal, False for an empty one, None if unknown."""
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        if not expr.elts:
            return False
        if any(not isinstance(e, ast.Starred) for e in expr.elts):
            return True
    if isinstance(expr, ast.Dict):
        if not expr.keys:
            return False
        if any(k is not None for k in expr.keys):
            return True
    if isinstance(expr, ast.Constant) and isinstance(expr.value, (str, bytes)):
        return bool(expr.value)


def python_truth(test, failed_name=None):
    """Prove constant conditions, optionally under an unchanged failed decision."""
    if isinstance(test, ast.Constant):
        return bool(test.value)
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        a, b, op = test.left, test.comparators[0], test.ops[0]
        if isinstance(a, ast.Constant) and isinstance(b, ast.Constant) and isinstance(op, (ast.Eq, ast.NotEq)):
            return (a.value == b.value) == isinstance(op, ast.Eq)
    if isinstance(test, ast.Name) and test.id == failed_name:
        return False
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        value = python_truth(test.operand, failed_name)
        return None if value is None else not value
    if isinstance(test, ast.BoolOp):
        stop = isinstance(test.op, ast.Or)
        values = [python_truth(item, failed_name) for item in test.values]
        if stop in values:
            return stop
        return None if None in values else not stop
    if (failed_name and isinstance(test, ast.Call) and isinstance(test.func, ast.Name) and test.func.id == "bool"
            and len(test.args) == 1 and not test.keywords):
        return python_truth(test.args[0], failed_name)

def exits_path(statement):
    if isinstance(statement, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
        return True
    if isinstance(statement, ast.If):
        truth = python_truth(statement.test)
        if truth is not None:
            return any(map(exits_path, statement.body if truth else statement.orelse))
        return any(map(exits_path, statement.body)) and any(map(exits_path, statement.orelse))
    if isinstance(statement, ast.While) and python_truth(statement.test) is True:
        return not any(isinstance(n, ast.Break) for n in ast.walk(statement))
    if isinstance(statement, ast.Match):
        last = statement.cases[-1]
        return (isinstance(last.pattern, ast.MatchAs) and last.pattern.pattern is None and last.guard is None
                and all(any(map(exits_path, case.body)) for case in statement.cases))
    if isinstance(statement, ast.Try):
        return (any(map(exits_path, statement.finalbody))
                or ((any(map(exits_path, statement.body)) or any(map(exits_path, statement.orelse)))
                    and all(any(map(exits_path, handler.body)) for handler in statement.handlers)))
    return False


def _hide_unreachable(code, raw, visible):
    """AST offsets are UTF-8 bytes. Only remove paths with a definite exit."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return
    starts = [0] + [m.end() for m in re.finditer(b"\n", raw)]
    def hide(node):
        lo = starts[node.lineno - 1] + node.col_offset
        hi = starts[node.end_lineno - 1] + node.end_col_offset
        visible[lo:hi] = bytes(hi - lo)

    for node in ast.walk(tree):
        truth = python_truth(node.test) if isinstance(node, (ast.If, ast.IfExp, ast.While)) else None
        if isinstance(node, ast.comprehension) and not node.is_async and iteration_state(node.iter) is False:
            hide(node.target)
            for cond in node.ifs:
                hide(cond)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            if any(not g.is_async and iteration_state(g.iter) is False for g in node.generators):
                for part in (node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,):
                    hide(part)
        if isinstance(node, ast.IfExp) and truth is not None:
            hide(node.orelse if truth else node.body)
        if isinstance(node, ast.BoolOp):
            stopped = False
            for value in node.values:
                if stopped:
                    hide(value)
                else:
                    stopped = python_truth(value) is isinstance(node.op, ast.Or)
        for field in ("body", "orelse", "finalbody"):
            suite = getattr(node, field, None)
            if not isinstance(suite, list):
                continue
            dead = (isinstance(node, (ast.If, ast.While)) and truth is not None
                    and truth == (field == "orelse"))
            if isinstance(node, ast.For) and field == "body" and iteration_state(node.iter) is False:
                dead = True
            for stmt in suite:
                if not isinstance(stmt, ast.stmt):
                    continue
                if dead:
                    hide(stmt)
                elif exits_path(stmt):
                    dead = True


def executable_lines(language: str, code: str, path: str = "") -> list[bytes]:
    raw = code.encode()
    if language == "python":
        parser = Parser()
        parser.language = PY_LANGUAGE
        visible = _mask(raw, parser.parse(raw).root_node)
        _hide_unreachable(code, raw, visible)
    elif language == "typescript":
        visible = _mask(raw, typescript_tree(raw, path))
    elif language == "vue":
        visible = bytearray(len(raw))
        starts = [0] + [m.end() for m in re.finditer(b"\n", raw)]
        lines = code.split("\n")

        def byte_offset(line, col):
            return starts[line - 1] + len(lines[line - 1][:col].encode())

        scripts, events = vue_runtime(code)
        for line, col, script, root in scripts:
            start = byte_offset(line, col)
            visible[start:start + len(script)] = _mask(script, root)
        # Only event attributes are source anchors in a template. Parse inline
        # expressions as code so a quoted argument cannot serve as an action.
        import tree_sitter_typescript as ts

        parser = Parser()
        parser.language = Language(ts.language_typescript())
        for line, col, tag in events:
            pos = byte_offset(line, col)
            for start, begin, end in event_attributes(tag.encode()):
                value = raw[pos + begin:pos + end]
                visible[pos + start:pos + begin] = raw[pos + start:pos + begin]
                visible[pos + begin:pos + end] = _event_mask(value, parser)
    else:
        return []
    for newline in re.finditer(b"\n", raw):
        visible[newline.start()] = 10
    return bytes(visible).split(b"\n")


def matching_offsets(fragment, excerpt, visible, *, with_columns=False, require_live_calls=False):
    """Return matches only at identifier boundaries, excluding non-code tokens."""
    # A Python f-string prefix is not an executable identifier. For a whole
    # formatted literal, anchor in the substitution rather than in its text.
    prefix = re.match(r"""(?:(?i:r?f|fr)["'].*?\{(?!\{)|`.*?\$\{)""", excerpt)
    word = re.compile(r"[\w$]").search(excerpt, prefix.end() if prefix else 0)
    if not word:
        return []
    left = r"(?<![\w$])" if word.start() == 0 else ""
    right = r"(?![\w$])" if re.search(r"[\w$]$", excerpt) else ""
    pattern = re.compile(left + re.escape(excerpt) + right)
    # An event citation may include the entire tag. Check the binding itself,
    # never the surrounding title, label, or another attribute on that tag.
    binding = next(event_attributes(excerpt.encode()), None) if excerpt.lstrip().startswith("<") else None
    anchor = binding[0] if binding else len(excerpt[:word.start()].encode())
    # A quoted or unreachable call cannot gain credibility from a live
    # prefix such as a return, log statement or a different event binding.
    anchors = {anchor}
    if require_live_calls:
        # Check optional and generic calls as well as simple calls. Parse the
        # excerpt for expression boundaries, including nested TS type arguments.
        if "(" in excerpt:
            arguments = []
            stack = [typescript_tree(excerpt.encode(), "excerpt.ts")]
            while stack:
                node = stack.pop()
                if node.type in ("call_expression", "new_expression"):
                    fn = node.child_by_field_name("function") or node.child_by_field_name("constructor")
                    if fn and fn.type != "import":
                        # For a method call use the property rather than a receiver
                        # which might itself be a literal.
                        prop = fn.child_by_field_name("property")
                        if prop or fn.type not in ("string", "template_string"):
                            anchors.add((prop or fn).start_byte)
                            args = node.child_by_field_name("arguments")
                            if args and (prop or fn).text not in (
                                b"print", b"debug", b"info", b"log", b"warn", b"warning", b"error", b"exception",
                            ):
                                arguments.extend((a.start_byte, a.end_byte) for a in args.named_children
                                                 if a.type == "string")
                stack.extend(node.named_children)
            # A quoted example, comment or HTML attribute may not produce call
            # nodes. Check the actual spelling, not the start of the containing
            # string (Python f-strings can contain executable substitutions).
            calls = r"(?<![\w$])([\w$]+)\s*(?:\?\.\s*)?(?:<[^;\n]*?>\s*)?\("
            for call in re.finditer(calls, excerpt):
                offset = len(excerpt[:call.start()].encode())
                if call[1] == "import":
                    continue
                # An actual call may take a parenthesized display label as
                # data. The label alone still fails the executable byte mask.
                if any(start < offset < end for start, end in arguments):
                    continue
                if not call[1].isascii() and not excerpt[call.end():].lstrip().startswith(")"):
                    continue
                anchors.add(offset)
    hits = []
    for offset, line in enumerate(fragment.lines):
        index = fragment.start - 1 + offset
        if not 0 <= index < len(visible):
            continue
        for match in pattern.finditer(line):
            col = len(line[:match.start()].encode())
            if all(col + a < len(visible[index]) and visible[index][col + a] for a in anchors):
                hits.append((offset, match.start()) if with_columns else offset)
    return hits
