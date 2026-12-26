import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.source_file import SourceFile
from app.parsing.chunker import chunk_and_save
from app.parsing import control_flow_analyzer
from app.parsing.dependency_analyzer import extract_calls, extract_imports
from app.parsing import file_scanner
from app.parsing.file_scanner import SourceInventory
from app.parsing.symbol_extractor import extract_and_save
from app.parsing.tree_parser import SymbolInfo, parse_source
from app.parsing.vue_parser import parse_vue

INDEXED_LANGUAGES = {"python", "vue", "typescript"}

logger = logging.getLogger(__name__)


class ParseStats(dict):
    """解析统计、文件清单和逐文件诊断。"""

    def __init__(self) -> None:
        super().__init__(source_files=0, python_files=0, symbols=0, chunks=0, dependencies=0)
        self.diagnostics: list[dict] = []
        self.inventory: dict = {}


class FileAnalysisError(Exception):
    """传给索引任务的尝试版本及失败位置。"""

    def __init__(self, location: dict, stage: str, reason: Exception | str):
        message = reason.msg if isinstance(reason, SyntaxError) else str(reason)
        super().__init__(message)
        self.diagnostic = {
            **location, "status": "failed", "stage": stage, "message": message,
        }
        if isinstance(reason, SyntaxError):
            for key, attribute in (
                ("line", "lineno"), ("column", "offset"),
                ("end_line", "end_lineno"), ("end_column", "end_offset"),
            ):
                value = getattr(reason, attribute, None)
                if value is not None and value > 0:
                    self.diagnostic[key] = value


def _file_location(file: SourceFile) -> dict:
    return {"relative_path": file.relative_path, "language": file.language, "file_hash": file.file_hash}


@dataclass(frozen=True)
class PreparedModule:
    symbols: list[SymbolInfo]
    control_flow: dict | None


@dataclass(frozen=True)
class PreparedParse:
    inventory: SourceInventory
    modules: dict[str, PreparedModule | FileAnalysisError]
    checkpoint: Callable[[], None] | None


def _prepare_python(location: dict, code: str) -> PreparedModule:
    try:
        # 编译检查语法与作用域，不执行上传代码。
        compile(code, location["relative_path"], "exec", dont_inherit=True)
        symbols = parse_source(code)
    except SyntaxError as exc:
        raise FileAnalysisError(location, "syntax", exc) from exc
    except Exception as exc:
        raise FileAnalysisError(location, "symbols", exc) from exc
    if not code.strip():
        return PreparedModule([], None)
    try:
        cfg = control_flow_analyzer.build_cfg(code)
    except Exception as exc:
        raise FileAnalysisError(location, "control_flow", exc) from exc
    metadata = {"version": location["file_hash"], **cfg.to_dict()}
    # Normalized chunks cannot recover the original hash for mixed line endings.
    if "\r" in code:
        import re
        endings = {"\n": "L", "\r\n": "C", "\r": "R"}
        sequence = "".join(endings[e] for e in re.findall(r"\r\n?|\n", code))
        if len(set(sequence)) > 1:
            metadata["line_endings"] = sequence + ("" if code.endswith(("\n", "\r")) else "-")
    return PreparedModule(symbols, metadata)


def script_symbols(language: str, path: str, code: str):
    if language == "vue":
        return parse_vue(code)
    from app.parsing.vue_parser import parse_typescript
    return parse_typescript(code, path)


def _prepare_module(location: dict, code: str) -> PreparedModule:
    if location["language"] in {"vue", "typescript"}:
        try:
            return PreparedModule(script_symbols(location["language"], location["relative_path"], code), None)
        except SyntaxError as exc:
            raise FileAnalysisError(location, "syntax", exc) from exc
        except Exception as exc:
            raise FileAnalysisError(location, "symbols", exc) from exc
    return _prepare_python(location, code)


def prepare_parse(zip_path: Path, *, checkpoint: Callable[[], None] | None = None) -> PreparedParse:
    inventory = file_scanner.scan_zip_inventory(zip_path, checkpoint=checkpoint)
    modules = {}
    for path, info in inventory.items():
        if checkpoint is not None:
            checkpoint()
        if info["language"] not in INDEXED_LANGUAGES:
            continue
        location = {"relative_path": path, "language": info["language"], "file_hash": info["hash"]}
        try:
            modules[path] = _prepare_module(location, info["content"])
        except FileAnalysisError as exc:
            modules[path] = exc
    return PreparedParse(inventory, modules, checkpoint)


def index_source_file(
    db: Session, file: SourceFile, code: str, prepared: PreparedModule | None = None,
) -> tuple[int, int]:
    module = prepared if prepared is not None else _prepare_module(_file_location(file), code)
    file.control_flow = module.control_flow
    file.control_flow_error = None
    if not code.strip():
        file.parse_status = "empty"
        return 0, 0
    try:
        extract_and_save(db, file.project_id, file.id, module.symbols)
        chunks = chunk_and_save(db, file.project_id, file.id, code, module.symbols)
    except Exception as exc:
        raise FileAnalysisError(_file_location(file), "symbols", exc) from exc
    file.parse_status = "parsed"
    return len(module.symbols), len(chunks)


def extract_file_dependencies(db: Session, file: SourceFile, code: str, known_files: dict) -> int:
    location = _file_location(file)
    try:
        imports = extract_imports(db, file.project_id, file.id, code, known_files=known_files)
    except Exception as exc:
        raise FileAnalysisError(location, "imports", exc) from exc
    try:
        calls = extract_calls(db, file.project_id, file.id, code, known_files=known_files)
    except Exception as exc:
        raise FileAnalysisError(location, "calls", exc) from exc
    return len(imports) + len(calls)


def dependency_cache(files: Iterable[SourceFile], inventory: dict) -> dict:
    return {"__module_sources__": {
        file.id: inventory[file.relative_path]["content"]
        for file in files if file.language == "python" and file.parse_status == "parsed"
    }}


def parse_project(db: Session, project_id: int, source: Path | PreparedParse) -> ParseStats:
    """暂存索引，由调用方在同一事务发布索引和任务结果。"""
    prepared = source if isinstance(source, PreparedParse) else prepare_parse(source)
    stats = ParseStats()
    scanned = file_scanner.write_inventory(db, project_id, prepared.inventory)
    stats.inventory = scanned.inventory
    stats.diagnostics.extend(scanned.diagnostics)
    stats["source_files"] = len(scanned)
    stats["python_files"] = sum(item["language"] == "python" for item in scanned)
    files = {row.id: row for row in db.query(SourceFile).filter_by(project_id=project_id)}
    diagnostics = {}
    for item in scanned:
        if prepared.checkpoint is not None:
            prepared.checkpoint()
        file = files[item["id"]]
        try:
            if file.language in INDEXED_LANGUAGES:
                module = prepared.modules[file.relative_path]
                if isinstance(module, FileAnalysisError):
                    raise module
                with db.begin_nested():
                    symbols, chunks = index_source_file(db, file, item["content"], module)
                stats["symbols"] += symbols
                stats["chunks"] += chunks
                message = "空文件，无可提取符号" if file.parse_status == "empty" else f"解析成功，提取符号 {symbols} 个"
            else:
                file.parse_status = "skipped"
                message = "当前解析器不支持此语言"
            diagnostics[file.id] = {
                "relative_path": file.relative_path, "language": file.language,
                "status": file.parse_status, "message": message,
            }
        except FileAnalysisError as exc:
            logger.exception("单文件解析失败 path=%s", exc.diagnostic["relative_path"])
            file.parse_status = "failed"
            diagnostics[file.id] = exc.diagnostic

    if not stats.diagnostics and all(item["status"] != "failed" for item in diagnostics.values()):
        # 先提交到当前事务的所有符号，再解析跨文件调用。
        db.flush()
        cache = dependency_cache(files.values(), stats.inventory)
        for item in scanned:
            if prepared.checkpoint is not None:
                prepared.checkpoint()
            file = files[item["id"]]
            if file.language != "python" or file.parse_status != "parsed":
                continue
            try:
                stats["dependencies"] += extract_file_dependencies(db, file, item["content"], cache)
            except FileAnalysisError as exc:
                logger.exception("单文件依赖分析失败 path=%s", exc.diagnostic["relative_path"])
                diagnostics[item["id"]] = exc.diagnostic
                break

    stats.diagnostics.extend(diagnostics.values())
    return stats
