"""Resolve imports at the ZIP root and unambiguous Python source roots."""
import ast
import builtins
import sys
from importlib.machinery import FrozenImporter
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
    imports = list(_import_edges(db, project_id, source_file_id, tree, cache))
    db.add_all(imports)
    db.flush()
    return [edge.id for edge in imports]


def _builtin_module(module: str) -> bool:
    # Built-in modules take priority over files on the Python search path.
    # Explicit relative imports are handled with their package context.
    root = module.partition(".")[0]
    return root in sys.builtin_module_names or bool(root and FrozenImporter.find_spec(root) is not None)


def _import_edges(db: Session, project_id: int, source_file_id: int, tree: ast.Module, cache: dict):
    source = db.get(SourceFile, source_file_id)
    source_path = source.relative_path if source else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = None if _builtin_module(alias.name) else _resolve_file(
                    alias.name, db, project_id, cache, source_path,
                )
                yield Dependency(project_id=project_id, source_file_id=source_file_id,
                                 target_file_id=target, target_symbol_id=None,
                                 relation_type="imports", confidence=70 if target else 50,
                                 evidence=f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                target, symbol = _resolve_from_file(module, node.level, alias.name, source_path, db, project_id, cache)
                yield Dependency(project_id=project_id, source_file_id=source_file_id,
                                 target_file_id=target, target_symbol_id=symbol,
                                 relation_type="imports", confidence=70 if target else 50,
                                 evidence=f"from {'.' * node.level}{module} import {alias.name}")


def _module_index(db: Session, project_id: int, cache: dict,
                  module: str | PurePosixPath = "", source_path: str = "") -> dict[str, int]:
    if "__module_index__" not in cache:
        rows = db.query(SourceFile).filter_by(project_id=project_id, language="python").all()
        index, ambiguous = {}, set()
        for row in rows:
            path = row.relative_path.replace("\\", "/").strip("/")
            if path in index:
                ambiguous.add(path)
            index[path] = row.id
        cache["__module_index__"] = {path: value for path, value in index.items() if path not in ambiguous}
    if "__import_paths__" not in cache:
        paths = cache["__module_index__"]
        imports = cache["__import_paths__"] = _import_paths(paths)
        # 包入口识别自身时用逻辑导入名，解析相对转导出时保留完整物理路径。
        physical = cache["__source_paths__"] = {file_id: path for path, file_id in paths.items()}
        cache["__file_paths__"] = {file_id: path for path, file_id in imports.items()}
        local_roots = cache["__local_roots__"] = {}
        for alias, file_id in imports.items():
            if alias in paths:
                continue
            root = physical[file_id][:-len(alias)]
            package = alias.split("/", 1)[0].removesuffix(".py")
            # 标准 src 布局的唯一包可从项目根导入；其他短名只在同一源码根可见。
            if root == "src/" and "/" in alias and package not in sys.stdlib_module_names:
                continue
            local_roots[package] = root
    if isinstance(module, PurePosixPath):
        return cache["__module_index__"]
    root = cache["__local_roots__"].get(module.split(".", 1)[0])
    if root and not source_path.startswith(root):
        return cache["__module_index__"]
    return cache["__import_paths__"]


def _import_paths(paths: dict[str, int]) -> dict[str, int]:
    """保留原路径。只有顶层包在单一源码根下出现时，才补充其绝对导入路径。"""
    roots = set()
    for path in paths:
        parts = path.split("/")
        for i, part in enumerate(parts[:-1]):
            if part in {"src", "backend"}:
                root = "/".join(parts[:i + 1])
                if f"{root}/__init__.py" not in paths:
                    roots.add(root)
        if len(parts) >= 3 and parts[-1] == "__init__.py":
            parent = "/".join(parts[:-2])
            if f"{parent}/__init__.py" not in paths:
                roots.add(parent)

    if not roots:
        return paths
    # 同名包若在多个源码根出现，不按文件枚举顺序选择，也不合并不同包的内容。
    direct = {path.split("/", 1)[0].removesuffix(".py") for path in paths}
    packages = defaultdict(set)
    aliases = []
    for path, file_id in paths.items():
        parts = path.split("/")
        for i in range(1, len(parts)):
            root = "/".join(parts[:i])
            if root not in roots:
                continue
            package = parts[i].removesuffix(".py")
            if package not in direct:
                packages[package].add(root)
                aliases.append((package, "/".join(parts[i:]), file_id))
    return {**paths, **{key: value for package, key, value in aliases if len(packages[package]) == 1}}


def _module_stem(module: str | PurePosixPath) -> str:
    return module.as_posix() if isinstance(module, PurePosixPath) else module.replace(".", "/")


def _resolve_file(module_path: str | PurePosixPath, db: Session, project_id: int, cache: dict, source_path: str = "") -> int | None:
    if not module_path:
        return None
    index = _module_index(db, project_id, cache, module_path, source_path)
    stem = _module_stem(module_path)
    parts = stem.split("/")
    if any(f"{'/'.join(parts[:length])}.py" in index for length in range(1, len(parts))):
        return None
    matches = {index[path] for path in (f"{stem}.py", f"{stem}/__init__.py") if path in index}
    return next(iter(matches)) if len(matches) == 1 else None


def _file_paths(db: Session, project_id: int, cache: dict) -> dict[int, str]:
    if "__file_paths__" not in cache:
        _module_index(db, project_id, cache)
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


def _absolute_module(module: str, level: int, source_path: str) -> str | PurePosixPath | None:
    if not level:
        return module
    package = PurePosixPath(source_path.replace("\\", "/")).parts[:-1]
    if level > len(package):
        return None
    base = package[:len(package) - level + 1]
    # 相对导入的包前缀是物理目录，只有 import 语句中的点表示模块层级。
    return PurePosixPath(*base, *module.split("."))


def _from_location(container_name: str | PurePosixPath, imported_name: str, db: Session,
                   project_id: int, cache: dict, source_path: str) -> tuple[int | None, bool]:
    """返回成员所属文件，以及成员是否应在该文件的命名空间内查找。"""
    container = _resolve_file(container_name, db, project_id, cache, source_path)
    bindings = _bindings(db, project_id, cache)
    if container is not None:
        names, uncertain = bindings.get(container, ({}, False))
        if imported_name in names:
            return container, True
        if uncertain:
            return None, False
        if imported_name == "*":
            return container, True
    index = _module_index(db, project_id, cache, container_name, source_path)
    stem = _module_stem(container_name)
    # A normal .py module cannot own submodules. Namespace packages require
    # actual descendants and no competing normal module at the same name.
    package_confirmed = bool(stem and f"{stem}.py" not in index and any(path.startswith(stem + "/") for path in index))
    if package_confirmed and imported_name != "*":
        child = (container_name / imported_name if isinstance(container_name, PurePosixPath)
                 else f"{container_name}.{imported_name}")
        nested = _resolve_file(child, db, project_id, cache, source_path)
        if nested is not None:
            return nested, False
    return None, False


def _resolve_from_file(module: str, level: int, imported_name: str, source_path: str,
                       db: Session, project_id: int, cache: dict) -> tuple[int | None, int | None]:
    if not level and _builtin_module(module):
        return None, None
    container = _absolute_module(module, level, source_path)
    if container is None:
        return None, None
    file_id, exported = _from_location(container, imported_name, db, project_id, cache, source_path)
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
        if isinstance(node, ast.ClassDef):
            return None  # 已确认的类实例化不计为函数调用。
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
            source_path = self.cache["__source_paths__"][file_id]
            target = self._imported_target(member, attributes[1:], source_path, visited | {key})
            return (file_id, None) if target == (None, None) else target
        return file_id, None

    def _file(self, module: str | PurePosixPath, source_path: str) -> int | None:
        return _resolve_file(module, self.db, self.project_id, self.cache, source_path)

    def _project_module(self, module: str, source_path: str) -> bool:
        root = module.split(".", 1)[0]
        index = _module_index(self.db, self.project_id, self.cache, module, source_path)
        return f"{root}.py" in index or any(path.startswith(root + "/") for path in index)

    def _from_target(self, binding: Imported, attributes: tuple[str, ...], source_path: str, visited: frozenset):
        container = _absolute_module(binding.module, binding.level, source_path)
        if container is None:
            return None, None
        container_id = self._file(container, source_path)
        file_id, exported = _from_location(
            container, binding.member, self.db, self.project_id, self.cache, source_path)
        if file_id is not None:
            path = (binding.member, *attributes) if exported else attributes
            return self._module_target(file_id, path, visited)
        if binding.level or self._project_module(container, source_path):
            return file_id or container_id, None
        return None  # 显式导入的外部符号沿用既有行为。

    def _imported_target(self, binding: Imported, attributes: tuple[str, ...], source_path: str, visited: frozenset):
        if not binding.level and _builtin_module(binding.module):
            return None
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
        file_id = self._file(module, source_path)
        if file_id is not None:
            return self._module_target(file_id, attributes[consumed:], visited)
        if self._project_module(module, source_path):
            return self._file(binding.module, source_path), None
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
    calls = scoped_calls(tree, code, targets.paths.get(source.id, source.relative_path))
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


def refresh_dependencies(db: Session, project_id: int, cache: dict) -> None:
    """用当前解析规则校正旧导入、调用点，同时保留未改变的依赖和所有源码主键。"""
    def identity(edge):
        return (edge.source_file_id, edge.source_symbol_id, edge.relation_type,
                edge.target_file_id, edge.target_symbol_id, edge.evidence)

    sources = cache["__module_sources__"]
    existing = defaultdict(list)
    for edge in db.query(Dependency).filter(
        Dependency.project_id == project_id,
        Dependency.relation_type.in_(("imports", "calls", "unknown_call")),
    ):
        if edge.source_file_id in sources:
            existing[identity(edge)].append(edge)

    for file_id, code in sources.items():
        source = db.get(SourceFile, file_id)
        tree = ast.parse(code)
        imports = _import_edges(db, project_id, file_id, tree, cache)
        calls = _resolved_edges(db, project_id, source, code, tree, cache)
        for edge in (*imports, *calls.values()):
            matches = existing.get(identity(edge))
            if not matches:
                db.add(edge)
                continue
            saved = matches.pop()
            if saved.call_sites != edge.call_sites:
                saved.call_sites = edge.call_sites
            if saved.confidence != edge.confidence:
                saved.confidence = edge.confidence

    for matches in existing.values():
        for stale in matches:
            db.delete(stale)
    db.flush()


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
            # 模块代码块使用规范化换行。只接受能逐字节还原原文件哈希的候选，
            # 否则跨文件调用会在 Windows 源码快照里无故断开。
            endings = (getattr(source, "line_endings", None)
                       or (getattr(source, "control_flow", None) or {}).get("line_endings"))
            if endings:
                lines = chunk.content.split("\n")
                separators = {"L": "\n", "C": "\r\n", "R": "\r", "-": ""}
                if len(lines) == len(endings) and all(key in separators for key in endings):
                    code = "".join(line + separators[key] for line, key in zip(lines, endings))
                    if sha256(code.encode()).hexdigest() == source.file_hash:
                        contents[source.id] = code
                        continue
            for newline in ("\n", "\r\n", "\r"):
                body = chunk.content.replace("\n", newline)
                for code in (body, body + newline):
                    if sha256(code.encode()).hexdigest() == source.file_hash:
                        contents[source.id] = code
                        break
                if source.id in contents:
                    break
    cache = {"__module_index__": paths, "__call_symbols__": index, "__module_sources__": contents}
    try:
        for source in files:
            if source.id in contents:
                code = contents[source.id]
                yield from _resolved_edges(None, 0, source, code, ast.parse(code), cache).values()
    except (SyntaxError, RecursionError, ValueError):
        return
