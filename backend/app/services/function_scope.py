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


def list_indexed_functions(db: Session, project: Project) -> list[dict]:
    if not has_current_index(project):
        return []
    stmt = _functions(project).add_columns(CodeChunk.content).outerjoin(CodeChunk, and_(
        CodeChunk.project_id == project.id, CodeChunk.file_id == Symbol.file_id,
        CodeChunk.chunk_type == Symbol.kind, CodeChunk.symbol_name == func.coalesce(Symbol.qualified_name, Symbol.name),
        CodeChunk.start_line == Symbol.start_line, CodeChunk.end_line == Symbol.end_line,
    ))
    rows = db.execute(stmt.order_by(SourceFile.relative_path, Symbol.start_line, Symbol.id))
    return [
        {
            "id": symbol.id, "name": symbol.name, "qualified_name": symbol.qualified_name or symbol.name,
            "file_path": path, "start_line": symbol.start_line, "end_line": symbol.end_line,
            "source_revision": project.last_index_version, "version": project.last_index_version,
            "accessor": accessor_role(content) if content else None,
            "hash": logic_hash(content) if content else None,
        }
        for symbol, path, content in rows
    ]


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
