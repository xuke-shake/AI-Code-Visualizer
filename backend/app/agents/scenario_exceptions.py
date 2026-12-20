"""Statically verify simple exception constructors in the indexed module and function."""
import ast
import symtable
import textwrap


# These exception types accept ordinary literal positional arguments. Special
# constructors (e.g. UnicodeDecodeError, ExceptionGroup) need separate checks.
SIMPLE_EXCEPTIONS = frozenset({
    "Exception", "ValueError", "TypeError", "RuntimeError", "KeyError", "IndexError",
    "LookupError", "AssertionError", "NotImplementedError", "ArithmeticError",
    "ZeroDivisionError", "AttributeError", "NameError", "OverflowError",
})


def exception_bindings(code, module):
    """True denotes an unshadowed builtin used in a raise expression."""
    function_code = textwrap.dedent(code)
    try:
        fn = ast.parse(function_code).body[0]
        names = {n.id for statement in ast.walk(fn) if isinstance(statement, ast.Raise)
                 for n in ast.walk(statement) if isinstance(n, ast.Name) and n.id in SIMPLE_EXCEPTIONS}
        if not names:
            return {}
        scope = symtable.symtable(function_code, "<function>", "exec").get_children()[0]
        if module is None:
            return {name: False for name in names}
        root = symtable.symtable(module, "<module>", "exec")
        # A wildcard import can bind any builtin name in the module.
        wildcard = any(isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names)
                       for node in ast.walk(ast.parse(module)))
        result = {}
        for name in names:
            local = scope.lookup(name) if name in scope.get_identifiers() else None
            global_symbol = root.lookup(name) if name in root.get_identifiers() else None
            rebound = global_symbol and (global_symbol.is_assigned() or global_symbol.is_imported()
                                         or global_symbol.is_namespace() or global_symbol.is_declared_global())
            result[name] = bool(local and local.is_global() and not wildcard and not rebound)
        return result
    except (SyntaxError, ValueError, IndexError, RecursionError):
        return {}


def known_exception(node, bindings):
    if isinstance(node, ast.Call):
        if node.keywords or not all(isinstance(argument, ast.Constant) for argument in node.args):
            return False
        node = node.func
    return isinstance(node, ast.Name) and node.id in SIMPLE_EXCEPTIONS and bindings.get(node.id) is True


def raise_warning(statement, bindings):
    if not known_exception(statement.exc, bindings):
        return "异常类型、名称绑定或构造参数无法静态验证"
    cause = statement.cause
    if cause is not None and not (isinstance(cause, ast.Constant) and cause.value is None):
        if not known_exception(cause, bindings):
            return "异常来源表达式无法静态验证"
    return ""
