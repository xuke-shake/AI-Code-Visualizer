"""Add exact indexed definitions and resolved dependencies, never unrelated neighbors."""
import re
from sqlalchemy import select
from app.models.symbol import Symbol
from app.models.source_file import SourceFile
from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.services.function_scope import SCRIPT_EXTENSIONS, scoped_script_content
from app.parsing.search_terms import RUNTIME_COUNTS, GENERAL_TERMS, concepts, keyword_terms


def scoped_evidence(db, project, question, function, hits):
    locate = bool(function and re.fullmatch(
        r"\s*(?:请问|请)?(?:所选|当前|该|这个)?(?:函数|方法)(?:的)?(?:定义|源码)(?:位置|在哪(?:里|儿)?|位于何处)[？?。\s]*",
        question))
    if RUNTIME_COUNTS.search(question):
        return [], False
    # A transport or external integration must have an executable anchor.
    # Context about recipients alone cannot establish an external side effect.
    requested = concepts(keyword_terms(question)) & {"email", "sms", "webhook", "notification", "installment"}
    if requested:
        from app.parsing.search_terms import source_terms
        anchored = set()
        for hit in hits:
            path = hit.get("file") or ""
            script = path if path.lower().endswith(SCRIPT_EXTENSIONS) else ""
            for terms in source_terms(hit["content"], script_path=script).code.values():
                anchored.update(concepts(terms))
        if not (requested - {"notification"} or requested) <= anchored:
            return [], False
    names = set(re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*", question))
    candidates = []
    if not function:
        # Exact identifiers and explicit invocations can disambiguate a thin lexical match.
        matches = db.scalars(select(Symbol).where(
            Symbol.project_id == project.id, Symbol.kind.in_(("function", "method")), Symbol.name.in_(names)
        ).limit(2)).all()
        if len(matches) == 1 and re.search(r"\b"+re.escape(matches[0].name)+r"\b(?:\s*\(|`)", question):
            root = matches[0]
        else:
            if hits:
                return hits, False
            # Small repositories: require a named operation and an executable
            # operand, never a comment, runtime statistic or unsupported capability.
            from app.services.semantic_search import NON_RUNTIME_DIRS
            from pathlib import PurePosixPath
            query = concepts(keyword_terms(question)) - GENERAL_TERMS
            candidates = []
            for symbol, path in db.execute(select(Symbol, SourceFile.relative_path)
                    .join(SourceFile, SourceFile.id == Symbol.file_id)
                    .where(Symbol.project_id == project.id, SourceFile.project_id == project.id,
                           Symbol.kind.in_(("function", "method"))).limit(501)):
                if NON_RUNTIME_DIRS.intersection(PurePosixPath(path.lower()).parts[:-1]):
                    continue
                operation = query & concepts(keyword_terms(symbol.name))
                operands = query & concepts(keyword_terms(symbol.signature or "")) - operation
                if operation and (operands or (len(operation) == 1 and len(query) <= 2
                                              and re.search(r"\d", question))):
                    candidates.append(symbol)
            if not candidates or len(candidates) > 4:
                return [], False
            root = candidates[0]
    else:
        root = function
        if not locate and not hits and root.name not in names:
            return [], False
    queue, visited, found = [s.id for s in candidates] if candidates else [root.id], set(), []
    while queue and len(visited) < 8:
        sid = queue.pop(0)
        if sid in visited:
            continue
        visited.add(sid)
        symbol = db.get(Symbol, sid)
        if not symbol or symbol.project_id != project.id:
            continue
        pair = db.execute(select(CodeChunk, SourceFile.relative_path)
            .join(SourceFile, SourceFile.id == CodeChunk.file_id)
            .where(CodeChunk.project_id == project.id, SourceFile.project_id == project.id,
                   CodeChunk.index_revision == project.last_index_version,
                   CodeChunk.file_id == symbol.file_id, CodeChunk.chunk_type == symbol.kind,
                   CodeChunk.start_line == symbol.start_line, CodeChunk.end_line == symbol.end_line,
                   CodeChunk.symbol_name == (symbol.qualified_name or symbol.name))).first()
        if not pair:
            continue
        chunk, path = pair
        content = chunk.content
        if path.lower().endswith(SCRIPT_EXTENSIONS):
            content = scoped_script_content(db, symbol, path, content)
            if not content:
                continue
            # A function may start/end mid-line. Such excerpts cannot serve
            # as complete lines for the historical source reader.
            partial = [n for n, raw, clipped in zip(range(chunk.start_line, chunk.end_line + 1),
                                                    chunk.content.split("\n"), content.split("\n"))
                       if raw != clipped]
            if partial:
                for hit in hits:
                    if hit.get("file") == path and hit.get("symbol") == chunk.symbol_name:
                        hit["partial_lines"] = partial
        else:
            partial = []
        found.append(dict(file=path, start_line=chunk.start_line, end_line=chunk.end_line,
                          symbol=chunk.symbol_name, kind=chunk.chunk_type, symbol_start_line=chunk.start_line,
                          symbol_end_line=chunk.end_line, content=content, revision=project.last_index_version,
                          score=1.0, sources=["definition" if sid == root.id else "call"],
                          _anchor_line=chunk.start_line))
        if partial:
            found[-1]["partial_lines"] = partial
        if locate:
            break
        queue.extend(db.scalars(select(Dependency.target_symbol_id).where(
            Dependency.project_id == project.id, Dependency.source_symbol_id == sid,
            Dependency.relation_type == "calls", Dependency.target_symbol_id.is_not(None)
        ).order_by(Dependency.id).limit(8)))
    if locate or len(found) > 1 or not hits:
        return found, locate and bool(found)
    return hits, False
