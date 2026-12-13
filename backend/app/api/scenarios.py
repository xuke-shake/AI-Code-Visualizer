"""Project-scoped test scenarios. Source and exit statements come from the index."""

import io
import json
from pathlib import Path
from datetime import datetime, timezone
from typing import Annotated, Literal
from zipfile import ZipFile

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.agents.scenario_checks import boundary, condition, issue
from app.agents.scenario_generator import LOGIN, ScenarioFields, function_paths, generate, logic_hash
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import BadRequestException, ConflictException, NotFoundException
from app.core.responses import request_trace_id, success
from app.models import CodeChunk, Project, Scenario, SourceFile, Symbol, User
from app.services.index_service import has_current_index
from app.services.project_service import ProjectService
from app.tools.hash_utils import sha256_text

router = APIRouter(tags=["scenarios"])
DB = Annotated[Session, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
BASE = "/projects/{project_id}/scenarios"


class GenerateRequest(BaseModel):
    function_id: int
    version: str
    mode: Literal["ai", "example", "rules", "assisted"] = "ai"


class EditRequest(BaseModel):
    revision: int
    fields: ScenarioFields
    confirm: bool = False
    reviewed: bool = False


class DefectRequest(BaseModel):
    revision: int
    action: Literal["report", "fixed", "passed", "failed"]
    result: str = Field(default="", max_length=2000)
    version: str = Field(default="", max_length=256)


@router.get("/scenarios/business-example.zip")
def business_example():
    file = Path(__file__).resolve().parents[3] / "examples/scenario-evaluation/source/business.py"
    if not file.is_file():
        raise NotFoundException("当前部署未包含业务示例文件")
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("business.py", file.read_bytes())
    return Response(stream.getvalue(), media_type="application/zip")


@router.get("/scenarios/login-example.zip")
def example():
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("auth.py", LOGIN + "\n")
    return Response(stream.getvalue(), media_type="application/zip")


@router.get("/projects/{project_id}/functions")
def functions(project_id: int, request: Request, db: DB, user: CurrentUser):
    project = ProjectService(db).get_owned(user, project_id)
    if not has_current_index(project):
        raise ConflictException("请先完成项目解析")
    rows = db.execute(
        select(Symbol, SourceFile.relative_path)
        .join(SourceFile, Symbol.file_id == SourceFile.id)
        .where(Symbol.project_id == project_id, Symbol.kind.in_(["function", "method"]))
        .order_by(SourceFile.relative_path, Symbol.start_line)
    )
    return success(
        [
            {
                "id": fn.id,
                "name": fn.qualified_name or fn.name,
                "file_path": file,
                "start_line": fn.start_line,
                "version": project.last_index_version,
            }
            for fn, file in rows
        ],
        trace_id=request_trace_id(request),
    )


def indexed_function(db: Session, project: Project, function_id: int) -> dict:
    if not has_current_index(project):
        raise ConflictException("源码尚未就绪，请完成解析后重试")
    fn = db.get(Symbol, function_id)
    if not fn or fn.project_id != project.id or fn.kind not in ("function", "method"):
        raise NotFoundException("函数已变化，请刷新并重新选择")
    name = fn.qualified_name or fn.name
    chunk = db.scalar(
        select(CodeChunk).filter_by(
            project_id=project.id,
            file_id=fn.file_id,
            symbol_name=name,
            chunk_type=fn.kind,
            start_line=fn.start_line,
            end_line=fn.end_line,
        )
    )
    if not chunk or not fn.start_line or not fn.end_line:
        raise ConflictException("函数源码不完整，请重新解析")
    return {
        "name": name,
        "file": fn.file.relative_path,
        "start": fn.start_line,
        "end": fn.end_line,
        "code": chunk.content,
        "hash": logic_hash(chunk.content),
        "version": project.last_index_version,
    }


def present(row: Scenario, stale: bool) -> dict:
    warning = issue(row.source, row.fields, LOGIN)
    return {
        "id": row.id,
        "revision": row.revision,
        "fields": row.fields,
        "source": row.source,
        "warning": warning,
        "canonical": condition(row.source) if row.source["mode"] != "example" else "",
        "confirmed": row.confirmed and not warning,
        "stale": stale,
        "defect": row.defect,
        "deleted": row.deleted,
    }


def commit(db: Session):
    try:
        db.commit()
    except (StaleDataError, IntegrityError) as exc:
        db.rollback()
        raise ConflictException("记录已变更，请刷新后重试") from exc


@router.get(BASE)
def list_scenarios(project_id: int, function_id: int, request: Request, db: DB, user: CurrentUser):
    project = ProjectService(db).get_owned(user, project_id)
    current = indexed_function(db, project, function_id)
    rows = db.scalars(
        select(Scenario)
        .where(
            Scenario.project_id == project_id,
            Scenario.source["file"].as_string() == current["file"],
            Scenario.source["name"].as_string() == current["name"],
        )
        .order_by(Scenario.id)
    )
    items = [present(row, row.source["hash"] != current["hash"]) for row in rows]
    settings = get_settings()
    return success(
        {
            "items": items,
            "ai_available": settings.llm_model_enabled,
            "example": current["code"] == LOGIN,
            "version": current["version"],
        },
        trace_id=request_trace_id(request),
    )


@router.post(BASE + "/generate")
def create_scenarios(
    project_id: int, payload: GenerateRequest, request: Request, db: DB, user: CurrentUser
):
    project = ProjectService(db).get_owned(user, project_id)
    source = indexed_function(db, project, payload.function_id)
    if payload.version != source["version"]:
        raise ConflictException("源码版本已改变，请刷新后重试")
    paths = function_paths(source["code"], source["start"])
    db.rollback()  # release the read transaction before the model call
    candidates = generate({**source, "paths": paths}, payload.mode)

    # Recheck the index and serialize concurrent merges before reading fingerprints.
    guard = db.execute(
        update(Project)
        .where(
            Project.id == project_id,
            Project.status == "ready",
            Project.last_index_version == payload.version,
        )
        .values(last_index_version=payload.version, updated_at=Project.updated_at)
    )
    if guard.rowcount != 1:
        raise ConflictException("生成期间源码发生变化，请刷新并重试")
    existing = set(db.scalars(select(Scenario.fingerprint).where(Scenario.project_id == project_id)))
    added = 0
    for case in candidates:
        path = paths[case.path]
        snapshot = {**source, **path, "mode": payload.mode, "suggestion": case.suggestion}
        last_step = path["steps"][-1] if path["steps"] else None
        evidence_start = path["steps"][0]["line"] if last_step else path["line"]
        if payload.mode == "example" and last_step:
            evidence_start = last_step["line"]
        # Keep the condition tied to actual predicates; a model cannot replace branch truth.
        description = case.condition if payload.mode == "example" else condition(path)[:1000]
        fields = ScenarioFields(
            title=case.title,
            condition=description,
            inputs=case.inputs,
            expected=case.suggestion,
            rule="",
            start=evidence_start,
            end=path["end_line"],
        )
        marker = boundary(snapshot, case.inputs)
        if marker is None:
            marker = "".join(case.boundary.split()).lower()
        snapshot["boundary"] = marker
        signature = [source["file"], source["name"], source["hash"], case.path, marker, payload.mode]
        # Preserve unverified candidates independently of verified examples on the same path.
        if issue(snapshot, fields.model_dump(), LOGIN):
            signature.extend([fields.inputs, case.condition])
        fingerprint = sha256_text(json.dumps(signature))
        if fingerprint in existing:
            continue
        existing.add(fingerprint)
        db.add(
            Scenario(
                project_id=project_id,
                source=snapshot,
                fields=fields.model_dump(),
                fingerprint=fingerprint,
            )
        )
        added += 1
    commit(db)
    return success(
        {"added": added, "duplicates": len(candidates) - added}, trace_id=request_trace_id(request)
    )


def find_record(db: Session, user: User, project_id: int, scenario_id: int, revision: int) -> Scenario:
    ProjectService(db).get_owned(user, project_id)
    row = db.get(Scenario, scenario_id)
    if not row or row.project_id != project_id:
        raise NotFoundException("场景不存在")
    if row.revision != revision:
        raise ConflictException("场景已被其他页面修改，请刷新后重试")
    return row


@router.patch(BASE + "/{scenario_id}")
def edit(
    project_id: int, scenario_id: int, payload: EditRequest, request: Request, db: DB, user: CurrentUser
):
    row = find_record(db, user, project_id, scenario_id, payload.revision)
    source = row.source
    fields = payload.fields
    if row.deleted:
        raise ConflictException("该场景已删除")
    if not source["start"] <= fields.start <= fields.end <= source["end"]:
        raise BadRequestException("请按顺序填写函数范围内的行号")
    values = fields.model_dump()
    if any(row.fields[k] != values[k] for k in values if k != "title"):
        row.confirmed = False
    if payload.confirm:
        project = db.get(Project, project_id)
        if not has_current_index(project):
            raise ConflictException("请完成源码解析后确认")
        matches = db.scalars(
            select(CodeChunk.content)
            .join(SourceFile)
            .where(
                CodeChunk.project_id == project_id,
                SourceFile.relative_path == source["file"],
                CodeChunk.symbol_name == source["name"],
            )
        ).all()
        if len(matches) != 1 or logic_hash(matches[0]) != source["hash"]:
            raise ConflictException("旧场景无法确认，请重新生成")
        if not payload.reviewed or not fields.expected:
            raise BadRequestException("请填写业务预期并勾选核对声明")
        warning = issue(source, values, LOGIN)
        if warning:
            raise BadRequestException(warning)
        row.confirmed = True
    row.fields = values
    commit(db)
    return success({"id": row.id}, trace_id=request_trace_id(request))


@router.delete(BASE + "/{scenario_id}")
def remove(
    project_id: int, scenario_id: int, revision: int, request: Request, db: DB, user: CurrentUser
):
    row = find_record(db, user, project_id, scenario_id, revision)
    if row.defect:
        row.deleted = True
        row.fingerprint = sha256_text(f"archived:{row.id}")
    else:
        db.delete(row)
    commit(db)
    return success({"deleted": True}, trace_id=request_trace_id(request))


@router.post(BASE + "/{scenario_id}/defect")
def defect_action(
    project_id: int,
    scenario_id: int,
    payload: DefectRequest,
    request: Request,
    db: DB,
    user: CurrentUser,
):
    row = find_record(db, user, project_id, scenario_id, payload.revision)
    defect = dict(row.defect or {})
    status = defect.get("status")
    result = payload.result.strip()
    if payload.action == "report" and not status and row.confirmed and not row.deleted and result:
        defect = {"status": "待修复", "description": result, "original": row.fields, "retests": []}
    elif payload.action == "fixed" and status == "待修复":
        defect["status"] = "待复验"
    elif (
        payload.action in ("passed", "failed")
        and status == "待复验"
        and result
        and payload.version.strip()
    ):
        passed = payload.action == "passed"
        defect["status"] = "已关闭" if passed else "待修复"
        defect["retests"] = [
            *defect["retests"],
            {
                "version": payload.version.strip(),
                "result": result,
                "passed": passed,
                "time": datetime.now(timezone.utc).isoformat(),
            },
        ]
    else:
        raise BadRequestException("请检查缺陷状态、复验版本和实际结果")
    row.defect = defect
    commit(db)
    return success({"id": row.id}, trace_id=request_trace_id(request))
