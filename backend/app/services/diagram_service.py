from datetime import datetime, timezone, timedelta
from functools import cache
from secrets import token_urlsafe
from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session
from app.agents.orchestrator import (
    AgentOrchestrator,
    AnalysisContextSnapshot,
    CodeChunkContext,
    SourceFileContext,
    SymbolContext,
)
from app.agents.source_matches import executable_lines
from app.agents.branch_sources import reconcile_branches
from app.models.source_snapshot import SourceSnapshot
from app.parsing.source_lines import normalize_newlines
from app.tools.hash_utils import sha256_text
from app.core.exceptions import BadRequestException, ConflictException, ForbiddenException, NotFoundException, AppException
from app.models.agent_run import AgentRun
from app.models.analysis_task import AnalysisTask
from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.diagram import Diagram, DiagramVersion
from app.models.project import Project
from app.models.repository import Repository
from app.models.user import User
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.services.index_service import has_current_index
from app.services.function_scope import get_indexed_function
from app.services.legacy_diagram_evidence import recover_legacy_mapping
from app.schemas.diagram import AnalysisCreate, DiagramUpdate
from app.tools.diagram_evidence import pack_locations, read_graph, retain_evidence, source_locations
from app.services.export_calls import verified_mapping
from app.tools.mermaid_validator import validate_mermaid
from app.services.task_source import same_source
from app.tasks.common import TaskStopped, check_deadline, finish_success, set_stage, sqlite_lock_budget, update_task


def _source_window(content, path, function):
    """Reproduce the range and boundary columns used to build a function-only prompt."""
    lines = content.split("\n")
    if not function:
        return 1, lines
    first, last = function.get("start_line"), function.get("end_line")
    if path.lower().endswith((".vue", ".ts", ".tsx")):
        from app.parsing import script_symbols
        from app.parsing.vue_parser import function_columns

        name = function.get("qualified_name") or function.get("name")
        if first is None or last is None:
            # A selection by qualified name stores no line numbers.
            try:
                language = "vue" if path.lower().endswith(".vue") else "typescript"
                matches = [s for s in script_symbols(language, path, content) if name in (s.name, s.qualified_name)]
            except SyntaxError:
                return 1, []
            if len(matches) != 1:
                return 1, []
            first, last = matches[0].start_line, matches[0].end_line
        columns = function_columns(content, path, name, first, last)
        if not columns:
            return 1, []
        lines[last - 1] = lines[last - 1][:columns[1]]
        lines[first - 1] = lines[first - 1][columns[0]:]
    if first is not None and last is not None:
        return first, lines[first - 1:last]
    return 1, lines


def scope_warning(reason):
    """Carry only known limits, never arbitrary provider text, across edits and exports."""
    warning = ""
    if isinstance(reason, str):
        if "省略部分源码" in reason:
            warning += "模型上下文已省略部分源码。"
        if "目标代码证据不足" in reason:
            warning += "目标代码证据不足，请结合完整源码核对。"
    return warning


def _verified_locations(code, mapping, revision, scope, load):
    """Apply the same revision and range checks before and after a node loses secondary sites."""
    def cited(v):
        return isinstance(v, dict) and ("source_locations" in v or "reference_line" in v)

    if not mapping or not any(map(cited, mapping.values())):
        return mapping
    graph = read_graph(code)
    signatures = graph.object_signatures() if graph else {}
    function = scope.get("function") or {}
    paths = set(scope.get("paths") or ())
    windows = {}
    result = dict(mapping)
    for key, item in mapping.items():
        if not cited(item):
            continue
        if item.get("unresolved"):
            result[key] = {k: v for k, v in item.items() if k != "source_locations"}
            continue
        verified = []
        for loc in source_locations(item):
            path = loc.get("file_path")
            start, ref, end = (loc.get(k) for k in ("start_line", "reference_line", "end_line"))
            snippet = loc.get("code")
            if (not isinstance(path, str) or not path or not revision or loc.get("code_version") != revision
                    or not all(type(i) is int for i in (start, ref, end)) or not 1 <= start <= ref <= end
                    or not isinstance(snippet, str) or snippet.count("\n") != end - start
                    or not snippet.split("\n")[ref - start].strip() or not loc.get("file_hash")
                    or loc.get("node_id") != key or type(loc.get("file_id")) is not int
                    or key not in signatures or signatures[key][0] != loc.get("object_label")
                    or (paths and path not in paths) or (function and function.get("path") != path)):
                continue
            # Older versions may have only inline evidence. Never substitute a newer source file.
            snapshot = load(path)
            if snapshot:
                digest, text = snapshot
                if digest != loc.get("file_hash"):
                    continue
                if path not in windows:
                    windows[path] = _source_window(text, path, function)
                first, lines = windows[path]
                if (not first <= start <= end < first + len(lines)
                        or "\n".join(lines[start - first:end - first + 1]) != loc.get("code")):
                    continue
            # A secondary reference cannot introduce structural edges on promotion.
            if (path, loc.get("reference_line")) != (item.get("file_path"), item.get("reference_line")):
                loc = {k: v for k, v in loc.items() if k not in ("calls_from", "structure_from")}
            verified.append(loc)
        if verified:
            result[key] = pack_locations(verified)
        else:
            result.pop(key)
    return result


class DiagramService:
    def __init__(self, db: Session):
        self.db = db

    def get_diagram(self, user: User, diagram_id: int) -> Diagram:
        diagram = self.db.get(Diagram, diagram_id)
        if not diagram:
            raise NotFoundException("图表不存在")
        project = self.db.get(Project, diagram.project_id)
        if not project or (user.role != "admin" and project.owner_id != user.id):
            raise ForbiddenException("无权访问该图表")
        return diagram

    def list_versions(self, project_id: int) -> list[dict]:
        rows = self.db.execute(
            select(
                Diagram.id, DiagramVersion.title, Diagram.diagram_type,
                DiagramVersion.version, DiagramVersion.saved_at,
            )
            .join(DiagramVersion, DiagramVersion.diagram_id == Diagram.id)
            .where(Diagram.project_id == project_id)
            .order_by(Diagram.created_at.desc(), Diagram.id.desc(), DiagramVersion.version.desc())
        ).mappings()
        return [dict(row) for row in rows]

    def read_version(self, user: User, project_id: int, diagram_id: int, version: int) -> dict:
        diagram = self.get_diagram(user, diagram_id)
        if diagram.project_id != project_id:
            raise NotFoundException("项目中没有该图表")
        snapshot = self.db.get(DiagramVersion, (diagram_id, version))
        if snapshot is None:
            raise NotFoundException("该图表版本暂无已保存的快照")
        return self.serialize_diagram(diagram, snapshot)

    def _generation_task(self, diagram: Diagram) -> AnalysisTask | None:
        tasks = (
            self.db.query(AnalysisTask)
            .filter(AnalysisTask.project_id == diagram.project_id, AnalysisTask.task_type == "diagram")
            .order_by(AnalysisTask.created_at.desc())
        )
        return next((
            task for task in tasks
            if isinstance(task.result_json, dict) and task.result_json.get("diagram_id") == diagram.id
        ), None)

    def _snapshot_mapping(
        self, diagram: Diagram, version: Diagram | DiagramVersion, task: AnalysisTask | None = None,
    ) -> dict | None:
        mapping = version.node_mapping_json
        if version.version != 1 or not mapping or not any(
            isinstance(item, dict) and item.get("file_path") and "object_label" not in item
            for item in mapping.values()
        ):
            return mapping
        task = task or self._generation_task(diagram)
        if (
            task is None or task.status != "success" or task.user_id != diagram.creator_id
            or task.result_json.get("generation_mode") != "structural_fallback"
            or not any(run.agent_name == "RuleDiagramAgent" and run.status == "success" for run in task.agent_runs)
        ):
            return mapping
        return recover_legacy_mapping(
            self.db, diagram.project_id, diagram.diagram_type, version.mermaid_code, mapping,
        )

    def _version_metadata(
        self, diagram: Diagram, version: Diagram | DiagramVersion, mapping: dict | None,
    ) -> tuple[str | None, dict]:
        if isinstance(version, DiagramVersion) and version.generation_json is not None:
            return version.code_version, version.generation_json
        task = self._generation_task(diagram)
        result = task.result_json if task and task.status == "success" else {}
        revisions = {
            item["code_version"] for item in (mapping or {}).values()
            if isinstance(item, dict) and isinstance(item.get("code_version"), str)
        }
        if result.get("code_version"):
            revisions.add(result["code_version"])
        original_mode = result.get("generation_mode")
        metadata = {
            "analysis_task_id": task.id if task else None,
            "generation_mode": original_mode,
            "quality_status": result.get("quality_status"),
            "reason": result.get("reason"),
            "analysis_scope": result.get("analysis_scope"),
            "original_generation_mode": original_mode,
        }
        if version.version > 1:
            metadata = self._edited_metadata(metadata)
        return next(iter(revisions)) if len(revisions) == 1 else None, metadata

    @staticmethod
    def _edited_metadata(metadata: dict) -> dict:
        return {
            **metadata,
            "generation_mode": "edited",
            "quality_status": None,
            "reason": ("手工编辑。" + limits) if (limits := scope_warning(metadata.get("reason"))) else "手工编辑",
        }

    def serialize_diagram(self, diagram: Diagram, snapshot: DiagramVersion | None = None) -> dict:
        version = snapshot or self.db.get(DiagramVersion, (diagram.id, diagram.version)) or diagram
        mapping = self._snapshot_mapping(diagram, version)
        code_version, metadata = self._version_metadata(diagram, version, mapping)

        @cache
        def load_file(path):
            source = self.db.get(SourceSnapshot, (diagram.project_id, code_version, path))
            if source:
                return sha256_text(source.content), normalize_newlines(source.content)
            return None

        mapping = _verified_locations(
            version.mermaid_code, mapping, code_version, metadata.get("analysis_scope") or {}, load_file,
        )
        mapping = verified_mapping(version.mermaid_code, mapping, code_version)
        if code_version and mapping and metadata.get("generation_mode") == "business":
            # Historical diagrams keep the original text, index and version.
            # No fallback to a newer upload when the old snapshot is unavailable.
            def load_snapshot(item):
                if item.get("code_version") != code_version:
                    return None
                snapshot_file = load_file(item["file_path"])
                if snapshot_file and snapshot_file[0] == item.get("file_hash"):
                    return snapshot_file[1]
                return None

            mapping = reconcile_branches(version.mermaid_code, mapping, load_snapshot)
        return {
            "id": diagram.id,
            "project_id": diagram.project_id,
            "creator_id": diagram.creator_id,
            "title": version.title,
            "diagram_type": diagram.diagram_type,
            "prompt": diagram.prompt,
            "mermaid_code": version.mermaid_code,
            "node_mapping_json": mapping,
            "version": version.version,
            "is_outdated": diagram.is_outdated,
            "created_at": snapshot.saved_at if snapshot else diagram.created_at,
            "saved_at": version.saved_at if isinstance(version, DiagramVersion) else diagram.created_at,
            "code_version": code_version,
            "analysis_task_id": metadata.get("analysis_task_id"),
            "analysis_scope": metadata.get("analysis_scope"),
            "generation_mode": metadata.get("generation_mode"),
            "quality_status": metadata.get("quality_status"),
            "generation_reason": metadata.get("reason"),
            "original_generation_mode": metadata.get("original_generation_mode"),
        }

    def create_analysis(
        self,
        user_id: int,
        project_id: int,
        task_id: int,
        payload: AnalysisCreate,
        *,
        expected_source: dict | None = None,
        deadline: float | None = None,
    ) -> Diagram:
        check_deadline(deadline)
        task = self.db.get(AnalysisTask, task_id, populate_existing=True)
        if task is None:
            raise TaskStopped()
        if task.status == "pending" and deadline is None:
            # 保留服务层同步调用入口。后台调用在进入此方法前已经认领任务。
            set_stage(self.db, task_id, "analyzing", 10, "正在准备分析", from_status="pending")
            self.db.commit()
        elif task.status != "running":
            raise TaskStopped()
        project = self.db.get(Project, project_id)
        if project is None or (expected_source is not None and not same_source(project, expected_source)):
            raise ConflictException("原源码版本已变化，请重新提交分析")
        if not has_current_index(project):
            raise ConflictException("原源码索引不可用，请重新解析后提交分析")

        project_name = project.name
        source_revision = project.last_index_version
        upload_id = project.repository.upload_id if project.repository else None
        selected_symbol = (
            get_indexed_function(self.db, project, payload.function_id, payload.source_revision)
            if payload.function_id is not None else None
        )
        scope_paths = None
        if payload.parameters and "selectedPaths" in payload.parameters:
            raw_paths = payload.parameters.get("selectedPaths")
            if raw_paths is not None:
                scope_paths = list(raw_paths)
                if not scope_paths:
                    raise AppException("请至少选择一个已解析文件")

        if selected_symbol is not None:
            function_path = selected_symbol.file.relative_path
            if scope_paths is not None and function_path not in scope_paths:
                raise AppException("所选函数不在已选文件中")
            scope_paths = [function_path]

        source_files = (
            self.db.query(SourceFile)
            .filter(SourceFile.project_id == project_id)
            .order_by(SourceFile.relative_path.asc())
            .all()
        )
        if not source_files and expected_source is not None:
            raise ConflictException("原代码索引版本不可用，请重新解析后提交分析")
        known_paths = {source_file.relative_path for source_file in source_files}
        if scope_paths is not None and set(scope_paths) - known_paths:
            if expected_source is not None:
                raise ConflictException("生成准备期间源码或所选文件已变化，请重新选择文件后重试")
            raise AppException("所选文件不属于项目已解析文件")
        if scope_paths is not None:
            selected = set(scope_paths)
            source_files = [source_file for source_file in source_files if source_file.relative_path in selected]
        file_ids = [source_file.id for source_file in source_files]
        symbols = (
            self.db.query(Symbol)
            .filter(Symbol.project_id == project_id, Symbol.file_id.in_(file_ids))
            .order_by(Symbol.file_id.asc(), Symbol.start_line.asc(), Symbol.name.asc())
            .all()
            if file_ids
            else []
        )
        chunks = (
            self.db.query(CodeChunk)
            .filter(CodeChunk.project_id == project_id, CodeChunk.file_id.in_(file_ids))
            .order_by(CodeChunk.file_id.asc(), CodeChunk.start_line.asc())
            .all()
            if file_ids
            else []
        )
        scope = {
            "kind": "files" if scope_paths is not None else "project",
            "paths": [source_file.relative_path for source_file in source_files],
        }
        target = (payload.parameters or {}).get("selectedFunction")
        function_mask = ()
        selected_content = None
        if selected_symbol is not None or target:
            files_by_id = {item.id: item for item in source_files}
            if selected_symbol is None:
                path, _, name = target.rpartition("::")
                matches = [
                    symbol for symbol in symbols
                    if symbol.kind in ("function", "method") and name in (symbol.name, symbol.qualified_name)
                    and (not path or path == files_by_id[symbol.file_id].relative_path)
                ]
                if not matches:
                    raise AppException("所选源码中未找到该函数，请核对文件路径和函数限定名")
                if len(matches) > 1:
                    raise AppException("所选源码中有多个同名函数，请使用文件路径::函数限定名")
                symbol = matches[0]
            else:
                symbol = selected_symbol
            source_file = files_by_id[symbol.file_id]
            scope = {
                "kind": "function",
                "paths": [source_file.relative_path],
                "function": {"path": source_file.relative_path, "name": symbol.name,
                             "qualified_name": symbol.qualified_name or symbol.name},
            }
            if selected_symbol is not None:
                scope["function"].update(id=symbol.id, start_line=symbol.start_line, end_line=symbol.end_line)
            source_files = [source_file]
            symbols = [symbol]
            # Parse the same revision before narrowing the prompt. A Vue function
            # on its own has no script tag, and comments can span multiple lines.
            module = next((c for c in chunks if c.file_id == symbol.file_id and c.chunk_type == "module"), None)
            if source_file.language in {"vue", "typescript"}:
                from app.parsing.vue_parser import function_columns
                columns = module and function_columns(
                    module.content, source_file.relative_path, symbol.qualified_name or symbol.name,
                    symbol.start_line, symbol.end_line,
                )
                if not columns:
                    raise ConflictException("无法确认所选函数的源码边界，请重新解析")
                start_col, end_col = columns
                lines = module.content.split("\n")[symbol.start_line - 1:symbol.end_line]
                lines[-1] = lines[-1][:end_col]
                lines[0] = lines[0][start_col:]
                selected_content = "\n".join(lines)
            if payload.diagram_type == "flowchart" and module and symbol.start_line and symbol.end_line:
                first = symbol.start_line - 1
                rows = executable_lines(source_file.language, module.content, source_file.relative_path)[first:symbol.end_line]
                if selected_content is not None:
                    # Parse in the original module, even for methods which are not
                    # valid standalone statements. Byte masks use UTF-8 offsets.
                    original = module.content.split("\n")
                    rows[-1] = rows[-1][:len(original[symbol.end_line - 1][:end_col].encode())]
                    rows[0] = rows[0][len(original[first][:start_col].encode()):]
                function_mask = (b"",) * first + tuple(rows)
            chunks = [
                chunk for chunk in chunks if chunk.file_id == symbol.file_id
                and chunk.chunk_type == symbol.kind
                and chunk.start_line == symbol.start_line and chunk.end_line == symbol.end_line
                and chunk.symbol_name == (symbol.qualified_name or symbol.name)
            ]
        metadata = {"analysis_scope": scope, "code_version": source_revision if source_files else None}
        snapshot = AnalysisContextSnapshot(
            function_mask=function_mask,
            source_files=tuple(
                SourceFileContext(
                    id=item.id,
                    relative_path=item.relative_path,
                    language=item.language,
                    line_count=item.line_count,
                    file_hash=item.file_hash,
                    line_endings=(item.control_flow or {}).get("line_endings"),
                )
                for item in source_files
            ),
            symbols=tuple(
                SymbolContext(
                    id=item.id,
                    file_id=item.file_id,
                    name=item.name,
                    kind=item.kind,
                    qualified_name=item.qualified_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    signature=item.signature,
                )
                for item in symbols
            ),
            chunks=tuple(
                CodeChunkContext(
                    id=item.id,
                    file_id=item.file_id,
                    chunk_type=item.chunk_type,
                    symbol_name=item.symbol_name,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    content=selected_content if selected_content is not None else item.content,
                )
                for item in chunks
            ),
            code_version=source_revision,
            calls=tuple(self.db.execute(select(
                Dependency.source_file_id, Dependency.source_symbol_id,
                Dependency.target_file_id, Dependency.target_symbol_id, Dependency.call_sites,
            ).where(Dependency.project_id == project_id,
                    Dependency.relation_type.in_(("calls", "unknown_call")),
                    Dependency.source_file_id.in_(file_ids)))) if payload.diagram_type == "flowchart" else (),
        )
        self.db.rollback()
        check_deadline(deadline)
        if not update_task(self.db, task_id, ("running",), progress=20, message="正在分析已索引的源码",
                           result_json=metadata):
            raise TaskStopped()
        check_deadline(deadline)
        self.db.commit()

        orchestrator = AgentOrchestrator()
        result = orchestrator.run_analysis(
            project_name,
            payload.prompt,
            payload.diagram_type,
            scope_paths=scope_paths,
            snapshot=snapshot,
        )
        validation = validate_mermaid(result.mermaid_code, expected_type=payload.diagram_type)
        if not validation.valid:
            raise AppException("Mermaid校验失败: " + "; ".join(validation.errors))

        with sqlite_lock_budget(self.db, deadline=deadline):
            set_stage(self.db, task_id, "saving", 80, "正在保存图表", deadline=deadline)
            self.db.commit()

        with sqlite_lock_budget(self.db, deadline=deadline):
            # The first write in this short transaction is a conditional source guard.
            # SQLite serializes this write with a concurrent upload replacement; the
            # diagram and task outcome are committed in the same transaction.
            source_matches = True
            if upload_id is not None or expected_source is not None:
                source_matches = exists(
                    select(Repository.id).where(
                        Repository.project_id == project_id,
                        Repository.upload_id == upload_id,
                        Repository.id == expected_source["repository_id"] if expected_source else True,
                    )
                )
            guard = self.db.execute(
                update(Project)
                .where(
                    Project.id == project_id,
                    Project.status == "ready",
                    Project.last_index_version == source_revision,
                    source_matches,
                )
                .values(status="ready")
            )
            check_deadline(deadline)
            if guard.rowcount != 1:
                self.db.rollback()
                raise ConflictException("生成期间源码已变化，本次结果未发布，请重新提交分析")
            task = self.db.get(AnalysisTask, task_id, populate_existing=True)
            if task is None or task.status != "running":
                raise TaskStopped()

            diagram = Diagram(
                project_id=project_id,
                creator_id=user_id,
                title=payload.title or payload.prompt[:40],
                diagram_type=payload.diagram_type,
                prompt=payload.prompt,
                mermaid_code=result.mermaid_code,
                node_mapping_json=result.node_mapping,
                version=1,
                is_outdated=False,
            )
            # SQLite without AUTOINCREMENT can reuse a deleted high rowid. Keep
            # previously issued result URLs distinct while their tasks exist.
            if self.db.get_bind().dialect.name == "sqlite":
                removed = self.db.scalar(select(func.max(
                    AnalysisTask.result_json["deleted_diagram_id"].as_integer()
                )).where(AnalysisTask.task_type == "diagram"))
                if removed:
                    diagram.id = max(removed, self.db.scalar(select(func.max(Diagram.id))) or 0) + 1
            self.db.add(diagram)
            self.db.flush()
            for item in result.agent_logs:
                self._record_agent_run(task_id, item)
            self.db.flush()
            outcome = {
                **metadata,
                "diagram_id": diagram.id,
                "diagram_version": 1,
                "generation_mode": result.generation_mode,
                "reason": result.reason,
                "quality_status": result.quality_status,
            }
            self.db.add(DiagramVersion(
                diagram_id=diagram.id,
                version=1,
                title=diagram.title,
                mermaid_code=diagram.mermaid_code,
                node_mapping_json=diagram.node_mapping_json,
                code_version=metadata["code_version"],
                generation_json={
                    "analysis_task_id": task_id,
                    "analysis_scope": scope,
                    "generation_mode": result.generation_mode,
                    "original_generation_mode": result.generation_mode,
                    "quality_status": result.quality_status,
                    "reason": result.reason,
                },
                saved_at=diagram.created_at,
            ))
            self.db.flush()
            finish_success(self.db, task_id, "图表生成成功", outcome, deadline=deadline)
            self.db.commit()
        self.db.refresh(diagram)
        return diagram
    
    def _record_agent_run(self, task_id: int, item: dict) -> None:
        """兼容 agent 日志格式，并转换成 agent_runs 表字段。"""
        error = item.get("errors") or item.get("error_message")
        duration_sec = item.get("duration_sec")
        latency_ms = item.get("latency_ms")

        if latency_ms is None and duration_sec is not None:
            try:
                latency_ms = int(float(duration_sec) * 1000)
            except (TypeError, ValueError):
                latency_ms = 0

        self.db.add(
            AgentRun(
                task_id=task_id,
                agent_name=(item.get("agent_name") or "UnknownAgent")[:64],
                input_summary=item.get("input_summary"),
                output_summary=item.get("output_summary"),
                model_name=item.get("model_name"),
                prompt_tokens=item.get("prompt_tokens") or 0,
                completion_tokens=item.get("completion_tokens") or 0,
                usage_collected=item.get("usage_collected") is True,
                latency_ms=latency_ms or 0,
                status="failed" if error else item.get("status", "success"),
                error_message=error,
            )
        )

    @staticmethod
    def _check_base_version(diagram: Diagram, base_version: int | None) -> None:
        if base_version is not None and diagram.version != base_version:
            raise ConflictException("图表已有更新版本，请重新加载后再保存")

    def _edited_mapping(self, diagram: Diagram, code: str) -> dict | None:
        result = validate_mermaid(code, expected_type=diagram.diagram_type)
        if not result.valid:
            raise BadRequestException("Mermaid语法错误: " + "; ".join(result.errors))
        retained = retain_evidence(diagram.mermaid_code, code, self.serialize_diagram(diagram)["node_mapping_json"])
        file_ids = {loc["file_id"] for item in retained.values() for loc in source_locations(item)
                    if loc.get("file_id") is not None}
        indexed = self.db.execute(
            select(SourceFile.id, SourceFile.relative_path, SourceFile.file_hash)
            .where(SourceFile.project_id == diagram.project_id, SourceFile.id.in_(file_ids))
        ).all() if file_ids else []
        files = {file_id: (path, digest) for file_id, path, digest in indexed}
        for node_id, item in list(retained.items()):
            if item.get("unresolved"):
                continue
            live = [
                loc for loc in source_locations(item)
                if loc.get("file_hash") and loc.get("code_version")
                and files.get(loc.get("file_id")) == (loc["file_path"], loc["file_hash"])
            ]
            if not live:
                del retained[node_id]
            elif "source_locations" in item:
                retained[node_id] = pack_locations(live)
        for item in retained.values():
            if "calls_from" in item:
                item["calls_from"] = {k: v for k, v in item["calls_from"].items() if k in retained}
            if "structure_from" in item:
                item["structure_from"] = [start for start in item["structure_from"] if start in retained]
        return retained or None

    def preview_mapping(self, user: User, diagram_id: int, base_version: int, code: str) -> dict | None:
        diagram = self.get_diagram(user, diagram_id)
        self._check_base_version(diagram, base_version)
        return self._edited_mapping(diagram, code)

    def update_diagram(self, user: User, diagram_id: int, payload: DiagramUpdate) -> Diagram:
        diagram = self.get_diagram(user, diagram_id)
        self._check_base_version(diagram, payload.base_version)
        previous_version = diagram.version
        code = payload.mermaid_code if payload.mermaid_code is not None else diagram.mermaid_code
        title = payload.title if payload.title is not None else diagram.title
        if (code, title) == (diagram.mermaid_code, diagram.title):
            return diagram

        previous = self.db.get(DiagramVersion, (diagram_id, previous_version))
        old_mapping = self._snapshot_mapping(diagram, previous or diagram)
        code_version, metadata = self._version_metadata(diagram, previous or diagram, old_mapping)
        mapping = self._edited_mapping(diagram, code) if code != diagram.mermaid_code else old_mapping

        next_version = previous_version + 1
        changed = self.db.execute(
            update(Diagram)
            .where(Diagram.id == diagram_id, Diagram.version == previous_version)
            .values(mermaid_code=code, title=title, node_mapping_json=mapping, version=next_version)
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            self.db.rollback()
            raise ConflictException("图表已有更新版本，请重新加载后再保存")

        # 已迁移图表已有此快照。兼容通过旧调用方直接插入的当前记录。
        if previous is None:
            self.db.add(DiagramVersion(
                diagram_id=diagram_id, version=previous_version, title=diagram.title,
                mermaid_code=diagram.mermaid_code, node_mapping_json=diagram.node_mapping_json,
                code_version=code_version, generation_json=metadata, saved_at=diagram.created_at,
            ))
        self.db.add(DiagramVersion(
            diagram_id=diagram_id, version=next_version, title=title,
            mermaid_code=code, node_mapping_json=mapping,
            code_version=code_version,
            generation_json=self._edited_metadata(metadata) if code != diagram.mermaid_code else metadata,
        ))
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(diagram)
        return diagram

    def share(self, user: User, diagram_id: int, expire_hours: int) -> tuple[Diagram, str]:
        diagram = self.get_diagram(user, diagram_id)
        token = token_urlsafe(32)
        diagram.share_token = token
        diagram.share_expires_at = datetime.now(timezone.utc) + timedelta(hours=expire_hours)
        self.db.commit()
        self.db.refresh(diagram)
        return diagram, token


    def remove(self, user, diagram_id, project_id, base_version):
        diagram = self.get_diagram(user, diagram_id)
        pid = diagram.project_id
        if project_id is not None and pid != project_id:
            raise NotFoundException("项目中没有该图表")
        self._check_base_version(diagram, base_version)
        changed = self.db.query(Diagram).filter(
            Diagram.id == diagram_id, Diagram.project_id == pid,
            Diagram.version == diagram.version, Diagram.created_at == diagram.created_at
        ).delete(synchronize_session=False)
        if not changed:
            self.db.rollback()
            raise ConflictException("图表已变化，请刷新列表")
        self.db.query(DiagramVersion).filter(DiagramVersion.diagram_id == diagram_id).delete()
        for task in self.db.scalars(select(AnalysisTask).where(
            AnalysisTask.project_id == pid, AnalysisTask.task_type == "diagram"
        )):
            result = task.result_json or {}
            if result.get("diagram_id") == diagram_id:
                task.result_json = dict(result, diagram_id=None, deleted_diagram_id=diagram_id)
        self.db.commit()
