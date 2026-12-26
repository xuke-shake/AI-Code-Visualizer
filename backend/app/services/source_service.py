"""Read source against a named index; never substitute content from a different index."""
from pathlib import PurePosixPath
from zipfile import BadZipFile
from zlib import error as DecompressionError

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppException, BadRequestException, NotFoundException
from app.models.code_chunk import CodeChunk
from app.models.diagram import Diagram, DiagramVersion
from app.models.project import Project
from app.models.qa_record import QARecord
from app.models.source_file import SourceFile
from app.models.source_snapshot import SourceSnapshot
from app.parsing.file_scanner import scan_zip_inventory
from app.parsing.source_lines import split_source_lines
from app.services.task_source import indexed_source_matches
from app.services.upload_service import UploadService
from app.tools.hash_utils import sha256_text
from app.tools.diagram_evidence import source_locations


def save_index_sources(db: Session, project_id: int, version: str | None, inventory: dict) -> None:
    if not version:
        return
    saved = set(db.scalars(select(SourceSnapshot.relative_path).where(
        SourceSnapshot.project_id == project_id, SourceSnapshot.index_version == version,
    )))
    db.add_all([
        SourceSnapshot(project_id=project_id, index_version=version, relative_path=path, content=entry["content"])
        for path, entry in inventory.items() if path not in saved
    ])


def _verified_module(file: SourceFile, chunk: CodeChunk) -> str | None:
    # The legacy chunk omits the terminal delimiter and normalizes line endings.
    lines = chunk.content.split("\n")
    if len(lines) != file.line_count or sha256_text(chunk.content) != chunk.content_hash:
        return None
    for delimiter in ("\n", "\r\n", "\r"):
        text = delimiter.join(lines)
        for candidate in (text, text + delimiter):
            if sha256_text(candidate) == file.file_hash:
                return candidate
    return None


def _read_index_upload(project: Project, paths: set[str], prepared_inventory: dict | None) -> dict:
    # The index identifies the upload by ID. A newer package or an unvalidated
    # object cannot supply material for that index.
    if project.source_type != "zip" or not indexed_source_matches(project):
        return {}
    upload = project.repository.upload
    if upload is None or upload.owner_id != project.owner_id or upload.validation_status != "validated":
        return {}
    if prepared_inventory is not None:
        return prepared_inventory
    try:
        archive = UploadService.resolve_owned_zip(upload.object_key, project.owner_id)
        return scan_zip_inventory(archive, paths=paths)
    except (AppException, BadZipFile, OSError, RuntimeError, EOFError, DecompressionError):
        return {}


def _recover_index_sources(
    db: Session, project: Project, version: str, *,
    path: str | None = None, prepared_inventory: dict | None = None,
) -> dict:
    saved = select(SourceSnapshot.relative_path).where(
        SourceSnapshot.project_id == SourceFile.project_id,
        SourceSnapshot.index_version == version,
        SourceSnapshot.relative_path == SourceFile.relative_path,
    ).exists()
    entries = (
        select(SourceFile, CodeChunk)
        .join(Project, Project.id == SourceFile.project_id)
        .outerjoin(CodeChunk, and_(
            CodeChunk.file_id == SourceFile.id, CodeChunk.project_id == SourceFile.project_id,
            CodeChunk.chunk_type == "module", CodeChunk.start_line == 1,
            CodeChunk.end_line == SourceFile.line_count,
        ))
        .where(Project.id == project.id, Project.last_index_version == version, ~saved)
    )
    if path is not None:
        entries = entries.where(SourceFile.relative_path == path)
    recovered = {}
    hashes = {}
    for file, chunk in db.execute(entries):
        file_path = file.relative_path
        if chunk is not None and (text := _verified_module(file, chunk)) is not None:
            recovered[file_path] = {"content": text}
        elif file.file_hash:
            hashes[file_path] = file.file_hash
    pending = hashes.keys() - recovered.keys()
    if pending:
        inventory = _read_index_upload(project, pending, prepared_inventory)
        for file_path in pending:
            item = inventory.get(file_path)
            if item is not None and item["hash"] == hashes[file_path]:
                recovered[file_path] = {"content": item["content"]}
    return recovered


def archive_legacy_index(db: Session, project: Project, *, prepared_inventory: dict | None = None) -> None:
    version = project.last_index_version
    if version:
        files = _recover_index_sources(db, project, version, prepared_inventory=prepared_inventory)
        if files:
            save_index_sources(db, project.id, version, files)


def _evidence_ranges(item: dict, first, last, code):
    if type(first) is not int or type(last) is not int or first < 1 or last < first or not isinstance(code, str):
        return
    ranges = item.get("line_ranges") or [[first, last]]
    if not isinstance(ranges, list):
        return
    lines = code.split("\n")
    offset, previous = 0, first - 1
    for bounds in ranges:
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
            return
        start, end = bounds
        if type(start) is not int or type(end) is not int or not previous < start <= end <= last:
            return
        offset += end - start + 1
        previous = end
    if ranges[0][0] != first or previous != last or offset != len(lines):
        return
    offset = 0
    for start, end in ranges:
        segment = lines[offset:offset + end - start + 1]
        yield from zip(range(start, end + 1), segment)
        offset += len(segment)


def _archived_evidence(db: Session, project_id: int, version: str, path: str,
                       start: int, end: int) -> list[str] | None:
    def candidates():
        saved = db.execute(
            select(DiagramVersion.node_mapping_json, DiagramVersion.generation_json)
            .join(Diagram, Diagram.id == DiagramVersion.diagram_id)
            .where(Diagram.project_id == project_id,
                   (DiagramVersion.code_version == version) | DiagramVersion.code_version.is_(None))
        )
        for mapping, metadata in saved:
            scope = (metadata or {}).get("analysis_scope") or {}
            if scope.get("kind") == "function" and path.lower().endswith((".vue", ".ts", ".tsx")):
                # A script function can start/end mid-line. Only interior rows are
                # guaranteed to represent entire original lines without a snapshot.
                function = scope.get("function") or {}
                first, last = function.get("start_line"), function.get("end_line")
                if not (type(first) is int and type(last) is int and first < start <= end < last):
                    continue
            for key, node in (mapping or {}).items():
                if (isinstance(node, dict) and "source_locations" in node
                        and scope.get("paths") and path not in scope["paths"]):
                    continue
                for item in source_locations(node):
                    if (item.get("file_path") == path and item.get("code_version") == version
                            and isinstance(item.get("object_label"), str)
                            and ("source_locations" not in node or item.get("node_id") == key)):
                        yield item, item.get("code")
        for evidence in db.scalars(select(QARecord.evidence_json).where(
            QARecord.project_id == project_id, QARecord.source_revision == version,
        )):
            for item in evidence or []:
                if (isinstance(item, dict) and item.get("file") == path
                        and not any(start <= n <= end for n in item.get("partial_lines", ()))):
                    yield item, item.get("content")

    found = {}
    for item, text in candidates():
        for number, line in _evidence_ranges(item, item.get("start_line"), item.get("end_line"), text):
            if start <= number <= end and found.setdefault(number, line) != line:
                return None
    return [found[number] for number in range(start, end + 1)] if len(found) == end - start + 1 else None


def read_source(db: Session, project: Project, version: str, path: str, start: int, end: int) -> dict:
    if (
        any(part in {"", ".", ".."} for part in path.split("/")) or "\\" in path or ":" in path
        or PurePosixPath(path).is_absolute()
    ):
        raise BadRequestException("文件路径必须是项目内的相对路径")
    if end < start:
        raise BadRequestException("结束行不能早于起始行")

    snapshot = db.get(SourceSnapshot, (project.id, version, path))
    text = snapshot.content if snapshot is not None else None
    if text is None and project.last_index_version == version:
        files = _recover_index_sources(db, project, version, path=path)
        if path in files:
            text = files[path]["content"]
        else:
            # Publication may have archived the file after the first lookup.
            snapshot = db.get(SourceSnapshot, (project.id, version, path))
            text = snapshot.content if snapshot is not None else None

    if text is not None:
        lines = split_source_lines(text)
        if end > len(lines):
            raise BadRequestException("行号超出该版本的文件范围")
        lines = lines[start - 1:end]
    else:
        lines = _archived_evidence(db, project.id, version, path, start, end)
        if lines is None:
            raise NotFoundException("该源码版本、文件或行段暂无可用的已保存证据")

    return {
        "project_id": project.id,
        "index_version": version,
        "file_path": path,
        "start_line": start,
        "end_line": end,
        "code": "\n".join(lines),
        "lines": [{"line_number": number, "text": line} for number, line in enumerate(lines, start)],
    }
