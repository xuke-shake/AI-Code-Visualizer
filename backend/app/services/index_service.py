import logging
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from time import sleep

from sqlalchemy import exists, func, select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.models.repository import Repository
from app.parsing import (
    INDEXED_LANGUAGES, FileAnalysisError, dependency_cache, extract_file_dependencies, index_source_file,
    parse_project, prepare_parse, script_symbols,
)
from app.parsing.dependency_analyzer import refresh_dependencies
from app.parsing.source_lines import split_source_lines
from app.parsing.file_scanner import scan_zip_inventory
from app.parsing.tree_parser import parse_source
from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.diagram import Diagram
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.services.git_service import GitImportError, GitService
from app.services.upload_service import UploadService
from app.services.scenario_owners import invalidate_changed_owners
from app.services.source_service import archive_legacy_index, save_index_sources
from app.services.task_source import INDEX_FORMAT_VERSION, indexed_source_matches, project_source, same_source
from app.tasks.common import TaskStopped, check_deadline, fail_task, finish_success, set_stage, sqlite_lock_budget

logger = logging.getLogger(__name__)



def new_index_revision(project: Project, inventory: dict, upload_id: int | None = None) -> str | None:
    payload = [(path, info["hash"]) for path, info in sorted(inventory.items())]
    # 128 bits of the inventory hash fit the existing 64-character column,
    # even with a 19-digit upload ID.
    digest = hashlib.sha256(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
    if project.source_type == "zip":
        upload_id = upload_id if upload_id is not None else (
            project.repository.upload_id if project.repository else None
        )
        if upload_id is None:
            return None
        return f"upload:{upload_id}:{INDEX_FORMAT_VERSION}:{digest}"
    return f"git:{INDEX_FORMAT_VERSION}:{digest}"


def has_current_index(project: Project) -> bool:
    return project.status == "ready" and indexed_source_matches(project)


def lock_current_index(db: Session, project: Project) -> bool:
    """Serialize a short evidence read/backfill with index publication and ZIP replacement."""
    if not has_current_index(project):
        return False
    source_matches = True
    if project.source_type == "zip":
        source_matches = exists(select(Repository.id).where(
            Repository.project_id == project.id, Repository.upload_id == project.repository.upload_id,
        ))
    guard = db.execute(
        update(Project)
        .where(Project.id == project.id, Project.status == "ready",
               Project.last_index_version == project.last_index_version, source_matches)
        .values(updated_at=Project.updated_at)
        .execution_options(synchronize_session=False)
    )
    return guard.rowcount == 1


@dataclass(frozen=True)
class IndexFailureSource:
    """失败收尾只能修改操作开始时捕获的来源及索引版本。"""

    source_type: str
    repository_id: int | None
    upload_id: int | None
    zip_object_key: str | None
    prior_revision: str | None
    expected_status: str

    @classmethod
    def capture(cls, project: Project, expected_status: str) -> "IndexFailureSource":
        repository = project.repository
        return cls(
            source_type=project.source_type,
            repository_id=repository.id if repository else None,
            upload_id=repository.upload_id if repository else None,
            zip_object_key=repository.zip_object_key if repository else None,
            prior_revision=project.last_index_version,
            expected_status=expected_status,
        )


class IndexService:
    """源码解析服务，接入 Tree-sitter 解析管线。"""

    def __init__(self, db: Session):
        self.db = db

    def _persist_failed(self, task_id: int, project_id: int, operation: str, exc: Exception | None = None,
                        message: str | None = None, mark_project_failed: bool = True,
                        *, failure_source: IndexFailureSource, diagnostics: list | None = None,
                        retained_old_index: bool | None = None, deadline: float | None = None) -> AnalysisTask | None:
        """回滚当前索引事务后，使用独立短事务持久化失败终态。"""

        if exc is not None:
            logger.exception("%s任务异常 project_id=%s task_id=%s", operation, project_id, task_id, exc_info=exc)
        self.db.rollback()
        if retained_old_index is None:
            current = self.db.get(Project, project_id)
            retained_old_index = bool(current and failure_source.prior_revision
                                      and current.last_index_version == failure_source.prior_revision
                                      and self.db.query(SourceFile).filter_by(project_id=project_id).first())
        changed = fail_task(
            self.db, task_id, "failed", message or f"{operation}失败，请稍后重试",
            result_json={
                "diagnostics": [dict(item) for item in diagnostics or []],
                "retained_old_index": retained_old_index,
                "retained_index_version": failure_source.prior_revision if retained_old_index else None,
            },
        )
        check_deadline(deadline)
        if not changed:
            return self.db.get(AnalysisTask, task_id)
        if mark_project_failed:
            source_matches = exists(
                select(Repository.id).where(
                    Repository.project_id == project_id,
                    Repository.id == failure_source.repository_id,
                    Repository.upload_id == failure_source.upload_id,
                    Repository.zip_object_key == failure_source.zip_object_key,
                )
            )
            if failure_source.repository_id is None:
                source_matches = ~exists(select(Repository.id).where(Repository.project_id == project_id))
            # 同源、同旧版本的新操作也有自己的状态，旧失败任务不能接管它。
            newer_operation = exists(
                select(AnalysisTask.id).where(
                    AnalysisTask.project_id == project_id,
                    AnalysisTask.id > task_id,
                    AnalysisTask.task_type.in_(("parse", "sync")),
                )
            )
            owner_matches = Project.active_parse_task_id == task_id if operation == "解析" else True
            self.db.execute(
                update(Project)
                .where(
                    Project.id == project_id,
                    owner_matches,
                    Project.source_type == failure_source.source_type,
                    source_matches,
                    Project.last_index_version == failure_source.prior_revision,
                    Project.status == failure_source.expected_status,
                    ~newer_operation if operation == "同步" else True,
                )
                .values(status="failed", active_parse_task_id=None)
                .execution_options(synchronize_session="fetch")
            )
        check_deadline(deadline)
        self.db.commit()
        return self.db.get(AnalysisTask, task_id)

    def parse_full(self, project: Project, task: AnalysisTask, *, deadline: float | None = None) -> AnalysisTask:
        task_id, project_id = task.id, project.id
        expected = task.source_json or project_source(project)
        # 第一笔写入同时核验任务仍可运行，并串行化项目状态的接管。
        set_stage(self.db, task_id, "parsing", 10, "正在准备解析", from_status="pending", deadline=deadline)
        self.db.refresh(project)
        failure_source = IndexFailureSource.capture(project, "parsing")
        newer_operation = self.db.scalar(select(AnalysisTask.id).where(
            AnalysisTask.project_id == project_id, AnalysisTask.id > task_id,
            AnalysisTask.task_type.in_(("parse", "sync")), AnalysisTask.status != "pending",
        ).limit(1))
        if (newer_operation is not None or not same_source(project, expected)
                or (project.active_parse_task_id is not None and project.active_parse_task_id > task_id)):
            fail_task(self.db, task_id, "failed", "解析任务的源码版本已变化或有更新的解析，请重新提交")
            check_deadline(deadline)
            self.db.commit()
            return task
        retained_old_index = bool(project.last_index_version and self.db.query(SourceFile).filter_by(project_id=project_id).first())
        project.status = "parsing"
        project.active_parse_task_id = task_id
        self.db.flush()
        check_deadline(deadline)
        self.db.commit()

        settings = get_settings()
        snapshot_path: Path | None = None
        legacy_copy: Path | None = None
        legacy_upload = None
        committed = False
        git_commit = None
        is_git = failure_source.source_type == "git"
        try:
            if deadline is not None and settings.task_demo_delay_seconds:
                sleep(settings.task_demo_delay_seconds)
            check_deadline(deadline)
            if is_git:
                git_service = GitService(settings)
                project_dir = git_service.project_path(project_id)
                if not project_dir.exists():
                    raise AppException("未找到克隆的 Git 仓库目录")
                git_commit = git_service.current_commit(project_id)
                if expected and expected.get("git_commit") and expected["git_commit"] != git_commit:
                    raise AppException("Git 源码版本已变化，请重新解析")
                snapshot_path = git_service.pack_snapshot(project_dir, project_id)
                if git_commit and git_commit != git_service.current_commit(project_id):
                    raise AppException("Git 源码在创建快照时发生变化，请重新解析")
                zip_path = snapshot_path
            else:
                repository = project.repository
                if repository and repository.upload and repository.upload.validation_status == "validated":
                    zip_path = settings.storage_path / repository.upload.object_key
                    if not zip_path.is_file():
                        raise AppException("ZIP 文件不存在")
                elif repository and repository.upload_id is None and repository.zip_object_key:
                    legacy_upload = UploadService(self.db).prepare_legacy_zip(project, repository)
                    legacy_copy = zip_path = settings.storage_path / legacy_upload.object_key
                else:
                    raise AppException("未找到上传的 ZIP 文件")

            self.db.rollback()
            prepared = prepare_parse(zip_path, checkpoint=partial(check_deadline, deadline) if deadline is not None else None)
            with sqlite_lock_budget(self.db, deadline=deadline):
                set_stage(self.db, task_id, "saving", 40, "正在保存源码索引", deadline=deadline)
                self.db.commit()
            with sqlite_lock_budget(self.db, deadline=deadline):
                guard = self.db.execute(
                    update(Project).where(
                        Project.id == project_id,
                        Project.status == "parsing",
                        Project.active_parse_task_id == task_id,
                        Project.source_type == failure_source.source_type,
                        Project.last_index_version == failure_source.prior_revision,
                        exists(select(Repository.id).where(
                            Repository.project_id == project_id,
                            Repository.id == failure_source.repository_id,
                            Repository.upload_id == failure_source.upload_id,
                            Repository.zip_object_key == failure_source.zip_object_key,
                        )),
                    ).values(status="parsing")
                )
                check_deadline(deadline)
                if guard.rowcount != 1:
                    return self._persist_failed(
                        task_id, project_id, "解析", message="解析期间源码已变化或有更新的解析，请重新提交",
                        mark_project_failed=False, failure_source=failure_source, deadline=deadline,
                    )
                task = self.db.get(AnalysisTask, task_id, populate_existing=True)
                if task is None or task.status != "running":
                    raise TaskStopped()
                if git_commit and git_commit != git_service.current_commit(project_id):
                    raise AppException("Git 源码版本已变化，请重新解析")

                indexed_upload_id = failure_source.upload_id
                if legacy_upload is not None:
                    upload = UploadService(self.db).bind_legacy_zip(project, prepared=legacy_upload)
                    if upload is None:
                        raise AppException("未找到上传的 ZIP 文件")
                    indexed_upload_id = upload.id

                existing = {sf.relative_path: sf for sf in self.db.query(SourceFile).filter_by(project_id=project_id)}
                old_hashes = {path: sf.file_hash for path, sf in existing.items()}
                old_contract_valid = self._has_current_chunk_contract(project, {}, existing)
                # 无变化的有效索引保留原有主键，已有图表映射仍可使用。
                archive_legacy_index(self.db, project, prepared_inventory=prepared.inventory)
                rebuild = self.db.begin_nested()
                self._clear_project_index(project_id)
                stats = parse_project(self.db, project_id, prepared)
                check_deadline(deadline)

                if any(d.get("status") in {"failed", "partial"} for d in stats.diagnostics):
                    return self._persist_failed(
                        task_id, project_id, "解析",
                        message="部分文件解析失败，旧索引已保留" if retained_old_index else "部分文件解析失败，尚未建立可用索引",
                        failure_source=failure_source, diagnostics=stats.diagnostics, retained_old_index=retained_old_index, deadline=deadline,
                    )
                if not any(info["language"] in INDEXED_LANGUAGES for info in stats.inventory.values()):
                    return self._persist_failed(
                        task_id, project_id, "解析", message="没有可分析的 Python、Vue 或 TypeScript 源码",
                        failure_source=failure_source, diagnostics=stats.diagnostics, retained_old_index=retained_old_index, deadline=deadline,
                    )

                unchanged = old_contract_valid and old_hashes == {path: info["hash"] for path, info in stats.inventory.items()}
                if unchanged:
                    rebuild.rollback()
                    refresh_dependencies(self.db, project_id, dependency_cache(existing.values(), stats.inventory))
                else:
                    rebuild.commit()
                    self._mark_all_diagrams_outdated(project_id)

                revision = failure_source.prior_revision if unchanged else new_index_revision(project, stats.inventory, indexed_upload_id)
                if git_commit and git_commit != git_service.current_commit(project_id):
                    raise AppException("Git 源码版本已变化，请重新解析")
                project.status = "ready"
                project.active_parse_task_id = None
                project.file_count = stats["source_files"]
                project.last_index_version = revision
                save_index_sources(self.db, project_id, revision, stats.inventory)
                if not unchanged:
                    invalidate_changed_owners(self.db, project_id, stats.inventory, revision)
                if is_git and project.repository:
                    project.repository.commit_hash = git_commit
                self.db.flush()
                summary = self._index_summary(project)
                script_note = "".join(
                    f"{label} 文件 {summary[key]} 个，"
                    for key, label in (("vue_files", "Vue"), ("typescript_files", "TypeScript")) if key in summary
                )
                finish_success(
                    self.db, task_id,
                    f"解析完成：文件 {stats['source_files']} 个，Python 文件 {stats['python_files']} 个，"
                    f"{script_note}符号 {stats['symbols']} 个，代码块 {stats['chunks']} 个，依赖 {stats['dependencies']} 条",
                    {**summary, "diagnostics": stats.diagnostics, "unchanged": unchanged, "code_version": revision},
                    deadline=deadline,
                )
                self.db.commit()
                committed = True
            return task
        except TaskStopped:
            raise
        except Exception as exc:
            check_deadline(deadline)
            return self._persist_failed(
                task_id, project_id, "解析", exc, message=getattr(exc, "message", None),
                failure_source=failure_source, retained_old_index=retained_old_index, deadline=deadline,
            )
        finally:
            self._cleanup_snapshot(snapshot_path, project_id)
            if legacy_copy is not None and not committed:
                legacy_copy.unlink(missing_ok=True)

    def sync_incremental(self, project: Project, task: AnalysisTask) -> AnalysisTask:
        task_id = task.id
        project_id = project.id
        failure_source = IndexFailureSource.capture(project, project.status)
        retained_old_index = bool(project.last_index_version and self.db.query(SourceFile).filter_by(project_id=project_id).first())
        diagnostics = []
        snapshot_path: Path | None = None
        indexed_upload_id: int | None = None
        git_commit = None
        try:
            set_stage(self.db, task_id, "parsing", 10, "正在对比文件差异", from_status="pending")
            # 扫描 Git/ZIP 前先持久化任务运行状态，避免异常回滚把待处理任务一并撤销。
            self.db.commit()

            settings = get_settings()
            if project.source_type == "git":
                git_service = GitService(settings)
                project_dir = git_service.project_path(project.id)
                if not project_dir.exists():
                    return self._persist_failed(task_id, project_id, "同步", message="未找到 Git 仓库目录，无法同步", failure_source=failure_source)
                try:
                    git_service.update_repository(project_dir)
                    git_commit = git_service.current_commit(project.id)
                    snapshot_path = git_service.pack_snapshot(project_dir, project.id)
                    zip_path = snapshot_path
                except GitImportError as exc:
                    return self._persist_failed(task_id, project_id, "同步", exc, "Git远端更新或快照生成失败", failure_source=failure_source)
            else:
                repository = project.repository
                if repository and repository.upload_id is None and repository.zip_object_key:
                    UploadService(self.db).bind_legacy_zip(project, repository)
                repository = project.repository
                if not repository or not repository.upload or repository.upload.validation_status != "validated":
                    return self._persist_failed(task_id, project_id, "同步", message="未找到上传的 ZIP 文件", failure_source=failure_source)
                indexed_upload_id = repository.upload_id
                zip_path = settings.storage_path / repository.upload.object_key
                if not zip_path.exists():
                    return self._persist_failed(task_id, project_id, "同步", message="ZIP 文件不存在", failure_source=failure_source)

            new_files = scan_zip_inventory(zip_path)
            diagnostics = list(getattr(new_files, "diagnostics", []))
            if diagnostics or not any(info["language"] in INDEXED_LANGUAGES for info in new_files.values()):
                return self._persist_failed(
                    task_id, project_id, "同步",
                    message="源码编码或扫描失败" if diagnostics else "没有可分析的 Python、Vue 或 TypeScript 源码",
                    failure_source=failure_source, diagnostics=diagnostics, retained_old_index=retained_old_index,
                )
            if indexed_upload_id is not None:
                source_matches = exists(
                    select(Repository.id).where(
                        Repository.project_id == project_id,
                        Repository.upload_id == indexed_upload_id,
                    )
                )
                guard = self.db.execute(
                    update(Project)
                    .where(Project.id == project_id, source_matches)
                    .values(status=Project.status)
                )
                if guard.rowcount != 1:
                    return self._persist_failed(
                        task_id,
                        project_id,
                        "同步",
                        message="同步期间源码已变化，请重新解析",
                        mark_project_failed=False,
                        failure_source=failure_source,
                    )
            existing = {
                sf.relative_path: sf
                for sf in self.db.query(SourceFile)
                .filter(SourceFile.project_id == project.id)
                .all()
            }
            new_paths = set(new_files.keys())
            old_paths = set(existing.keys())
            added = sorted(new_paths - old_paths)
            deleted = sorted(old_paths - new_paths)
            modified = sorted(
                p for p in (new_paths & old_paths)
                if new_files[p]["hash"] != existing[p].file_hash
            )
            unchanged = sorted(new_paths & old_paths - set(modified))

            # 来源守卫已串行化 ZIP 写入；刷新等待写锁期间可能变化的项目版本。
            self.db.refresh(project)
            if not self._has_current_chunk_contract(project, new_files, existing):
                return self._persist_failed(
                    task_id, project_id, "同步",
                    message="现有索引合同无效，请执行全量解析后使用；增量同步不能代替升级",
                    failure_source=failure_source,
                )
            total_changes = len(added) + len(modified) + len(deleted)
            if total_changes == 0:
                refresh_dependencies(self.db, project_id, dependency_cache(existing.values(), new_files))
                project.status = "ready"
                project.active_parse_task_id = None
                save_index_sources(self.db, project_id, project.last_index_version, new_files)
                if project.source_type == "git" and project.repository:
                    project.repository.commit_hash = git_commit
                self.db.flush()
                finish_success(self.db, task_id, "没有文件变化", {
                    "added": [], "modified": [], "deleted": [],
                    **self._index_summary(project), "unchanged": len(unchanged), "outdated_diagrams": 0,
                    "code_version": project.last_index_version,
                })
                self.db.commit()
                self.db.refresh(task)
                return task

            archive_legacy_index(self.db, project, prepared_inventory=new_files)
            affected_file_ids: set[int] = set()
            set_stage(self.db, task_id, "saving", 20, f"处理删除 ({len(deleted)} 个文件)")
            for path in deleted:
                sf = existing[path]
                affected_file_ids.add(sf.id)
                self._delete_file_data(sf.id)
                self.db.delete(sf)
            self.db.flush()

            processed = 0
            total_process = len(added) + len(modified)
            for path in added:
                processed += 1
                if processed % 5 == 0:
                    task.progress = 20 + int(processed / max(total_process, 1) * 40)
                    task.message = f"处理新增 ({processed}/{len(added)})"
                    self.db.flush()
                self._add_or_update_file(project.id, path, new_files[path], diagnostics=diagnostics)

            for path in modified:
                processed += 1
                if processed % 5 == 0:
                    task.progress = 20 + int(processed / max(total_process, 1) * 40)
                    task.message = f"处理修改 ({processed - len(added)}/{len(modified)})"
                    self.db.flush()
                sf = existing[path]
                affected_file_ids.add(sf.id)
                self._delete_file_data(sf.id)
                self._add_or_update_file(project.id, path, new_files[path], source_file=sf, diagnostics=diagnostics)

            self.db.flush()
            task.progress = 70
            task.message = "更新依赖关系"
            self.db.flush()
            self.db.query(Dependency).filter(Dependency.project_id == project.id).delete()
            self.db.flush()

            python_files = [
                sf for sf in self.db.query(SourceFile)
                .filter(SourceFile.project_id == project.id, SourceFile.language == "python")
                .all()
            ]
            known_files = dependency_cache(python_files, new_files)
            for i, sf in enumerate(python_files):
                if i % 5 == 0:
                    task.progress = 70 + int((i + 1) / max(len(python_files), 1) * 20)
                    task.message = f"更新依赖 ({i + 1}/{len(python_files)})"
                    self.db.flush()
                if sf.parse_status == "parsed":
                    extract_file_dependencies(self.db, sf, new_files[sf.relative_path]["content"], known_files)

            task.progress = 95
            task.message = "检查图表时效"
            self.db.flush()
            outdated_count = self._mark_all_diagrams_outdated(project.id)

            project.status = "ready"
            project.file_count = len(new_paths)
            project.last_index_version = new_index_revision(project, new_files, indexed_upload_id)
            save_index_sources(self.db, project_id, project.last_index_version, new_files)
            invalidate_changed_owners(self.db, project_id, new_files, project.last_index_version)
            project.active_parse_task_id = None
            if project.source_type == "git" and project.repository:
                project.repository.commit_hash = git_commit
            self.db.flush()
            finish_success(self.db, task_id, "增量同步完成", {
                **self._index_summary(project),
                "added": added,
                "modified": modified,
                "deleted": deleted,
                "unchanged": len(unchanged),
                "outdated_diagrams": outdated_count,
                "code_version": project.last_index_version,
            })
            self.db.commit()
            self.db.refresh(task)
            return task
        except Exception as exc:
            if isinstance(exc, FileAnalysisError):
                diagnostics.append(exc.diagnostic)
            return self._persist_failed(task_id, project_id, "同步", exc, failure_source=failure_source,
                                        diagnostics=diagnostics, retained_old_index=retained_old_index)
        finally:
            self._cleanup_snapshot(snapshot_path, project_id)

    # ── helpers ──
    def _index_summary(self, project: Project) -> dict:
        """按即将发布的索引行统计，调用点与聚合依赖使用各自的数量。"""
        file_counts = dict(self.db.execute(
            select(SourceFile.language, func.count()).where(SourceFile.project_id == project.id)
            .group_by(SourceFile.language)
        ).all())
        dependencies = call_sites = 0
        for sites in self.db.scalars(
            select(Dependency.call_sites).where(Dependency.project_id == project.id)
            .execution_options(yield_per=500)
        ):
            dependencies += 1
            call_sites += len(sites or [])
        return {
            "index_version": project.last_index_version,
            "source_files": sum(file_counts.values()),
            "python_files": file_counts.get("python", 0),
            **({"vue_files": file_counts["vue"]} if "vue" in file_counts else {}),
            **({"typescript_files": file_counts["typescript"]} if "typescript" in file_counts else {}),
            "symbols": self.db.scalar(select(func.count()).select_from(Symbol).where(Symbol.project_id == project.id)),
            "chunks": self.db.scalar(select(func.count()).select_from(CodeChunk).where(CodeChunk.project_id == project.id)),
            "dependencies": dependencies,
            "call_sites": call_sites,
        }

    def _has_current_chunk_contract(self, project: Project, inventory: dict, existing: dict) -> bool:
        """校验分析版本、文件控制流版本及完整模块和符号范围。"""
        if not indexed_source_matches(project, require_current_format=True):
            return False
        chunks = self.db.scalars(select(CodeChunk).where(CodeChunk.project_id == project.id)).all()
        symbols = self.db.scalars(select(Symbol).where(Symbol.project_id == project.id)).all()
        modules_by_file, contents_by_key, identities_by_file = {}, defaultdict(set), defaultdict(set)
        identity = lambda s: (s.name, s.kind, s.qualified_name, s.start_line, s.end_line)
        for chunk in chunks:
            if chunk.chunk_type == "module":
                modules_by_file.setdefault(chunk.file_id, chunk)
            key = (chunk.file_id, chunk.chunk_type, chunk.symbol_name, chunk.start_line, chunk.end_line)
            contents_by_key[key].add(chunk.content)
        for symbol in symbols:
            identities_by_file[symbol.file_id].add(identity(symbol))

        for path, source_file in existing.items():
            if source_file.language not in INDEXED_LANGUAGES:
                continue
            info = inventory.get(path)
            if source_file.parse_status not in {"parsed", "empty"}:
                return False
            if source_file.control_flow_error is not None:
                return False
            same_file = info is not None and info["hash"] == source_file.file_hash
            if source_file.parse_status == "empty":
                if (source_file.control_flow is not None or source_file.id in modules_by_file
                        or identities_by_file[source_file.id] or (same_file and info["content"].strip())):
                    return False
                continue
            if source_file.language == "python" and (
                not source_file.control_flow or source_file.control_flow.get("version") != source_file.file_hash
            ):
                return False
            module = modules_by_file.get(source_file.id)
            if module is None or module.start_line != 1 or module.end_line != source_file.line_count:
                return False
            # inventory 是原始输入；module 是 chunker 对原始行数组 LF join 后的存储。
            # 对已序列化模块用 split("\n") 还原，不能再次 splitlines 丢失尾空元素。
            lines = split_source_lines(info["content"]) if same_file else module.content.split("\n")
            if module.content != "\n".join(lines) or len(lines) != source_file.line_count:
                return False
            try:
                text = module.content + "\n"
                expected = (parse_source(text) if source_file.language == "python"
                            else script_symbols(source_file.language, path, text))
            except SyntaxError:
                return False
            if identities_by_file[source_file.id] != {identity(s) for s in expected}:
                return False
            for symbol in expected:
                key = (source_file.id, symbol.kind, symbol.qualified_name or symbol.name,
                       symbol.start_line, symbol.end_line)
                if "\n".join(lines[symbol.start_line - 1:symbol.end_line]) not in contents_by_key.get(key, ()):
                    return False
        return True

    def _clear_project_index(self, project_id: int) -> None:
        """清理某个项目的旧解析索引，供全量解析前使用。"""
        self.db.query(Dependency).filter(
            Dependency.project_id == project_id
        ).delete(synchronize_session="fetch")

        self.db.query(CodeChunk).filter(
            CodeChunk.project_id == project_id
        ).delete(synchronize_session="fetch")

        self.db.query(Symbol).filter(
            Symbol.project_id == project_id
        ).delete(synchronize_session="fetch")

        self.db.query(SourceFile).filter(
            SourceFile.project_id == project_id
        ).delete(synchronize_session="fetch")
        self.db.flush()
        
    def _delete_file_data(self, source_file_id: int) -> None:
        self.db.query(CodeChunk).filter(CodeChunk.file_id == source_file_id).delete()
        self.db.query(Symbol).filter(Symbol.file_id == source_file_id).delete()
        self.db.query(Dependency).filter(
            (Dependency.source_file_id == source_file_id) | (Dependency.target_file_id == source_file_id)
        ).delete()

    def _add_or_update_file(self, project_id: int, relative_path: str, info: dict,
                            source_file: SourceFile | None = None, diagnostics: list | None = None) -> SourceFile:
        sf = source_file or SourceFile(project_id=project_id, relative_path=relative_path)
        sf.project_id = project_id
        sf.relative_path = relative_path
        sf.language = info["language"]
        sf.file_hash = info["hash"]
        sf.size_bytes = info.get("size_bytes", len(info["content"].encode("utf-8")))
        sf.line_count = info["line_count"] if "line_count" in info else len(split_source_lines(info["content"]))
        sf.parse_status = "scanned"
        if source_file is None:
            self.db.add(sf)
        self.db.flush()

        if info["language"] not in INDEXED_LANGUAGES:
            sf.parse_status = "skipped"
            sf.control_flow = None
            sf.control_flow_error = None
            return sf

        index_source_file(self.db, sf, info["content"])
        self.db.flush()
        return sf

    def _mark_all_diagrams_outdated(self, project_id: int) -> int:
        diagrams = self.db.query(Diagram).filter(Diagram.project_id == project_id).all()
        count = 0
        for diagram in diagrams:
            if not diagram.is_outdated:
                diagram.is_outdated = True
                count += 1
        self.db.flush()
        return count

    def _mark_outdated_diagrams(self, project_id: int, affected_file_ids: set[int]) -> int:
        if not affected_file_ids:
            return 0

        diagrams = self.db.query(Diagram).filter(Diagram.project_id == project_id).all()
        count = 0
        for d in diagrams:
            if d.node_mapping_json and self._json_refers_to(d.node_mapping_json, affected_file_ids):
                d.is_outdated = True
                count += 1

        self.db.flush()
        return count

    @staticmethod
    def _cleanup_snapshot(snapshot_path: Path | None, project_id: int) -> None:
        if snapshot_path is None:
            return
        settings = get_settings()
        storage_root = settings.storage_path.resolve()
        expected_parent = (storage_root / "snapshots" / str(project_id)).resolve()
        try:
            resolved = snapshot_path.resolve(strict=False)
            if resolved.parent != expected_parent or resolved.name in {"", ".", ".."}:
                return
            if not resolved.name.startswith("snapshot-") or resolved.suffix.lower() != ".zip":
                return
            resolved.unlink(missing_ok=True)
        except (OSError, ValueError):
            logger.warning("清理 Git 临时快照失败 path=%s", snapshot_path, exc_info=True)

    @staticmethod
    def _json_refers_to(data, target_ids: set[int]) -> bool:
        if isinstance(data, dict):
            fid = data.get("file_id")
            if fid is not None and fid in target_ids:
                return True
            return any(IndexService._json_refers_to(v, target_ids) for v in data.values())
        if isinstance(data, list):
            return any(IndexService._json_refers_to(v, target_ids) for v in data)
        return False
