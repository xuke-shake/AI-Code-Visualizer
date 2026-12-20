"""Read-only source evidence for rule diagrams saved by the pre-0007 generator."""

import re
from pathlib import PurePosixPath
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.orchestrator import AgentOrchestrator, CodeChunkContext, SourceFileContext, SymbolContext
from app.models.code_chunk import CodeChunk
from app.models.source_file import SourceFile
from app.parsing.tree_parser import parse_source
from app.tools.diagram_evidence import read_graph
from app.tools.hash_utils import sha256_text


class SavedFile(NamedTuple):
    id: int
    path: str
    digest: str
    revision: str


_INDEX_REVISION = re.compile(r"(?:upload:[1-9]\d*:|git:)v[345]:[0-9a-f]{32}")


def _saved_file(item: dict) -> SavedFile | None:
    file_id = item.get("file_id")
    path = item.get("file_path")
    digest = item.get("file_hash")
    revision = item.get("code_version")
    if (
        item.get("unresolved")
        or type(file_id) is not int or file_id < 1
        or not isinstance(path, str) or not path or path.startswith("/") or "\\" in path
        or ".." in PurePosixPath(path).parts
        or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
        or not isinstance(revision, str) or not _INDEX_REVISION.fullmatch(revision)
    ):
        return None
    return SavedFile(file_id, path, digest, revision)


def _archived_file_text(item: dict, digest: str) -> str | None:
    code, end = item.get("code"), item.get("end_line")
    if not isinstance(code, str) or type(end) is not int or len(code.split("\n")) != end:
        return None
    # Code chunks store LF-separated lines without the final delimiter. A
    # successful comparison against the saved whole-file hash proves the lines.
    for delimiter in ("\n", "\r\n", "\r"):
        text = code.replace("\n", delimiter)
        if sha256_text(text) == digest or sha256_text(text + delimiter) == digest:
            return code
    return None


def _rule_objects(
    orchestrator: AgentOrchestrator, diagram_type: str, file: SavedFile, code: str,
) -> tuple[dict, dict]:
    parsed = []
    if file.path.lower().endswith(".py"):
        try:
            parsed = parse_source(code)
        except SyntaxError:
            # An unparsed file can still have a rule diagram file node.
            pass
    line_count = len(code.split("\n"))
    source = SourceFileContext(file.id, file.path, None, line_count, file.digest)
    symbols = [
        SymbolContext(i, file.id, symbol.name, symbol.kind, symbol.qualified_name,
                      symbol.start_line, symbol.end_line, symbol.signature)
        for i, symbol in enumerate(parsed, start=1)
    ]
    module = CodeChunkContext(0, file.id, "module", None, 1, line_count, code)
    rule, expected = orchestrator._build_by_type("", "", diagram_type, [source], symbols, [module])
    graph = read_graph(rule)
    return (graph.object_signatures(), expected) if graph else ({}, {})


def recover_legacy_mapping(
    db: Session, project_id: int, diagram_type: str, code: str, mapping: dict,
) -> dict:
    graph = read_graph(code)
    if not graph or graph.diagram_type != diagram_type:
        return mapping

    # The old rules saved a whole-file entry for every file, even when the
    # clickable objects were methods. Link symbol evidence to that same record.
    file_records: dict[SavedFile, list[dict]] = {}
    for item in mapping.values():
        if not isinstance(item, dict) or item.get("diagram_type") != diagram_type:
            continue
        if item.get("object_type") == "file" and item.get("start_line") == 1 and (file := _saved_file(item)):
            file_records.setdefault(file, []).append(item)
    if len({file.revision for file in file_records}) != 1:
        return mapping

    archive: dict[SavedFile, str] = {}
    missing: dict[SavedFile, set[int]] = {}
    for file, records in file_records.items():
        matched = {
            text for record in records
            if (text := _archived_file_text(record, file.digest)) is not None
        }
        if len(matched) == 1:
            archive[file] = matched.pop()
        elif not matched:
            missing[file] = {
                item["end_line"] for item in records if type(item.get("end_line")) is int
            }

    if missing:
        rows = db.execute(
            select(SourceFile.id, SourceFile.relative_path, SourceFile.file_hash,
                   SourceFile.line_count, CodeChunk.content, CodeChunk.content_hash)
            .join(CodeChunk, CodeChunk.file_id == SourceFile.id)
            .where(
                SourceFile.project_id == project_id,
                SourceFile.id.in_({file.id for file in missing}),
                CodeChunk.project_id == project_id,
                CodeChunk.chunk_type == "module",
                CodeChunk.start_line == 1,
                CodeChunk.end_line == SourceFile.line_count,
            )
        ).all()
        indexed: dict[tuple, set[str]] = {}
        for file_id, path, digest, line_count, text, text_hash in rows:
            if len(text.split("\n")) == line_count and sha256_text(text) == text_hash:
                indexed.setdefault((file_id, path, digest, line_count), set()).add(text)
        for file, ends in missing.items():
            candidates = set().union(*(indexed.get((*file[:3], end), set()) for end in ends))
            if len(candidates) == 1:
                archive[file] = candidates.pop()

    restored = dict(mapping)
    rule_cache: dict[SavedFile, tuple[dict, dict]] = {}
    orchestrator = AgentOrchestrator()
    for node_id, signature in graph.object_signatures().items():
        saved = mapping.get(node_id)
        if (
            not isinstance(saved, dict) or "object_label" in saved
            or saved.get("diagram_type") != diagram_type or saved.get("node_id") != node_id
            or (file := _saved_file(saved)) not in archive
        ):
            continue
        if file not in rule_cache:
            rule_cache[file] = _rule_objects(orchestrator, diagram_type, file, archive[file])
        signatures, expected = rule_cache[file]
        match = expected.get(node_id)
        owner = node_id.split("+", 1)[0]
        owner_evidence = restored.get(owner)
        if (
            match and not match.get("unresolved") and signatures.get(node_id) == signature
            and (owner == node_id or (
                isinstance(owner_evidence, dict) and owner_evidence.get("object_label") == signatures[owner][0]
            ))
            and all(saved.get(field) == match[field] for field in ("start_line", "end_line", "code"))
            and (saved.get("symbol_id") is None) == (match["symbol_id"] is None)
        ):
            restored[node_id] = {**saved, "object_label": signature[0]}
    return restored

