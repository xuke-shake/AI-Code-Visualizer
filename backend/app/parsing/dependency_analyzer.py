"""Static imports at the ZIP logical root; uncertain runtime bindings stay unresolved."""
import ast
import builtins
from collections import defaultdict
from pathlib import PurePosixPath

from sqlalchemy.orm import Session

from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing.call_scopes import Definition, Imported, ScopedCall, namespace_bindings, scoped_calls
from app.parsing.source_location import SourceText


def extract_imports(db: Session, project_id: int, source_file_id: int, code: str,
                    known_files: dict[str, int] | None = None) -> list[int]:
    tree = ast.parse(code)
    cache = known_files if known_files is not None else {}
    source = db.get(SourceFile, source_file_id)
    source_path = source.relative_path if source else ""
    ids = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _resolve_file(alias.name, db, project_id, cache)
                dep = Dependency(project_id=project_id, source_file_id=source_file_id,
                                 target_file_id=target, target_symbol_id=None,
                                 relation_type="imports", confidence=70 if target else 50,
                                 evidence=f"import {alias.name}")
                db.add(dep)
                db.flush()
                ids.append(dep.id)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                target, symbol = _resolve_from_file(module, node.level, alias.name, source_path, db, project_id, cache)
                dep = Dependency(project_id=project_id, source_file_id=source_file_id,
                                 target_file_id=target, target_symbol_id=symbol,
                                 relation_type="imports", confidence=70 if target else 50,
                                 evidence=f"from {'.' * node.level}{module} import {alias.name}")
                db.add(dep)
                db.flush()
                ids.append(dep.id)
    return ids


def _module_index(db: Session, project_id: int, cache: dict) -> dict[str, int]:
    if "__module_index__" not in cache:
        rows = db.query(SourceFile).filter_by(project_id=project_id, language="python").all()
        index, ambiguous = {}, set()
        for row in rows:
            path = row.relative_path.replace("\\", "/").strip("/")
            if path in index:
                ambiguous.add(path)
            index[path] = row.id
        cache["__module_index__"] = {path: value for path, value in index.items() if path not in ambiguous}
    return cache["__module_index__"]


def _resolve_file(module_path: str, db: Session, project_id: int, cache: dict, source_path: str = "") -> int | None:
    if not module_path:
        return None
    index = _module_index(db, project_id, cache)
    stem = module_path.replace(".", "/")
    parts = stem.split("/")
    if any(f"{'/'.join(parts[:length])}.py" in index for length in range(1, len(parts))):
        return None
    matches = {index[path] for path in (f"{stem}.py", f"{stem}/__init__.py") if path in index}
    return next(iter(matches)) if len(matches) == 1 else None


def _file_paths(db: Session, project_id: int, cache: dict) -> dict[int, str]:
    if "__file_paths__" not in cache:
        cache["__file_paths__"] = {file_id: path for path, file_id in _module_index(db, project_id, cache).items()}
    return cache["__file_paths__"]


def _bindings(db: Session, project_id: int, cache: dict) -> dict:
    if "__bindings__" in cache:
        return cache["__bindings__"]
    contents = cache.get("__module_sources__")
    if contents is None:
        modules = db.query(CodeChunk).filter_by(project_id=project_id, chunk_type="module")
        contents = {chunk.file_id: chunk.content + "\n" for chunk in modules}
    paths = _file_paths(db, project_id, cache)
    result = {}
    for file_id, content in contents.items():
        try:
            body = ast.parse(content).body
        except SyntaxError:
            # 历史代码块的换行可能已被规范化。无法确认其中的模块导出。
            if "__module_sources__" in cache:
                raise
            result[file_id] = ({}, True)
        else:
            result[file_id] = namespace_bindings(body, paths.get(file_id, ""))
    cache["__bindings__"] = result
    return result


def _symbol_index(db: Session, project_id: int, cache: dict) -> dict:
    if "__call_symbols__" not in cache:
        symbols = defaultdict(list)
        for symbol in db.query(Symbol).filter_by(project_id=project_id):
            symbols[symbol.file_id, symbol.qualified_name].append(symbol)
        cache["__call_symbols__"] = symbols
    return cache["__call_symbols__"]


def _symbol_id(symbols: dict, file_id: int, definition: Definition) -> int | None:
    # Tree-sitter 从第一个 @ 开始，也可能把尾随注释计入范围。
    # AST 的 def/class 正文范围应完整落在同文件同名符号内。
    node = definition.node
    matches = [
        symbol.id for symbol in symbols.get((file_id, definition.name), ())
        if symbol.start_line is not None and symbol.end_line is not None
        and symbol.start_line <= node.lineno <= node.end_lineno <= symbol.end_line
    ]
    return matches[0] if len(matches) == 1 else None


def _absolute_module(module: str, level: int, source_path: str) -> str | None:
    if not level:
        return module
    package = PurePosixPath(source_path.replace("\\", "/")).parts[:-1]
    if level > len(package):
        return None
    base = package[:len(package) - level + 1]
    return ".".join((*base, module)) if module else ".".join(base)


def _from_location(container_name: str, imported_name: str, db: Session,
                   project_id: int, cache: dict) -> tuple[int | None, bool]:
    """返回成员所属文件，以及成员是否应在该文件的命名空间内查找。"""
    container = _resolve_file(container_name, db, project_id, cache)
    bindings = _bindings(db, project_id, cache)
    if container is not None:
        names, uncertain = bindings.get(container, ({}, False))
        if imported_name in names:
            return container, True
        if uncertain:
            return None, False
        if imported_name == "*":
            return container, True
    index = _module_index(db, project_id, cache)
    stem = container_name.replace(".", "/")
    # A normal .py module cannot own submodules. Namespace packages require
    # actual descendants and no competing normal module at the same name.
    package_confirmed = bool(stem and f"{stem}.py" not in index and any(path.startswith(stem + "/") for path in index))
    if package_confirmed and imported_name != "*":
        nested = _resolve_file(f"{container_name}.{imported_name}", db, project_id, cache)
        if nested is not None:
            return nested, False
    return None, False


def _resolve_from_file(module: str, level: int, imported_name: str, source_path: str,
                       db: Session, project_id: int, cache: dict) -> tuple[int | None, int | None]:
    container = _absolute_module(module, level, source_path)
    if container is None:
        return None, None
    file_id, exported = _from_location(container, imported_name, db, project_id, cache)
    if exported:
        names, _ = _bindings(db, project_id, cache).get(file_id, ({}, False))
        binding = names.get(imported_name)
        if isinstance(binding, Definition):
            return file_id, _symbol_id(_symbol_index(db, project_id, cache), file_id, binding)
    return file_id, None


# ---- 函数级调用关系 ----

def _namespace_member(names: dict, path: tuple[str, ...]):
    if any(".".join(path[:length]) in names for length in range(2, len(path) + 1)):
        return None
    return names.get(path[0])


class _CallTargets:
    def __init__(self, db: Session, project_id: int, source: SourceFile, cache: dict):
        self.db = db
        self.project_id = project_id
        self.source = source
        self.cache = cache
        self.symbols = _symbol_index(db, project_id, cache)
        self.paths = _file_paths(db, project_id, cache)

    def symbol_id(self, file_id: int, binding: Definition) -> int | None:
        return _symbol_id(self.symbols, file_id, binding)

    def _definition_target(self, file_id: int, binding: Definition, attributes: tuple[str, ...]):
        name, node = binding.name, binding.node
        for index in range(len(attributes)):
            if not isinstance(node, ast.ClassDef):
                return file_id, None
            names, _ = namespace_bindings(node.body)
            member = _namespace_member(names, attributes[index:])
            if not isinstance(member, Definition):
                return file_id, None
            node = member.node
            name = f"{name}.{member.name}"
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return file_id, None
        return file_id, self.symbol_id(file_id, Definition(name, node))

    def _module_target(self, file_id: int, attributes: tuple[str, ...], visited: frozenset):
        if not attributes:
            return file_id, None
        key = file_id, attributes[0]
        if key in visited:
            return file_id, None
        names, _ = _bindings(self.db, self.project_id, self.cache).get(file_id, ({}, False))
        member = _namespace_member(names, attributes)
        if isinstance(member, Definition):
            return self._definition_target(file_id, member, attributes[1:])
        if isinstance(member, Imported):
            target = self._imported_target(member, attributes[1:], self.paths[file_id], visited | {key})
            return (file_id, None) if target == (None, None) else target
        return file_id, None

    def _file(self, module: str) -> int | None:
        return _resolve_file(module, self.db, self.project_id, self.cache)

    def _project_module(self, module: str) -> bool:
        root = module.split(".", 1)[0]
        index = _module_index(self.db, self.project_id, self.cache)
        return f"{root}.py" in index or any(path.startswith(root + "/") for path in index)

    def _from_target(self, binding: Imported, attributes: tuple[str, ...], source_path: str, visited: frozenset):
        container = _absolute_module(binding.module, binding.level, source_path)
        if container is None:
            return None, None
        container_id = self._file(container)
        file_id, exported = _from_location(container, binding.member, self.db, self.project_id, self.cache)
        if file_id is not None:
            path = (binding.member, *attributes) if exported else attributes
            return self._module_target(file_id, path, visited)
        if binding.level or self._project_module(container):
            return file_id or container_id, None
        return None  # 显式导入的外部符号沿用既有行为。

    def _imported_target(self, binding: Imported, attributes: tuple[str, ...], source_path: str, visited: frozenset):
        if binding.member is not None:
            return self._from_target(binding, attributes, source_path, visited)
        module = binding.module
        consumed = 0
        for attribute in attributes:
            next_module = f"{module}.{attribute}"
            if not any(path == next_module or path.startswith(next_module + ".") for path in binding.loaded):
                break
            consumed += 1
            module = next_module
        file_id = self._file(module)
        if file_id is not None:
            return self._module_target(file_id, attributes[consumed:], visited)
        if self._project_module(module):
            return self._file(binding.module), None
        return None  # 显式导入的外部模块沿用既有行为。

    def resolve(self, call: ScopedCall) -> tuple[int | None, int | None] | None:
        """None 表示不入业务调用索引，空目标对表示保留未知调用点。"""
        binding = call.binding
        if isinstance(binding, Definition):
            return self._definition_target(self.source.id, binding, call.attributes)
        if isinstance(binding, Imported):
            return self._imported_target(binding, call.attributes, self.source.relative_path, frozenset())
        if not call.shadowed and not call.attributes and call.root in vars(builtins):
            return None
        return None, None


def extract_calls(db: Session, project_id: int, source_file_id: int, code: str,
                  known_files: dict | None = None) -> list[int]:
    """每个聚合依赖保存所有原文调用点，未知调用保留位置和可用文件线索。"""
    tree = ast.parse(code)
    source = db.get(SourceFile, source_file_id)
    if source is None:
        raise LookupError("提取调用时找不到源码文件")
    cache = known_files if known_files is not None else {}
    edges = _resolved_edges(db, project_id, source, code, tree, cache)
    db.add_all(edges.values())
    db.flush()
    return [edge.id for edge in edges.values()]


def _resolved_edges(db, project_id, source, code, tree, cache):
    source_file_id = source.id
    targets = _CallTargets(db, project_id, source, cache)
    text = SourceText(code)
    edges = {}
    calls = scoped_calls(tree, code, source.relative_path)
    calls.sort(key=lambda call: (call.node.lineno, call.node.col_offset, call.node.end_col_offset))
    for call in calls:
        target = targets.resolve(call)
        if target is None:
            continue
        target_file, target_symbol = target
        resolved = target_symbol is not None
        source_symbol = targets.symbol_id(source_file_id, call.caller)
        callee = text.segment(call.node.func)
        key = (call.caller, target_file, target_symbol, None if resolved else callee)
        if key not in edges:
            edges[key] = Dependency(
                project_id=project_id, source_file_id=source_file_id, source_symbol_id=source_symbol,
                target_file_id=target_file, target_symbol_id=target_symbol,
                relation_type="calls" if resolved else "unknown_call",
                confidence=90 if resolved else None,
                evidence=f"{callee}()", call_sites=[],
            )
        edges[key].call_sites.append({
            "evidence": f"{callee}()" if callee else text.segment(call.node),
            **text.span(call.node), "caller": call.caller.name, "version": source.file_hash,
            "status": "resolved" if resolved else "unknown",
        })
    return edges


def frozen_calls(files, symbols, chunks):
    """Use the index resolver on hash-bound frozen files without opening a session."""
    from hashlib import sha256

    paths = {f.relative_path: f.id for f in files if f.language == "python"}
    if len(paths) != sum(f.language == "python" for f in files):
        return
    index = defaultdict(list)
    for symbol in symbols:
        index[symbol.file_id, symbol.qualified_name].append(symbol)
    contents = {}
    for source in files:
        if source.id not in paths.values():
            continue
        for chunk in chunks:
            if chunk.file_id != source.id or chunk.chunk_type not in ("file", "module"):
                continue
            for code in (chunk.content, chunk.content + "\n"):
                if sha256(code.encode()).hexdigest() == source.file_hash:
                    contents[source.id] = code
    cache = {"__module_index__": paths, "__call_symbols__": index, "__module_sources__": contents}
    try:
        for source in files:
            if source.id in contents:
                code = contents[source.id]
                yield from _resolved_edges(None, 0, source, code, ast.parse(code), cache).values()
    except (SyntaxError, RecursionError, ValueError):
        return
