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

from app.agents.scenario_checks import accessor_role, binding_kind, boundary, condition, issue, path_issue, review_requirement, saved_generator_kind, valid_expectation
from app.agents.scenario_decorators import CALL_UNKNOWN, OWNER_UNKNOWN, decorator_review, invocation_path
from app.agents.scenario_exceptions import exception_bindings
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
    clear_expected: bool = False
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
    bindings = {}
    module = None
    if fn.kind == "method" or "raise" in chunk.content or "@" in chunk.content:
        module = db.scalar(select(CodeChunk.content).filter_by(
            project_id=project.id, file_id=fn.file_id, chunk_type="module",
        ))
    if "raise" in chunk.content:
        bindings = exception_bindings(chunk.content, module)
    is_method = fn.kind == "method"
    proof = decorator_review(chunk.content, fn.start_line, is_method, module, name, fn.file.relative_path)
    return {
        **proof,
        "binding": "unknown" if proof.get("descriptor_proved", proof.get("decorator_proved")) is False
                   else binding_kind(chunk.content, is_method),
        "exception_bindings": bindings,
        "symbol_id": fn.id,
        "accessor": accessor_role(chunk.content),
        "name": name,
        "file": fn.file.relative_path,
        "start": fn.start_line,
        "end": fn.end_line,
        "code": chunk.content,
        "hash": logic_hash(chunk.content),
        "version": project.last_index_version,
    }


def named_functions(db, project, source):
    ids = db.scalars(select(Symbol.id).join(SourceFile).where(
        Symbol.project_id == project.id, SourceFile.relative_path == source["file"],
        Symbol.kind.in_(["function", "method"]),
        (Symbol.qualified_name == source["name"]) |
        (Symbol.qualified_name.is_(None) & (Symbol.name == source["name"])),
    ))
    return [indexed_function(db, project, fn_id) for fn_id in ids]


def locate(source, functions):
    role = source["accessor"] if "accessor" in source else accessor_role(source["code"])
    choices = [f for f in functions if f["accessor"] == role]
    if choices and choices[0]["version"] == source["version"]:
        choices = [f for f in choices if (f["start"], f["end"]) == (source["start"], source["end"])
                   and (f["symbol_id"] == source.get("symbol_id") or f["hash"] == source["hash"])]
    if len(choices) > 1:
        exact = [f for f in choices if f["hash"] == source["hash"]]
        if len(exact) == 1:
            return exact[0]
        raise ConflictException("同名函数的历史依据无法唯一匹配，请重新定位函数")
    return choices[0] if choices else None


def review_source(source, match):
    same_version = match and source["version"] == match["version"]
    if same_version and "exception_bindings" not in source:
        source = {**source, "exception_bindings": match["exception_bindings"]}
    if "." in source["name"] and "owner_key" not in source:
        if same_version and source["code"] == match["code"] and source["start"] == match["start"]:
            keys = ("owner_key", "owner_decorators", "owner_warning", "decorators", "decorator_proved", "descriptor_proved")
            source = {**source, **{k: match[k] for k in keys if k in match}}
        else:
            source = {**source, "owner_warning": OWNER_UNKNOWN, "decorator_proved": False}
    if "decorator_proved" not in source and "@" in source["code"]:
        proof = ({k: match[k] for k in ("decorators", "decorator_proved") if k in match}
                 if same_version else decorator_review(source["code"], source["start"]))
        source = {**source, **proof}
    return source


def same_logic(source, match):
    snapshot = review_source(source, match)
    return (match is not None and not source.get("owner_superseded")
            and snapshot.get("owner_key") == match.get("owner_key") and source["hash"] == match["hash"]
            and snapshot.get("exception_bindings", {}) == match["exception_bindings"]
            and snapshot.get("decorator_proved") == match.get("decorator_proved"))


def require_current(db, project_id, source):
    project = db.get(Project, project_id)
    if not has_current_index(project):
        raise ConflictException("请完成源码解析后确认")
    match = locate(source, named_functions(db, project, source))
    if not same_logic(source, match):
        raise ConflictException("旧场景无法确认，请重新生成")
    return review_source(source, match)


def legacy_expectation(source, text):
    return (bool(text) and not valid_expectation(text)
            and source.get("manual_expected_hash") != sha256_text(text))


def present(row: Scenario, match: dict) -> dict:
    source = review_source(row.source, match)
    stale = not same_logic(source, match)
    fields = row.fields
    owner_changed = bool(source.get("owner_superseded") or
                         (match and source.get("owner_key") != match.get("owner_key")))
    if owner_changed:
        source = {**source, "owner_warning": "所属类调用依据已变化，请重新生成并核对", "decorator_proved": False}
    if source.get("decorator_proved") is False:
        path = invocation_path(source)
        if source["behavior"] != CALL_UNKNOWN:
            # Preserve the old body-based review separately from the actual invocation.
            source = {**source, "body_record": {"behavior": source["behavior"], "steps": source["steps"],
                                                "fields": row.fields}}
            fields = {**fields, "title": CALL_UNKNOWN, "condition": condition(path),
                      "start": path["line"], "end": path["end_line"]}
        source = {**source, **path}
    kind = saved_generator_kind(source)
    if kind:
        source = {**source, "generator_kind": kind, "call_behavior": f"调用得到{kind}对象，迭代结果待分析"}
    warning = issue(source, row.fields, LOGIN)
    review = review_requirement(source, fields)
    if source["mode"] in ("ai", "assisted"):
        source = {**source, "suggestion_status": "provided" if valid_expectation(source.get("suggestion", "")) else "unavailable"}
    if source.get("implicit"):
        source = {**source, "end_line": source["end"]}
    if legacy_expectation(source, fields["expected"]):
        source = {**source, "previous_expected": fields["expected"]}
        fields = {**fields, "expected": ""}
    return {
        "id": row.id,
        "revision": row.revision,
        "fields": fields,
        "source": source,
        "warning": warning,
        "dedup_notice": ("无法判定边界等价性，按原输入保留" if source["mode"] != "example"
                         and boundary(source, row.fields["inputs"]) is None else ""),
        "canonical": condition(source) if row.source["mode"] != "example" else "",
        "confirmed": row.confirmed and not warning and not review,
        "review_warning": review,
        "previously_confirmed": bool(row.confirmed and (warning or review)),
        "defect_blocked": bool(review or not valid_expectation(row.fields["expected"])
                               or (source.get("previous_review") and not row.confirmed)
                               or source.get("decorator_proved") is False
                               or (match and source.get("decorator_proved") != match.get("decorator_proved"))),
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
def list_scenarios(project_id: int, function_id: int, request: Request, db: DB, user: CurrentUser,
                   version: str | None = None):
    project = ProjectService(db).get_owned(user, project_id)
    if version is not None and version != project.last_index_version:
        raise ConflictException("源码索引版本已变化，请重新定位函数")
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
    siblings = named_functions(db, project, current)
    items = []
    for row in rows:
        match = locate(row.source, siblings)
        if match and match["symbol_id"] == function_id:
            items.append(present(row, match))
    if version is not None and db.scalar(select(Project.last_index_version).where(Project.id == project_id)) != version:
        raise ConflictException("读取期间索引已变化，请重新定位函数")
    settings = get_settings()
    return success(
        {
            "items": items,
            "function": {k: current[k] for k in ("symbol_id", "name", "file", "start", "accessor", "hash")},
            "ai_available": settings.llm_model_enabled,
            "example": current["code"] == LOGIN,
            "version": current["version"],
        },
        trace_id=request_trace_id(request),
    )


def fingerprint(source, fields, identity=None):
    # Identity uses saved inputs and immutable path evidence. Review text and the
    # user's excerpt do not change which equivalence class an input exercises.
    identity = identity or source
    trace = []
    marker = boundary(source, fields["inputs"], trace=trace)
    key = [source["file"], source["name"], identity["version"], identity["start"], identity["end"],
           source["hash"], source["mode"], source["behavior"],
           [(s["test"], s["taken"]) for s in source["steps"]],
           marker, fields["condition"]]
    if trace:
        key.append(trace)
    full_range = {**fields, "start": source["start"], "end": source["end"]}
    if marker is None or path_issue(source, full_range, LOGIN):
        key.append(fields["inputs"])
    return sha256_text(json.dumps(key, ensure_ascii=False))


def active_peers(db, project_id, source):
    rows = db.scalars(select(Scenario).where(
        Scenario.project_id == project_id, Scenario.deleted.is_(False),
        Scenario.source["file"].as_string() == source["file"],
        Scenario.source["name"].as_string() == source["name"],
        Scenario.source["hash"].as_string() == source["hash"],
        Scenario.source["mode"].as_string() == source["mode"],
    ))
    siblings = None
    for row in rows:
        previous = row.source
        if previous.get("owner_superseded"):
            continue
        if previous["version"] == source["version"]:
            if (previous["start"], previous["end"]) == (source["start"], source["end"]):
                yield row
            continue
        if siblings is None:
            siblings = named_functions(db, db.get(Project, project_id), source)
        selected = locate(source, siblings)
        if selected and same_logic(previous, selected) and locate(previous, siblings) == selected:
            yield row


@router.post(BASE + "/generate")
def create_scenarios(
    project_id: int, payload: GenerateRequest, request: Request, db: DB, user: CurrentUser
):
    project = ProjectService(db).get_owned(user, project_id)
    if payload.version != project.last_index_version:
        raise ConflictException("源码版本已改变，请刷新后重试")
    source = indexed_function(db, project, payload.function_id)
    paths = ([invocation_path(source)] if source.get("decorator_proved") is False else
             function_paths(source["code"], source["start"], source["exception_bindings"]))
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
    existing = set()
    for row in active_peers(db, project_id, {**source, "mode": payload.mode}):
        key = fingerprint(review_source(row.source, source), row.fields, source)
        if key in existing:
            raise ConflictException("已有人工记录具有相同路径和边界，请编辑或删除重复记录后重新生成")
        existing.add(key)
        row.fingerprint = fingerprint(review_source(row.source, source), row.fields)
    try:
        db.flush()
    except (StaleDataError, IntegrityError) as exc:
        db.rollback()
        raise ConflictException("旧指纹与已有记录冲突，请核对人工内容后重新生成") from exc
    added = 0
    for case in candidates:
        path = paths[case.path]
        snapshot = {**source, **path, "mode": payload.mode, "suggestion": case.suggestion}
        if payload.mode in ("ai", "assisted"):
            snapshot["suggestion_status"] = "provided" if valid_expectation(case.suggestion) else "unavailable"
        if case._raw_reply:
            snapshot["raw_reply"] = case._raw_reply
        evidence_start = path["steps"][0]["line"] if path["steps"] else path["line"]
        # Keep the condition tied to actual predicates; a model cannot replace branch truth.
        description = case.condition if payload.mode == "example" else condition(path)[:1000]
        fields = ScenarioFields(
            title=CALL_UNKNOWN if path.get("decorator_warning") else case.title,
            condition=description,
            inputs=case.inputs,
            expected=case.suggestion if valid_expectation(case.suggestion) else "",
            rule="",
            start=source["start"] if path.get("generator_kind") else evidence_start,
            end=source["end"] if path.get("generator_kind") else path["end_line"],
        )
        snapshot["boundary"] = boundary(snapshot, case.inputs)
        snapshot["generated_inputs"] = case.inputs
        snapshot["generated_condition"] = case.condition
        key = fingerprint(snapshot, fields.model_dump())
        if key in existing:
            continue
        existing.add(key)
        db.add(
            Scenario(
                project_id=project_id,
                source=snapshot,
                fields=fields.model_dump(),
                fingerprint=key,
            )
        )
        added += 1
    commit(db)
    result = {"added": added, "duplicates": len(candidates) - added}
    if payload.mode == "assisted" and candidates and getattr(candidates[0], "_inference", None):
        result["inference"] = candidates[0]._inference
    if payload.mode == "assisted" and not any(valid_expectation(c.suggestion) for c in candidates):
        result["notice"] = "规则草稿可用，模型未提供有效业务预期，请人工补写"
    return success(result, trace_id=request_trace_id(request))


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
    if ("exception_bindings" not in source and source["behavior"].startswith("raise")
            or "decorator_proved" not in source and "@" in source["code"]
            or "." in source["name"] and "owner_key" not in source):
        match = None
        project = db.get(Project, project_id)
        if has_current_index(project) and project.last_index_version == source["version"]:
            match = locate(source, named_functions(db, project, source))
        source = review_source(source, match)
    fields = payload.fields
    if row.deleted:
        raise ConflictException("该场景已删除")
    if source.get("owner_superseded"):
        raise ConflictException("所属类调用依据已变化，请重新生成")
    if not source["start"] <= fields.start <= fields.end <= source["end"]:
        raise BadRequestException("请按顺序填写函数范围内的行号")
    values = {**row.fields, **fields.model_dump(exclude_unset=True)}
    if source.get("decorator_proved") is False and source["behavior"] != CALL_UNKNOWN:
        # Values projected for an old body-only snapshot should not overwrite its original evidence.
        path = invocation_path(source)
        for key, projected in {"title": CALL_UNKNOWN, "condition": condition(path),
                               "start": path["line"], "end": path["end_line"]}.items():
            if values[key] == projected:
                values[key] = row.fields[key]
    previous = row.fields["expected"]
    # Older clients echo the blank field used for unverified legacy suggestions.
    if not values["expected"] and not payload.clear_expected and legacy_expectation(source, previous):
        values["expected"] = previous
    key_changed = any(row.fields[k] != values[k] for k in values if k != "title")
    if payload.confirm:
        source = require_current(db, project_id, source)
        if not payload.reviewed or not values["expected"]:
            raise BadRequestException("请填写业务预期并勾选核对声明")
        warning = issue(source, values, LOGIN) or review_requirement(source, values)
        if warning:
            raise BadRequestException(warning)
    new_key = fingerprint(source, values)
    for peer in active_peers(db, project_id, source):
        if peer.id != row.id and fingerprint(review_source(peer.source, source), peer.fields, source) == new_key:
            raise ConflictException(f"与场景 {peer.id} 的路径和边界重复，人工内容已保留")
    if (key_changed and row.confirmed and "previous_review" not in row.source
            and (review_requirement(source, row.fields) or issue(source, row.fields, LOGIN))):
        row.source = {**row.source, "previous_review": {"confirmed": True, "revision": row.revision,
                                                       "fields": dict(row.fields)}}
    if values["expected"] != previous:
        row.source = {**row.source, "manual_expected_hash": sha256_text(values["expected"])}
        row.source.pop("previous_expected", None)
    if payload.confirm:
        row.confirmed = True
    elif key_changed:
        row.confirmed = False
    row.fingerprint = new_key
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
    if status:
        project = db.get(Project, project_id)
        match = locate(row.source, named_functions(db, project, row.source)) if has_current_index(project) else None
        current = present(row, match)
        if current["defect_blocked"]:
            raise BadRequestException(current["review_warning"] or current["warning"] or "装饰器绑定已改变，请重新核对")
    if payload.action == "report" and not status and row.confirmed and not row.deleted and result:
        source = require_current(db, project_id, row.source)
        warning = issue(source, row.fields, LOGIN) or review_requirement(source, row.fields)
        if warning:
            raise BadRequestException(warning)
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
