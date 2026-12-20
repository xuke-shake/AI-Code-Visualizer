"""Static evidence for the object exposed by a decorated function definition."""
import ast
import hashlib
import symtable
import textwrap

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
CALL_UNKNOWN = "装饰后的实际调用结果待分析"


def binds(statements, name):
    # Query lexical bindings, including imports, destructuring and conditional writes.
    if not statements:
        return False
    module = ast.Module(body=statements, type_ignores=[])
    if any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
           for n in ast.walk(module)):
        return True
    scope = symtable.symtable(ast.unparse(module), "<decorator scope>", "exec")
    if name not in scope.get_identifiers():
        return False
    symbol = scope.lookup(name)
    return symbol.is_assigned() or symbol.is_imported() or symbol.is_declared_global()


def builtin_descriptor(fn, owner, before_class):
    prior = owner.body[:owner.body.index(fn)]
    # Follow same-name accessor updates back to the original built-in property.
    while len(fn.decorator_list) == 1:
        decorator = fn.decorator_list[0]
        if isinstance(decorator, ast.Name) and decorator.id in {"staticmethod", "classmethod", "property"}:
            return not binds(before_class, decorator.id) and not binds(prior, decorator.id)
        if not (isinstance(decorator, ast.Attribute) and decorator.attr in {"getter", "setter", "deleter"}
                and isinstance(decorator.value, ast.Name) and decorator.value.id == fn.name):
            break
        for index in reversed(range(len(prior))):
            previous = prior[index]
            if isinstance(previous, FUNCTIONS) and previous.name == fn.name:
                decorators = previous.decorator_list
                if len(decorators) != 1 or (isinstance(decorators[0], ast.Name) and decorators[0].id != "property"):
                    return False
                fn, prior = previous, prior[:index]
                break
            if binds([previous], fn.name):
                return False
        else:
            break
    return False


OWNER_UNKNOWN = "无法核实所属类的调用依据，请重新分析"
CLASS_WARNING = "类装饰器可能替换方法，无法静态确定实际调用结果"


def owner_identity(tree, owner, method):
    """Ignore positions, but retain expression order, arguments and decorator bindings."""
    prior = tree.body[:tree.body.index(owner)]
    chain = [*owner.decorator_list, *owner.keywords]
    names = {node.id for expr in chain for node in ast.walk(expr) if isinstance(node, ast.Name)}
    bindings = [node for node in prior if any(binds([node], name) for name in names)]
    descriptor = not method.decorator_list or builtin_descriptor(method, owner, prior)
    signature = (owner.name, [ast.dump(node) for node in chain], [ast.dump(node) for node in bindings], descriptor)
    return hashlib.sha256(repr(signature).encode()).hexdigest(), descriptor


def method_owners(tree, name):
    """The index exposes direct class members. Require an exact qualified owner."""
    for owner in tree.body:
        if isinstance(owner, ast.ClassDef):
            for method in owner.body:
                if isinstance(method, FUNCTIONS) and f"{owner.name}.{method.name}" == name:
                    yield owner, method


def decorator_review(code, start, is_method=False, module=None, name="", file=""):
    if not is_method and "@" not in code:
        return {}
    proof = {}
    try:
        fn = ast.parse(textwrap.dedent(code)).body[0]
        if not isinstance(fn, FUNCTIONS):
            raise ValueError("missing definition")
        if fn.decorator_list:
            count = fn.lineno - 1
            proof["decorators"] = {"start": start, "end": start + count - 1,
                                   "text": "\n".join(code.splitlines()[:count])}
            proof["decorator_proved"] = False
        if not is_method:
            return proof
        tree = ast.parse(module or "")
        pairs = [(owner, method) for owner, method in method_owners(tree, name)
                 if method.lineno == start + fn.lineno - 1 and ast.dump(method) == ast.dump(fn)]
        if len(pairs) != 1:
            raise ValueError("method location does not match module")
        owner, method = pairs[0]
        key, descriptor = owner_identity(tree, owner, method)
        proof.update(owner_key=key, descriptor_proved=descriptor,
                     decorator_proved=descriptor and not owner.decorator_list and not owner.keywords)
        if owner.decorator_list:
            first = owner.decorator_list[0].lineno
            lines = module.splitlines()
            # Parenthesized multiline decorators may begin above the first expression.
            while first > 1 and not lines[first - 1].lstrip().startswith("@"):
                first -= 1
            proof["owner_decorators"] = {
                "name": owner.name, "file": file, "start": first, "end": owner.lineno - 1,
                "text": "\n".join(lines[first-1:owner.lineno-1]),
            }
            proof["owner_warning"] = CLASS_WARNING
        elif owner.keywords:
            proof["owner_warning"] = OWNER_UNKNOWN
    except (SyntaxError, ValueError, RecursionError, IndexError):
        if is_method:
            proof.update(owner_warning=OWNER_UNKNOWN, decorator_proved=False, descriptor_proved=False)
        elif code.lstrip().startswith("@"):
            proof.update(decorator_proved=False, decorators={"start":start,"end":start,"text":code.splitlines()[0]})
    return proof


def invocation_path(source):
    # Editable evidence must stay inside the method. Class evidence has its own absolute range.
    evidence = source.get("decorators") or {"start": source["start"], "end": source["start"]}
    reason = source.get("owner_warning") or "装饰器可能替换调用对象，无法静态确定实际结果"
    return {"steps": [], "line": evidence["start"], "end_line": evidence["end"],
            "behavior": CALL_UNKNOWN, "call_behavior": CALL_UNKNOWN,
            "unknown": reason, "decorator_warning": reason, "implicit": False, "generator_kind": ""}
