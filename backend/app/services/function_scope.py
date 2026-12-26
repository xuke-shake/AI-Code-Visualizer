from sqlalchemy import and_, func, select

from app.agents.scenario_checks import accessor_role
from app.agents.scenario_generator import logic_hash
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictException, NotFoundException
from app.models.code_chunk import CodeChunk
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.services.index_service import has_current_index


def _functions(project: Project):
    return (
        select(Symbol, SourceFile.relative_path)
        .join(SourceFile, SourceFile.id == Symbol.file_id)
        .join(Project, Project.id == SourceFile.project_id)
        .where(
            Project.id == project.id,
            Project.status == "ready",
            Project.last_index_version == project.last_index_version,
            Symbol.project_id == project.id,
            SourceFile.parse_status == "parsed",
            Symbol.kind.in_(("function", "method")),
            Symbol.start_line > 0,
            Symbol.end_line >= Symbol.start_line,
            Symbol.end_line <= SourceFile.line_count,
        )
    )


SCRIPT_EXTENSIONS = (".vue", ".ts", ".tsx")


def script_boundaries(db: Session, project_id: int, paths: dict[int, str]) -> dict:
    """Parse each indexed module once, including scripts containing inline functions."""
    if not paths:
        return {}
    from app.parsing.vue_parser import function_column_map

    modules = db.execute(select(CodeChunk.file_id, CodeChunk.content).where(
        CodeChunk.project_id == project_id, CodeChunk.file_id.in_(paths), CodeChunk.chunk_type == "module",
    ))
    return {file_id: function_column_map(content, paths[file_id]) for file_id, content in modules}


def clip_function(symbol: Symbol, content: str, boundaries: dict) -> str | None:
    key = (symbol.qualified_name or symbol.name, symbol.start_line, symbol.end_line)
    columns = boundaries.get(symbol.file_id, {}).get(key)
    if not columns:
        return None
    lines = content.split("\n")
    lines[-1] = lines[-1][:columns[1]]
    lines[0] = lines[0][columns[0]:]
    return "\n".join(lines)


def scoped_script_content(db: Session, symbol: Symbol, path: str, content: str) -> str | None:
    return clip_function(symbol, content, script_boundaries(db, symbol.project_id, {symbol.file_id: path}))


def list_indexed_functions(db: Session, project: Project) -> list[dict]:
    if not has_current_index(project):
        return []
    stmt = _functions(project).add_columns(CodeChunk.content).outerjoin(CodeChunk, and_(
        CodeChunk.project_id == project.id, CodeChunk.file_id == Symbol.file_id,
        CodeChunk.chunk_type == Symbol.kind, CodeChunk.symbol_name == func.coalesce(Symbol.qualified_name, Symbol.name),
        CodeChunk.start_line == Symbol.start_line, CodeChunk.end_line == Symbol.end_line,
    ))
    rows = db.execute(stmt.order_by(SourceFile.relative_path, Symbol.start_line, Symbol.id)).all()
    scripts = {s.file_id: path for s, path, _ in rows if path.lower().endswith(SCRIPT_EXTENSIONS)}
    boundaries = script_boundaries(db, project.id, scripts)
    result = []
    for symbol, path, content in rows:
        if content and symbol.file_id in scripts:
            content = clip_function(symbol, content, boundaries)
        result.append({
            "id": symbol.id, "name": symbol.name, "qualified_name": symbol.qualified_name or symbol.name,
            "file_path": path, "start_line": symbol.start_line, "end_line": symbol.end_line,
            "source_revision": project.last_index_version, "version": project.last_index_version,
            "accessor": accessor_role(content) if content else None,
            "hash": logic_hash(content) if content else None,
        })
    return result


def get_indexed_function(db: Session, project: Project, function_id: int, source_revision: str | None) -> Symbol:
    if not has_current_index(project):
        raise ConflictException("当前源码尚未完成解析，请重新解析后选择函数")
    if source_revision != project.last_index_version:
        raise ConflictException("所选函数来自旧索引，请重新选择函数")
    symbol = db.scalar(_functions(project).where(Symbol.id == function_id))
    if symbol is None:
        raise NotFoundException("当前项目的源码索引中没有该函数")
    return symbol


def function_chunk_scope(symbol: Symbol):
    return (
        CodeChunk.file_id == symbol.file_id,
        CodeChunk.start_line >= symbol.start_line,
        CodeChunk.end_line <= symbol.end_line,
    )
