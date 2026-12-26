"""Versioned local code retrieval using lexical ranks and sparse concept vectors."""

from bisect import bisect_right
from collections import Counter, defaultdict
import heapq
import json
import math
from pathlib import PurePosixPath

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing.search_terms import CJK, GENERAL_TERMS, RUNTIME_COUNTS, concepts, keyword_terms, source_terms
from app.services.index_service import has_current_index
from app.services.function_scope import SCRIPT_EXTENSIONS, function_chunk_scope, scoped_script_content


VECTOR_ALGORITHM = "code-concepts-v11"
FUNCTION_TYPES = {"function", "method"}
NON_RUNTIME_DIRS = {"doc", "docs", "test", "tests", "fixture", "fixtures", "vendor", "third_party", "locales"}
WINDOW_LINES = 48
MIN_WINDOW_COVERAGE = 0.24
MIN_BEST_COVERAGE = 0.45
MIN_FOCUS_COVERAGE = 0.68
RELATED_CONCEPTS = {
    "current": ("revision", "snapshot"),
    "encoding": ("decode", "diagnostic"),
    "evidence": ("snapshot",),
    "expire": ("minute",),
    "fail": ("diagnostic", "rollback"),
    "login": ("credential",),
    "remove": ("retain", "rollback"),
    "revision": ("hash",),
}


def _cached_regions(chunk: CodeChunk, revision: str) -> list | None:
    if not chunk.semantic_vector or chunk.index_revision != revision:
        return None
    try:
        payload = json.loads(chunk.semantic_vector)
        if isinstance(payload, dict) and payload.get("algorithm") == VECTOR_ALGORITHM:
            regions = payload.get("regions")
            if isinstance(regions, list):
                return regions
    except ValueError:
        pass
    return None


def _ranges_by_chunk(chunks: list[CodeChunk]) -> dict[int, list[tuple[int, int]]]:
    """Assign each source line to its shortest containing chunk."""
    starts = defaultdict(list)
    boundaries = set()
    for chunk in chunks:
        starts[chunk.start_line].append(chunk)
        boundaries.update((chunk.start_line, chunk.end_line + 1))

    boundaries = sorted(boundaries)
    active = []
    ranges = defaultdict(list)
    for start, next_start in zip(boundaries, boundaries[1:]):
        for chunk in starts[start]:
            priority = (
                chunk.end_line - chunk.start_line,
                chunk.chunk_type not in FUNCTION_TYPES,
                chunk.chunk_type == "module",
                chunk.symbol_name or "",
                chunk.id,
            )
            heapq.heappush(active, (priority, chunk))
        while active and active[0][1].end_line < start:
            heapq.heappop(active)
        if active:
            owned = ranges[active[0][1].id]
            if owned and owned[-1][1] + 1 == start:
                start = owned.pop()[0]
            owned.append((start, next_start - 1))
    return ranges


def _index_regions(chunk: CodeChunk, ranges: list[tuple[int, int]], *, script_path: str = "") -> list[dict]:
    if not ranges:
        return []
    terms = source_terms(chunk.content, script_path=script_path)
    symbol_terms = concepts(keyword_terms(chunk.symbol_name or ""))
    regions = []
    for start, end in ranges:
        for first in range(start, end + 1, WINDOW_LINES):
            last = min(first + WINDOW_LINES - 1, end)
            rows, counts, notes = [], Counter(), set()
            called, reads, writes = set(), set(), set()
            for line in range(first, last + 1):
                offset = line - chunk.start_line + 1
                words = terms.code.get(offset, set())
                if words:
                    rows.append((line, sorted(words)))
                    counts.update(concepts(words))
                notes.update(terms.hints.get(offset, set()))
                called.update(terms.calls.get(offset, set()))
                reads.update(terms.reads.get(offset, set()))
                writes.update(terms.writes.get(offset, set()))
            if counts:
                weights = {
                    term: (1 + math.log(count)) * (1.5 if term in symbol_terms else 1)
                    for term, count in sorted(counts.items())
                }
                norm = math.sqrt(math.fsum(weight * weight for weight in weights.values()))
                regions.append({
                    "start": first, "end": last, "rows": rows,
                    "vector": {term: round(weight / norm, 6) for term, weight in weights.items()},
                    "hints": sorted(concepts(notes)),
                    "calls": sorted(called),
                    "reads": sorted(reads),
                    "writes": sorted(writes),
                })
    return regions


def _script_spans(module, chunks, path):
    """Partition original character offsets between modules and nested functions."""
    from app.parsing.vue_parser import function_column_map, vue_runtime_ranges

    source = module.content
    starts = [0]
    for line in source.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    ranges = list(vue_runtime_ranges(source, starts)) if path.lower().endswith(".vue") else [(0, len(source))]
    intervals = [(lo, hi, module.id) for lo, hi in ranges]
    bounds = function_column_map(source, path)
    for chunk in chunks:
        if chunk.chunk_type not in FUNCTION_TYPES:
            continue
        first, last = chunk.start_line, chunk.end_line
        columns = bounds.get((chunk.symbol_name, first, last))
        if columns and 1 <= first <= last <= len(starts):
            left = starts[first - 1] + columns[0]
            right = starts[last - 1] + columns[1]
            intervals.append((left, right, chunk.id))

    # Syntax tree spans are nested or disjoint. Emit the parent's prefix and
    # resume after the child, even if all three spans share a physical line.
    owned = defaultdict(list)
    stack = []
    for left, right, key in sorted(intervals, key=lambda t: (t[0], -t[1])):
        while stack and stack[-1][1] <= left:
            start, end, owner = stack.pop()
            owned[owner].append((start, end))
        if stack:
            start, end, owner = stack[-1]
            owned[owner].append((start, left))
            stack[-1] = (right, end, owner)
        stack.append((left, right, key))
    for start, end, owner in stack:
        owned[owner].append((start, end))
    return starts, owned


def _script_regions(chunk, source, starts, spans, path):
    """Keep snippets contiguous. Never splice separated pieces into a synthetic line."""
    regions = []
    for lo, hi in spans:
        while lo < hi and source[lo] == "\n":
            lo += 1
        while hi > lo and source[hi - 1] == "\n":
            hi -= 1
        if hi <= lo or not source[lo:hi].strip(" \t;,"):
            continue
        first, last = bisect_right(starts, lo), bisect_right(starts, hi - 1)
        part = CodeChunk(start_line=first, end_line=last, symbol_name=chunk.symbol_name, content=source[lo:hi])
        for region in _index_regions(part, [(first, last)], script_path=path):
            region["slice"] = first, lo - starts[first - 1], last, hi - starts[last - 1]
            regions.append(region)
    return regions


def build_semantic_index(db: Session, project: Project) -> int:
    """Upgrade missing/stale cache rows under the caller's source transaction."""
    if not has_current_index(project):
        raise ValueError("当前源码尚未完成解析")
    revision = project.last_index_version
    by_file = defaultdict(list)
    for chunk in db.scalars(select(CodeChunk).where(CodeChunk.project_id == project.id)):
        by_file[chunk.file_id].append(chunk)
    built = 0
    scripts = dict(db.execute(select(SourceFile.id, SourceFile.relative_path).where(
        SourceFile.project_id == project.id, SourceFile.language.in_(("vue", "typescript")),
    )).all())
    for file_id, chunks in by_file.items():
        stale = [chunk for chunk in chunks if _cached_regions(chunk, revision) is None]
        if not stale:
            continue
        module = next((c for c in chunks if c.chunk_type == "module"), None)
        script = file_id in scripts and module is not None
        if script:
            starts, spans = _script_spans(module, chunks, scripts[file_id])
        else:
            ranges = _ranges_by_chunk(chunks)
        for chunk in stale:
            if script:
                regions = _script_regions(chunk, module.content, starts, spans[chunk.id], scripts[file_id])
            else:
                regions = _index_regions(chunk, ranges[chunk.id])
            chunk.semantic_vector = json.dumps({
                "algorithm": VECTOR_ALGORITHM, "regions": regions,
            }, separators=(",", ":"), ensure_ascii=False)
            chunk.index_revision = revision
            built += 1
    if built:
        db.flush()
    return built


def _query_features(words: set[str]) -> tuple[dict[str, float], set[str]]:
    terms = concepts(words)
    focus = terms - GENERAL_TERMS
    named = {term for term in focus if not CJK.search(term)}
    # Untranslated Chinese bigrams can help a lexical match, but shouldn't
    # outvote recognized domain concepts in a natural-language rephrasing.
    weights = {
        term: (0.12 if named else 0.5) if CJK.search(term) else 0.35 if term in GENERAL_TERMS else 1.0
        for term in sorted(terms)
    }
    if "detect" in weights:
        weights["detect"] = 0.65
    for term in sorted(terms):
        for neighbor in RELATED_CONCEPTS.get(term, ()):
            weights.setdefault(neighbor, 0.5 if neighbor in {"snapshot", "hash"} else 0.25)
    return weights, named or focus


def _position(candidate):
    chunk, path, region = candidate["chunk"], candidate["path"], candidate["region"]
    return path, region["start"], region["end"], chunk.symbol_name or ""


def _ranked_candidates(
    db: Session, project: Project, question: str, function: Symbol | None = None,
) -> list[dict]:
    if not has_current_index(project):
        raise ValueError("当前源码尚未完成解析")
    if RUNTIME_COUNTS.search(question):
        return []
    words = keyword_terms(question)
    query, focus = _query_features(words)
    if not focus:
        return []
    total = math.fsum(query.values())
    norm = math.sqrt(math.fsum(weight * weight for weight in query.values()))

    revision = project.last_index_version
    query_chunks = (
        select(CodeChunk, SourceFile.relative_path)
        .join(SourceFile, CodeChunk.file_id == SourceFile.id)
        .where(CodeChunk.project_id == project.id, SourceFile.project_id == project.id,
               CodeChunk.index_revision == revision, SourceFile.parse_status == "parsed")
    )
    if function is not None:
        query_chunks = query_chunks.where(*function_chunk_scope(function))
        if function.file.relative_path.lower().endswith(SCRIPT_EXTENSIONS):
            query_chunks = query_chunks.where(
                CodeChunk.chunk_type == function.kind,
                CodeChunk.symbol_name == (function.qualified_name or function.name),
                CodeChunk.start_line == function.start_line, CodeChunk.end_line == function.end_line,
            )
    chunks = db.execute(query_chunks)
    explicit_path = question.replace("\\", "/").casefold()
    all_matches, ranked = set(), []
    for chunk, path in chunks:
        path_dirs = {part.casefold() for part in PurePosixPath(path).parts[:-1]}
        if function is None and NON_RUNTIME_DIRS.intersection(path_dirs) and path.casefold() not in explicit_path:
            continue
        symbol_affinity = concepts(keyword_terms(chunk.symbol_name or ""))
        path_affinity = concepts(keyword_terms(path))
        if function is not None and path.lower().endswith(SCRIPT_EXTENSIONS):
            # Line-based cached regions can belong to a sibling on the same line.
            # Re-rank only the selected columns, without changing the stored chunk.
            content = scoped_script_content(db, function, path, chunk.content)
            if not content:
                continue
            chunk = CodeChunk(file_id=chunk.file_id, symbol_name=chunk.symbol_name, chunk_type=chunk.chunk_type,
                              start_line=chunk.start_line, end_line=chunk.end_line, content=content)
            regions = _index_regions(chunk, [(chunk.start_line, chunk.end_line)], script_path=path)
        else:
            regions = _cached_regions(chunk, revision) or []
        scope_terms = set().union(*(region["vector"] for region in regions))
        for region in regions:
            vector = region["vector"]
            matches = query.keys() & vector.keys()
            all_matches.update(matches)
            symbol_matches = (query.keys() & symbol_affinity) - matches
            if not matches or not (focus & (matches | symbol_matches)):
                continue
            # A long definition can have matching behavior far from its header.
            # Its name helps rank that behavior, with a lower weight than code.
            direct = math.fsum(query[term] for term in matches)
            context = math.fsum(query[term] for term in symbol_matches) * 0.55
            if focus & matches:
                shared = (focus & scope_terms) - matches - symbol_matches
                context += math.fsum(query[term] for term in shared) * 0.25
            coverage = (direct + context) / total
            if coverage < MIN_WINDOW_COVERAGE:
                continue
            cosine = math.fsum(query[term] * vector[term] for term in matches) / norm
            bonus = (
                0.20 * len(matches & symbol_affinity) + 0.13 * len(matches & path_affinity)
                + 0.02 * len(query.keys() & set(region["hints"]))
            ) / len(query)
            exact = words.intersection(word for _, row in region["rows"] for word in row)
            # Exact matches for incidental words (such as a language name)
            # should not outrank a match on the requested behavior.
            keyword = len(exact) / len(words) if concepts(exact) & focus else 0
            ranked.append({
                "chunk": chunk, "path": path, "region": region, "query": query,
                "coverage": coverage, "matches": matches,
                "semantic": 0.70 * coverage + 0.30 * cosine + bonus,
                "keyword": keyword,
            })
    focus_coverage = math.fsum(query[term] for term in focus & all_matches) / math.fsum(query[term] for term in focus)
    if focus_coverage < MIN_FOCUS_COVERAGE or max((row["coverage"] for row in ranked), default=0) < MIN_BEST_COVERAGE:
        return []
    return ranked


def _hit(row: dict, revision: str, score: float, sources: list[str]) -> dict:
    chunk, path, region = row["chunk"], row["path"], row["region"]
    start, end = region["start"], region["end"]
    lines = chunk.content.split("\n")
    partial = []
    if "slice" in region:
        first, left, last, right = region["slice"]
        for number in sorted({first, last}):
            if start <= number <= end:
                index = number - chunk.start_line
                raw = lines[index]
                lines[index] = raw[left if number == first else 0:right if number == last else None]
                if lines[index] != raw:
                    partial.append(number)
    query = row["query"]
    line_matches = [
        (line, query.keys() & concepts(set(words)))
        for line, words in region["rows"]
    ]
    def anchor_priority(item):
        line, single = item
        nearby = set().union(*(matches for other, matches in line_matches if abs(line - other) <= 6))
        coverage = math.fsum(query[term] for term in nearby)
        local = math.fsum(query[term] for term in single)
        return -coverage, -local, line

    return {
        "file": path, "start_line": start, "end_line": end, "symbol": chunk.symbol_name,
        "kind": chunk.chunk_type, "symbol_start_line": chunk.start_line, "symbol_end_line": chunk.end_line,
        "content": "\n".join(lines[start - chunk.start_line:end - chunk.start_line + 1]),
        **({"partial_lines": partial} if partial else {}),
        "revision": revision, "score": round(score, 4), "sources": sources,
        "_anchor_line": min((item for item in line_matches if item[1]), key=anchor_priority)[0],
    }


def search_semantic(db: Session, project: Project, question: str, limit: int = 8) -> list[dict]:
    ranked = sorted(_ranked_candidates(db, project, question), key=lambda row: (-row["semantic"], _position(row)))
    return [_hit(row, project.last_index_version, row["semantic"], ["semantic"]) for row in ranked[:limit]]


def _scope(row):
    chunk = row["chunk"]
    return chunk.file_id, chunk.symbol_name


def _call_links(db: Session, project_id: int) -> dict[tuple, set[str]]:
    origin, target = aliased(Symbol), aliased(Symbol)
    links = defaultdict(set)
    rows = db.execute(
        select(origin.file_id, func.coalesce(origin.qualified_name, origin.name),
               target.file_id, func.coalesce(target.qualified_name, target.name), target.name)
        .select_from(Dependency)
        .join(origin, origin.id == Dependency.source_symbol_id)
        .join(target, target.id == Dependency.target_symbol_id)
        .where(Dependency.project_id == project_id, Dependency.relation_type == "calls",
               origin.project_id == project_id, target.project_id == project_id)
    )
    for origin_file, origin_name, target_file, target_name, call in rows:
        links[(origin_file, origin_name), (target_file, target_name)].add(call)
    return links


def _calls(caller, callee, links: dict) -> bool:
    return bool(links.get((_scope(caller), _scope(callee)), set()).intersection(caller["region"]["calls"]))


def _select_windows(rows: list[dict], links: dict, limit: int) -> list[dict]:
    """Promote a matched call site or definition and complementary search windows."""
    selected = []
    covered = set()
    scopes = Counter()
    unresolved = defaultdict(set)
    defined = defaultdict(set)
    while rows and len(selected) < limit:
        def priority(item):
            row = item["row"]
            scope = _scope(row)
            repeats = scopes[scope]
            # Cross-file calls help break ties, but should not crowd out the
            # caller's local control flow when a package root is resolved.
            linked_files = {
                _scope(prior["row"])[0] for prior in selected
                if _calls(row, prior["row"], links) or _calls(prior["row"], row, links)
            }
            definitions = unresolved[scope].intersection(row["region"]["writes"])
            supplies_value = any(
                (concepts(keyword_terms(name)) - GENERAL_TERMS) & row["query"].keys()
                for name in definitions
            )
            extra = math.fsum(row["query"][term] for term in row["matches"] - covered)
            novelty = extra / math.fsum(row["query"].values())
            related = (0.20 if extra and scope[0] in linked_files else 0.02) if linked_files and not repeats else 0
            score = (item["score"] + related + (0.56 if supplies_value else 0)
                     + 0.15 * novelty - 0.035 * repeats)
            return -score, _position(row)

        chosen = min(rows, key=priority)
        rows.remove(chosen)
        selected.append(chosen)
        row = chosen["row"]
        scope = _scope(row)
        covered.update(row["matches"])
        scopes[scope] += 1
        defined[scope].update(row["region"]["writes"])
        unresolved[scope].update(row["region"]["reads"])
        unresolved[scope].difference_update(defined[scope])
    return selected


def search_code(
    db: Session, project: Project, question: str, limit: int = 8, *, function: Symbol | None = None,
) -> list[dict]:
    """Blend the two ranks over the same non-overlapping source ranges."""
    if limit <= 0:
        return []
    ranked = _ranked_candidates(db, project, question, function)
    merged = {}
    for source in ("keyword", "semantic"):
        results = sorted((row for row in ranked if row[source] > 0), key=lambda row: (-row[source], _position(row)))
        for rank, row in enumerate(results, 1):
            key = (project.last_index_version, *_position(row))
            item = merged.setdefault(key, {"row": row, "rank": 0.0, "sources": []})
            if source not in item["sources"]:
                item["rank"] += 6 / (5 + rank)
                item["sources"].append(source)
    for item in merged.values():
        item["score"] = 0.82 * item["row"]["semantic"] + 0.18 * item["rank"] / 2
    links = _call_links(db, project.id) if merged else {}
    rows = _select_windows(list(merged.values()), links, limit)
    return [_hit(item["row"], project.last_index_version, item["score"], item["sources"]) for item in rows]
