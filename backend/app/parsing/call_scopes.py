"""读取调用点的词法绑定。分支汇合后仅保留各路径一致的目标。"""
from __future__ import annotations

import ast
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath
import symtable


Function = ast.FunctionDef | ast.AsyncFunctionDef
RECEIVER_DECORATORS = {"classmethod", "property"}


@dataclass(frozen=True)
class Definition:
    name: str
    node: Function | ast.ClassDef


@dataclass(frozen=True)
class Imported:
    module: str
    member: str | None = None
    level: int = 0
    loaded: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Receiver:
    owner: Definition
    on_class: bool


@dataclass(frozen=True)
class _ClassWrite:
    owner: Definition
    path: tuple[str, ...]


Binding = Definition | Imported | _Receiver | None
Bindings = dict[str | _ClassWrite, Binding]
Flow = dict[str | None, Bindings]  # None 表示语句列表可正常继续执行。


@dataclass(frozen=True)
class ScopedCall:
    caller: Definition
    node: ast.Call
    root: str
    attributes: tuple[str, ...]
    binding: Binding
    shadowed: bool


@dataclass(frozen=True)
class _FunctionScope:
    definition: Definition
    table: symtable.SymbolTable
    receiver: _Receiver | None


def _initializer_package(path: str) -> str:
    source = PurePosixPath(path)
    return ".".join(source.parts[:-1]) if source.name == "__init__.py" else ""


def scoped_calls(tree: ast.Module, code: str, path: str) -> list[ScopedCall]:
    calls: list[ScopedCall] = []
    module = _Scope(symtable.symtable(code, path, "exec"), {}, calls, package=_initializer_package(path))
    module.visit(tree)
    module.scan_functions(_merge(module.bindings, *module.exits.values()) or {})
    return calls


def namespace_bindings(body: list[ast.stmt], path: str = "") -> tuple[dict[str, Binding], bool]:
    """计算模块或类的定义、导入和遮蔽。"""
    scope = _Scope(None, {}, [], package=_initializer_package(path))
    scope._visit_all(body)
    bindings = scope.bindings or {}
    names = {name: binding for name, binding in bindings.items() if isinstance(name, str)}
    classes: dict[Definition, list[str]] = {}
    for name, binding in names.items():
        if isinstance(binding, Definition) and isinstance(binding.node, ast.ClassDef):
            classes.setdefault(binding, []).append(name)
    for key in bindings:
        if isinstance(key, _ClassWrite):
            for name in classes.get(key.owner, ()):
                names[".".join((name, *key.path))] = None
    return names, scope.wildcard_import or "__getattr__" in names


def _class_writes(owner: Definition, path: tuple[str, ...]):
    yield _ClassWrite(owner, path)
    if len(path) > 1:
        names, _ = namespace_bindings(owner.node.body)
        member = names.get(path[0])
        if isinstance(member, Definition) and isinstance(member.node, ast.ClassDef):
            nested = Definition(f"{owner.name}.{member.name}", member.node)
            yield from _class_writes(nested, path[1:])


def _merge(*states: Bindings | None) -> Bindings | None:
    present = [state for state in states if state is not None]
    if not present:
        return None
    if len(present) == 1:
        return present[0]
    result: Bindings = {}
    missing = object()
    for name in set().union(*present):
        bound = present[0].get(name, missing)
        result[name] = bound if bound is not missing and all(
            state.get(name, missing) == bound for state in present[1:]
        ) else None
    return result


def _merge_path(flow: Flow, kind: str | None, bindings: Bindings) -> None:
    flow[kind] = _merge(flow.get(kind), bindings)


def _access_path(node: ast.AST) -> tuple[str, ...]:
    attributes = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    return (node.id, *reversed(attributes)) if isinstance(node, ast.Name) else ()


class _Scope(ast.NodeVisitor):
    def __init__(self, table, bindings, calls, *, caller=None, owner=None, class_scope=None, pending=None, package=""):
        children = table.get_children() if table is not None else ()
        self.children = {(child.get_name(), child.get_lineno()): child for child in children}
        self.bindings: Bindings | None = bindings
        self.exits: Flow = {}
        self.record = True
        self.calls: list[ScopedCall] = calls
        self.caller: Definition | None = caller
        self.owner: Definition | None = owner
        self.class_scope: dict[str, Binding] | None = class_scope
        self.pending: list[_FunctionScope] = [] if pending is None else pending
        self.wildcard_import = False
        self.package = package
        self.comprehension_names: set[str] | None = None

    def scan_functions(self, globals_: Bindings) -> None:
        for item in self.pending:
            function = item.definition.node
            args = [*function.args.posonlyargs, *function.args.args]
            bindings = globals_.copy()
            for symbol in item.table.get_symbols():
                name = symbol.get_name()
                if symbol.is_local():
                    bindings[name] = None
                elif symbol.is_free():
                    bindings[name] = (self.bindings or {}).get(name)
            if item.receiver and args:
                bindings[args[0].arg] = item.receiver
            scope = _Scope(item.table, bindings, self.calls, caller=item.definition)
            scope._visit_all(function.body)
            scope.bindings = _merge(scope.bindings, *scope.exits.values())
            scope.scan_functions(globals_)

    def _visit_all(self, nodes) -> None:
        for node in nodes:
            if self.bindings is None:
                break
            self.visit(node)

    def _block(self, nodes, incoming: Bindings | None) -> Flow:
        if incoming is None:
            return {}
        before, exits = self.bindings, self.exits
        self.bindings, self.exits = incoming.copy(), {}
        self._visit_all(nodes)
        paths = self.exits
        if self.bindings is not None:
            paths[None] = self.bindings
        self.bindings, self.exits = before, exits
        return paths

    def _follow(self, paths: Flow) -> None:
        self.bindings = paths.get(None)
        for kind, state in paths.items():
            if kind is not None:
                _merge_path(self.exits, kind, state)

    @contextmanager
    def _without_evidence(self):
        record = self.record
        self.record = False
        try:
            yield
        finally:
            self.record = record

    def _branches(self, *branches) -> None:
        before = self.bindings
        states = []
        for branch in branches:
            self.bindings = before.copy()
            self._visit_all(branch)
            states.append(self.bindings)
        self.bindings = _merge(*states)

    def _exit(self, kind: str) -> None:
        _merge_path(self.exits, kind, self.bindings)
        self.bindings = None

    def visit_Break(self, node):
        self._exit("break")

    def visit_Continue(self, node):
        self._exit("continue")

    def visit_Return(self, node):
        self.generic_visit(node)
        self._exit("return")

    def visit_Raise(self, node):
        self.generic_visit(node)
        self._exit("raise")

    def _definition(self, node) -> Definition:
        parent = self.owner or self.caller
        return Definition(f"{parent.name}.{node.name}" if parent else node.name, node)

    def _receiver_decorator(self, decorator: ast.AST) -> str | None:
        path = _access_path(decorator)
        if not path:
            return None
        root, *attributes = path
        if not attributes and root in RECEIVER_DECORATORS and root not in self.bindings:
            return root
        binding = self.bindings.get(root)
        if not isinstance(binding, Imported) or binding.module != "builtins" or binding.level:
            return None
        if not attributes and binding.member in RECEIVER_DECORATORS:
            return binding.member
        if len(attributes) == 1 and attributes[0] in RECEIVER_DECORATORS and binding.member is None:
            return attributes[0]
        return None

    def visit_FunctionDef(self, node):
        self._visit_all(node.decorator_list)
        self.visit(node.args)
        if node.returns:
            self.visit(node.returns)
        definition = self._definition(node)
        table = self.children.get((node.name, node.lineno))
        if table is not None and self.record:
            decorators = node.decorator_list
            receiver = None
            if self.owner:
                if not decorators:
                    # 这三个特殊方法即使没有 @classmethod，首参也接收类。
                    on_class = node.name in {"__new__", "__init_subclass__", "__class_getitem__"}
                    receiver = _Receiver(self.owner, on_class=on_class)
                elif len(decorators) == 1 and (kind := self._receiver_decorator(decorators[0])):
                    receiver = _Receiver(self.owner, on_class=kind == "classmethod")
            self.pending.append(_FunctionScope(definition, table, receiver))
        self.bindings[node.name] = definition

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self._visit_all([*node.decorator_list, *node.bases, *node.keywords])
        definition = self._definition(node)
        table = self.children.get((node.name, node.lineno))
        if table is not None:
            # 类体独立执行，方法和内层类不会把外层类命名空间当作闭包。
            enclosing = self.class_scope if self.class_scope is not None else self.bindings
            scope = _Scope(table, enclosing.copy(), self.calls, owner=definition,
                           class_scope=enclosing, pending=self.pending)
            scope.record = self.record
            scope._visit_all(node.body)
            self.bindings.update({key: None for key in scope.bindings or {} if isinstance(key, _ClassWrite)})
        self.bindings[node.name] = definition

    def visit_Import(self, node):
        for alias in node.names:
            name = alias.asname or alias.name.split(".", 1)[0]
            module = alias.name if alias.asname else name
            previous = self.bindings.get(name)
            loaded = frozenset({alias.name})
            if isinstance(previous, Imported) and previous.module == module and previous.member is None:
                loaded |= previous.loaded
            self.bindings[name] = Imported(module, loaded=loaded)

    def visit_ImportFrom(self, node):
        for alias in node.names:
            if alias.name == "*":
                self.bindings = dict.fromkeys(self.bindings)
                self.wildcard_import = True
                continue
            if self.package and ((node.level == 1 and not node.module)
                                 or (node.level == 0 and node.module == self.package)):
                # 在自己的包入口中先使用已绑定的同名属性，否则交由子模块查找。
                module = f"{self.package}.{alias.name}"
                binding = self.bindings.get(alias.name, Imported(module, loaded=frozenset({module})))
            else:
                binding = Imported(node.module or "", alias.name, node.level)
            self.bindings[alias.asname or alias.name] = binding

    def visit_Name(self, node):
        if isinstance(node.ctx, ast.Store):
            self.bindings[node.id] = None
        elif isinstance(node.ctx, ast.Del):
            if self.caller or self.owner:
                self.bindings[node.id] = None
            else:
                self.bindings.pop(node.id, None)

    def visit_Attribute(self, node):
        self.visit(node.value)
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            path = _access_path(node)
            if path:
                binding = self.bindings.get(path[0])
                if isinstance(binding, _Receiver) and binding.on_class:
                    binding = binding.owner
                if isinstance(binding, Definition) and isinstance(binding.node, ast.ClassDef):
                    for key in _class_writes(binding, path[1:]):
                        self.bindings[key] = None
                else:
                    self.bindings[".".join(path)] = None

    def _assign(self, value, targets) -> None:
        self.visit(value)
        binding = self.bindings.get(value.id) if isinstance(value, ast.Name) else None
        for target in targets:
            self.visit(target)
            if isinstance(target, ast.Name):
                self.bindings[target.id] = binding

    def visit_Assign(self, node):
        self._assign(node.value, node.targets)

    def visit_AnnAssign(self, node):
        if node.value is not None:
            self._assign(node.value, [node.target])

    def visit_NamedExpr(self, node):
        self.visit(node.value)
        self.visit(node.target)
        if self.comprehension_names is not None:
            self.comprehension_names.add(node.target.id)

    def visit_AugAssign(self, node):
        self.visit(node.value)
        self.visit(node.target)

    def visit_If(self, node):
        self.visit(node.test)
        if isinstance(node.test, ast.Constant):
            self._visit_all(node.body if node.test.value else node.orelse)
        else:
            self._branches(node.body, node.orelse)

    def visit_IfExp(self, node):
        self.visit(node.test)
        self._branches([node.body], [node.orelse])

    def visit_For(self, node):
        self.visit(node.iter)
        self._loop(node.body, node.orelse, target=node.target)

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self._loop(node.body, node.orelse, condition=node.test)

    def _iteration(self, head, body, condition, target):
        self.bindings = head.copy()
        if condition is not None:
            self.visit(condition)
            if isinstance(condition, ast.Constant):
                if not condition.value:
                    return self.bindings, {}
                return None, self._block(body, self.bindings)
        exhausted = self.bindings.copy()
        if target is not None:
            self.visit(target)
        return exhausted, self._block(body, self.bindings)

    def _loop(self, body, orelse, *, condition=None, target=None):
        # 循环头同时接收初次进入、循环体自然结束和 continue 三条路径。
        head = self.bindings
        with self._without_evidence():
            while True:
                _, paths = self._iteration(head, body, condition, target)
                joined = _merge(head, paths.get(None), paths.get("continue"))
                if joined == head:
                    break
                head = joined
        exhausted, paths = self._iteration(head, body, condition, target)
        result = self._block(orelse, exhausted)
        for kind in ("return", "raise", "break"):
            if kind in paths:
                _merge_path(result, None if kind == "break" else kind, paths[kind])
        self._follow(result)

    def visit_With(self, node):
        self._visit_all(node.items)
        self._visit_all(node.body)

    visit_AsyncWith = visit_With

    def visit_Try(self, node):
        body = self._block(node.body, self.bindings)
        exceptional = _merge(self.bindings, *body.values())
        normal = body.pop(None, None)
        paths = self._block(node.orelse, normal)
        for kind, state in body.items():
            _merge_path(paths, kind, state)
        for handler in node.handlers:
            for kind, state in self._block([handler], exceptional).items():
                _merge_path(paths, kind, state)
        if node.finalbody and paths:
            paths = self._finally(node.finalbody, paths)
        self._follow(paths)

    def _finally(self, body, paths: Flow) -> Flow:
        # 证据记录一次。各入口的退出方式分别传递，避免 return 状态污染正常路径。
        observed = self._block(body, _merge(*paths.values()))
        result: Flow = {}
        for entry, incoming in paths.items():
            if len(paths) == 1:
                outgoing = observed
            else:
                with self._without_evidence():
                    outgoing = self._block(body, incoming)
            for kind, state in outgoing.items():
                _merge_path(result, entry if kind is None else kind, state)
        return result

    visit_TryStar = visit_Try

    def visit_ExceptHandler(self, node):
        if node.type:
            self.visit(node.type)
        if node.name:
            self.bindings[node.name] = None
        self._visit_all(node.body)

    def visit_Match(self, node):
        self.visit(node.subject)
        self._branches(*([case] for case in node.cases), [])

    def visit_MatchAs(self, node):
        self.generic_visit(node)
        if node.name:
            self.bindings[node.name] = None

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node):
        self.generic_visit(node)
        if node.rest:
            self.bindings[node.rest] = None

    def visit_Lambda(self, node):
        self.visit(node.args)
        outer = self.bindings
        enclosing_comprehension = self.comprehension_names
        self.comprehension_names = None
        self.bindings = outer.copy()
        for arg in ast.iter_child_nodes(node.args):
            if isinstance(arg, ast.arg):
                self.bindings[arg.arg] = None
        self.visit(node.body)
        self.bindings = outer
        self.comprehension_names = enclosing_comprehension

    def _comprehension(self, node, values):
        first, *other = node.generators
        self.visit(first.iter)
        outer = self.bindings
        enclosing_comprehension = self.comprehension_names
        names: set[str] = set()
        self.comprehension_names = names
        self.bindings = outer.copy()
        self._visit_all([first.target, *first.ifs])
        for generator in other:
            self._visit_all([generator.iter, generator.target, *generator.ifs])
        self._visit_all(values)
        # 赋值表达式绑定到推导式外层。推导式可能一次也不执行，因此只消除确定性。
        outer.update(dict.fromkeys(names))
        if enclosing_comprehension is not None:
            enclosing_comprehension.update(names)
        self.bindings = outer
        self.comprehension_names = enclosing_comprehension

    def visit_ListComp(self, node):
        self._comprehension(node, [node.elt])

    visit_SetComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_DictComp(self, node):
        self._comprehension(node, [node.key, node.value])

    def visit_Call(self, node):
        if self.caller is not None and self.record:
            path = _access_path(node.func)
            root = path[0] if path else ""
            overwritten = any(".".join(path[:end]) in self.bindings for end in range(2, len(path) + 1))
            binding = self.bindings.get(root)
            if isinstance(binding, _Receiver):
                # 实例自身作为可调用对象时查找 __call__，类接收者 cls() 仍是构造。
                if len(path) == 1 and not binding.on_class:
                    path = (root, "__call__")
                binding = binding.owner
            if isinstance(binding, Definition):
                overwritten |= any(_ClassWrite(binding, path[1:end]) in self.bindings for end in range(2, len(path) + 1))
            self.calls.append(ScopedCall(
                self.caller, node, root, path[1:],
                None if overwritten else binding, root in self.bindings,
            ))
        self.generic_visit(node)
