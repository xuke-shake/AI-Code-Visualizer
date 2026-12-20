
"""记录任务提交时的来源，并确认中断解析留下的索引是否仍可用。"""
import re

from sqlalchemy import select

from app.models.analysis_task import AnalysisTask
from app.models.project import Project
from app.models.source_file import SourceFile
from app.core.config import get_settings
from app.services.git_service import GitService


INDEX_FORMAT_VERSION = "v5"


def project_source(project: Project) -> dict:
    repository = project.repository
    return {
        "type": project.source_type,
        "repository_id": repository.id if repository else None,
        "upload_id": repository.upload_id if repository else None,
        "zip_object_key": repository.zip_object_key if repository else None,
        "index_version": project.last_index_version,
    }


def capture_parse_source(project: Project) -> dict:
    source = project_source(project)
    if project.source_type == "git":
        source["git_commit"] = GitService().current_commit(project.id)
    return source


def same_source(project: Project, expected: dict) -> bool:
    if any(expected.get(key) != value for key, value in project_source(project).items()):
        return False
    commit = expected.get("git_commit")
    return not commit or GitService().current_commit(project.id) == commit


def indexed_source_matches(project: Project, *, require_current_format: bool = False) -> bool:
    revision = project.last_index_version
    if not revision:
        return False
    if project.source_type == "zip":
        upload_id = project.repository.upload_id if project.repository else None
        if upload_id is None:
            return False
        prefix = f"upload:{upload_id}:"
    else:
        prefix = "git:"
    version = INDEX_FORMAT_VERSION if require_current_format else r"v[345]"
    return re.fullmatch(prefix + version + r":[0-9a-f]{32}", revision) is not None


def usable_parse_source(project: Project, source: dict) -> bool:
    if source.get("type") == "git":
        return bool(source.get("repository_id") and source.get("git_commit"))
    repository = project.repository
    upload = repository.upload if repository else None
    return bool(source.get("upload_id") and upload and upload.validation_status == "validated"
                and (get_settings().storage_path / upload.object_key).is_file())


def recover_parse_project(db, project: Project, task: AnalysisTask | None, *, on_startup: bool = False) -> None:
    if project.status != "parsing":
        return
    if not on_startup and (task is None or project.active_parse_task_id != task.id):
        return
    expected = task.source_json if task else None
    if not on_startup and expected and any(
        expected.get(key) != value for key, value in project_source(project).items()
    ):
        return

    latest_success = db.scalar(
        select(AnalysisTask)
        .where(AnalysisTask.project_id == project.id, AnalysisTask.status == "success",
               AnalysisTask.task_type.in_(("parse", "sync")))
        .order_by(AnalysisTask.id.desc()).limit(1)
    )
    latest_version = (latest_success.result_json or {}).get("code_version") if latest_success else None
    has_files = db.scalar(select(SourceFile.id).where(SourceFile.project_id == project.id).limit(1)) is not None
    ready = (has_files and indexed_source_matches(project) and latest_success
             and latest_version in (None, project.last_index_version))
    if ready and project.source_type == "git":
        commit = project.repository.commit_hash if project.repository else None
        ready = bool(commit and commit == GitService().current_commit(project.id))
    project.status = "ready" if ready else "failed"
    project.active_parse_task_id = None
