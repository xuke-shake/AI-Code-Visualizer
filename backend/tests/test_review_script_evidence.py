"""Regression checks for script retrieval, exports and unambiguous Python imports."""
import json

import pytest

from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.diagram import DiagramVersion
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing.dependency_analyzer import frozen_calls
from app.services.export_service import ExportService
from app.services.source_service import _archived_evidence
from app.tools.diagram_evidence import pack_locations
from test_context_coverage import _context
from test_final_index_contract import create, run_task
from test_multi_location_versions import save_diagram


@pytest.mark.parametrize("suffix", ["ts", "tsx"])
def test_top_level_statements_survive_named_functions(suffix):
    code = """import client from './client'
type Config = { interval: number }
export const interval = 120
function retry() { return interval }
client.interceptors.request.use((config) => {
  config.delay = retry()
  return config
})
submitOrder(retry())
"""
    text = _context({f"request.{suffix}": code}, "画出提交与重试的业务流程", 5000)
    for term in ("export const interval", "function retry", "client.interceptors", "config.delay", "submitOrder"):
        assert text.count(term) == 1
    assert "import client" not in text and "type Config" not in text


@pytest.mark.parametrize("suffix", ["vue", "ts", "tsx"])
def test_qa_and_logic_hash_isolate_same_line_functions(client, auth_header, db_session, suffix):
    path = f"src/Order.{suffix}"
    selected = "function saveUser() { return createProfile() }"
    line = "function cancelOrder() { return refundPayment('取消') } " + selected
    code = f'<script setup lang="ts">{line}</script>' if suffix == "vue" else line
    project, _ = create(client, auth_header, {path: code})
    assert run_task(client, auth_header, project)["status"] == "success"
    base = f"/api/projects/{project}"
    functions = {row["name"]: row for row in client.get(base + "/functions", headers=auth_header).json()["data"]}
    fn = functions["saveUser"]
    assert fn["hash"] and fn["hash"] != functions["cancelOrder"]["hash"]

    def ask(question):
        payload = dict(question=question, function_id=fn["id"], source_revision=fn["source_revision"])
        response = client.post(base + "/questions", headers=auth_header, json=payload)
        assert response.status_code == 200
        return response.json()["data"]["retrieval"]

    for question in ("所选函数定义在哪里？", "saveUser 如何创建用户？", "createProfile 如何创建用户？"):
        items = ask(question)
        assert [(item["symbol"], item["content"]) for item in items] == [("saveUser", selected)]
    assert not ask("这个函数如何处理退款 refundPayment？")
    for question in ("saveUser 如何创建用户？", "createProfile 如何创建用户？"):
        response = client.post(base + "/questions", headers=auth_header, json={"question": question})
        assert response.status_code == 200
        hits = response.json()["data"]["retrieval"]
        assert [(item["symbol"], item["content"]) for item in hits] == [("saveUser", selected)]
    module = db_session.query(CodeChunk).filter_by(project_id=project, chunk_type="module").one()
    assert module.content == code
    assert _archived_evidence(db_session, project, fn["source_revision"], path, 1, 1) is None


def test_builtin_modules_do_not_shadow_relative_imports(client, auth_header, db_session):
    project, _ = create(client, auth_header, {
        "backend/time.py": "def sleep(x): return 100\n",
        "backend/sys.py": "def getsizeof(x): return 101\n",
        "backend/main.py": (
            "from time import sleep\nimport sys\nfrom .time import sleep as local_sleep\n"
            "def wait(): return sleep(5), sys.getsizeof(1), local_sleep(5)\n"
        ),
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    files = db_session.query(SourceFile).filter_by(project_id=project).all()
    deps = db_session.query(Dependency).filter_by(project_id=project).all()
    resolved = [e.evidence for e in deps if e.relation_type == "imports" and e.target_file_id]
    assert resolved == ["from .time import sleep"]
    calls = frozen_calls(files, db_session.query(Symbol).filter_by(project_id=project).all(),
                         db_session.query(CodeChunk).filter_by(project_id=project).all())
    for edges in (deps, calls):
        assert [s["source"] for e in edges if e.relation_type == "calls" for s in e.call_sites] == ["local_sleep(5)"]


def test_export_distinguishes_two_references_in_same_window(client, auth_header, db_session):
    code = "saveOrder()\nconfirmOrder()"
    diagram, _, locations = save_diagram(client, auth_header, db_session, {"store.ts": code},
                                         [("store.ts", 1, "saveOrder()"), ("store.ts", 2, "confirmOrder()")])
    first, second = [dict(row, code=code, start_line=1, end_line=2) for row in locations]
    first.update(location_label="保存")
    second.update(location_label="确认", reference_kind="reviewed")
    db_session.get(DiagramVersion, (diagram.id, 1)).node_mapping_json = {"A": pack_locations([first, second])}
    db_session.commit()
    exporter = ExportService(db_session)
    exported = exporter.export_diagram(diagram, "markdown", version=1)
    text = (exporter.settings.storage_path / exported["object_key"]).read_text(encoding="utf8")
    proof = json.loads(text.split("```json\n")[1].split("\n```")[0])
    assert proof["locations"] == [["A", "store.ts", 1, 2]] * 2
    assert [(r["reference_line"], r["location_label"], r["reference_kind"]) for r in proof["location_details"]] == [
        (1, "保存", "model"), (2, "确认", "reviewed"),
    ]


def test_mixed_newline_snapshot_preserves_calls_and_checks_hash(client, auth_header, db_session):
    project, _ = create(client, auth_header, {
        "backend/services.py": "def work():\r\n    return 1\n",
        "backend/main.py": "from services import work\n\ndef run():\r\n    return work()",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    files = db_session.query(SourceFile).filter_by(project_id=project).all()
    symbols = db_session.query(Symbol).filter_by(project_id=project).all()
    chunks = db_session.query(CodeChunk).filter_by(project_id=project).all()

    def calls():
        return [e.evidence for e in frozen_calls(files, symbols, chunks) if e.relation_type == "calls"]

    assert calls() == ["work()"]
    for module in chunks:
        if module.chunk_type == "module" and "def work" in module.content:
            module.content = module.content.replace("return 1", "return 2")
    assert calls() == []


def test_frozen_modules_do_not_hide_explicit_local_imports(client, auth_header, db_session, monkeypatch):
    from importlib.machinery import FrozenImporter
    original = FrozenImporter.find_spec
    monkeypatch.setattr(FrozenImporter, "find_spec", staticmethod(
        lambda name, *args: object() if name == "os" else original(name, *args)))
    project, _ = create(client, auth_header, {
        "backend/os.py": "def getcwd(): return 'local'\n",
        "backend/main.py": "import os\nfrom .os import getcwd as local\ndef run(): return os.getcwd(), local()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    edges = db_session.query(Dependency).filter_by(project_id=project).all()
    assert [e.evidence for e in edges if e.relation_type == "calls"] == ["local()"]


def test_export_preserves_guard_and_evidence_nodes(client, auth_header, db_session):
    diagram, _, refs = save_diagram(client, auth_header, db_session, {"a.py": "x = default"},
                                    [("a.py", 1, "x = default")])
    snapshot = db_session.get(DiagramVersion, (diagram.id, 1))
    snapshot.generation_json = dict(snapshot.generation_json, generation_mode="edited")
    snapshot.node_mapping_json = {"A": dict(refs[0], reference_kind="retained_default",
                                            guard_line=4, evidence_nodes=["D", "Y"], also_cited=True)}
    db_session.commit()
    exporter = ExportService(db_session)
    exported = exporter.export_diagram(diagram, "markdown", version=1)
    text = (exporter.settings.storage_path / exported["object_key"]).read_text(encoding="utf8")
    [detail] = json.loads(text.split("```json\n")[1].split("\n```")[0])["location_details"]
    assert detail["also_cited"] is True
    assert detail["guard_line"] == 4 and detail["evidence_nodes"] == ["D", "Y"]


def test_annotation_is_not_an_executable_python_reference():
    from app.agents.context_builder import Fragment
    from app.agents.source_matches import executable_lines, matching_offsets
    code = "def choose():\n    token: fake_transfer()\n    value: int = real_transfer()"
    source = Fragment("order.py", "", 1, tuple(code.splitlines()), ())
    visible = executable_lines("python", code)
    assert matching_offsets(source, "fake_transfer()", visible) == []
    assert matching_offsets(source, "real_transfer()", visible) == [2]


@pytest.mark.parametrize("end,owner", [
    ("function bbb(){return payNow()}", 2), ("payNow()", None),
])
def test_business_symbol_is_the_owner_of_the_cited_column(end, owner):
    from app.agents.orchestrator import AgentOrchestrator, CodeChunkContext, SourceFileContext, SymbolContext
    from app.agents.context_builder import Fragment
    from app.parsing.vue_parser import parse_typescript
    text = "/* 中文 */ function aaa(){return 1} " + end
    path = "pay.ts"
    syms = [SymbolContext(i, 1, s.name, s.kind, s.qualified_name, 1, 1, s.signature)
            for i, s in enumerate(parse_typescript(text, path), 1)]
    nodes = AgentOrchestrator()._business_sources(
        'flowchart TD\nA["支付"]', {"A": [("S1", "payNow()", "")]},
        {"S1": Fragment(path, "", 1, (text,), ())}, [SourceFileContext(1, path, "typescript", 1, "hash")],
        syms, [CodeChunkContext(1, 1, "module", None, 1, 1, text)], {},
    )
    assert nodes["A"]["symbol_id"] == owner


def test_project_query_includes_only_unowned_columns(client, auth_header):
    code = "function cancelOrder(){return refundPayment()} createProfile()"
    project, _ = create(client, auth_header, {"src/Order.ts": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    response = client.post(f"/api/projects/{project}/questions", headers=auth_header,
                           json={"question": "createProfile 如何创建用户？"})
    [hit] = response.json()["data"]["retrieval"]
    assert not hit["symbol"] and hit["content"].strip() == "createProfile()"
    assert hit["start_line"] == hit["end_line"] == 1


@pytest.mark.parametrize("code", [
    'const a = defineStore("a",{actions:{ save(){return createProfile()} }});'
    'const b = defineStore("b",{actions:{ save(){return cancelOrder()} }})',
    'const a = new class { save(){return createProfile()} };const b = new class { save(){return cancelOrder()} }',
    'const list = [class { save(){return createProfile()} },class { save(){return cancelOrder()} }]',
    'const rows = combine({save(){return createProfile()}}, {save(){return cancelOrder()}})',
    'const rows = {"users":{save(){return createProfile()}},"orders":{save(){return cancelOrder()}}}',
    'if(flag){ const row={save(){return createProfile()}} } else { const row={save(){return cancelOrder()}} }',
])
def test_inline_methods_are_indexed_independently(client, auth_header, code):
    project, _ = create(client, auth_header, {"src/Order.ts": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    prefix = f"/api/projects/{project}"
    functions = client.get(prefix + "/functions", headers=auth_header).json()["data"]
    assert len({f["qualified_name"] for f in functions}) == 2
    assert all(f["hash"] for f in functions)
    result = client.post(prefix + "/questions", headers=auth_header,
                         json={"question": "createProfile 如何创建用户？"})
    [hit] = result.json()["data"]["retrieval"]
    assert "createProfile()" in hit["content"] and "cancelOrder" not in hit["content"]


@pytest.mark.parametrize("body", [
    'function run(){ function bad(){return refundPayment()} createProfile() }',
    'const run = () => { const bad = () => refundPayment();createProfile() }',
    'function run(){ function bad(){\n return refundPayment()\n} createProfile() }',
])
def test_nested_scripts_have_exclusive_retrieval_columns(client, auth_header, body):
    project, _ = create(client, auth_header, {"Order.ts": body})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}/questions"

    def hits(question):
        return client.post(url, headers=auth_header, json={"question": question}).json()["data"]["retrieval"]

    [inner] = hits("refundPayment 如何退款？")
    assert inner["symbol"] == "run.bad" and "createProfile" not in inner["content"]
    [outer] = hits("createProfile 如何创建用户？")
    assert outer["symbol"] == "run" and "refundPayment" not in outer["content"]
    assert outer["end_line"] == len(body.splitlines())


@pytest.mark.parametrize("suffix", [
    '<template><p>refundPayment()</p></template>',
    '\n<template><p>refundPayment()</p></template>',
    '<style>/* refundPayment() */</style>',
    '<template><button title="refundPayment()" @click="confirmOrder()"/></template>',
])
def test_vue_project_search_skips_view_text(client, auth_header, suffix):
    code = "<script setup>function bad(){return stop()} createProfile()</script>" + suffix
    project, _ = create(client, auth_header, {"Order.vue": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}/questions"

    def hits(question):
        return client.post(url, headers=auth_header, json={"question": question}).json()["data"]["retrieval"]

    assert not hits("refundPayment 如何退款？")
    [row] = hits("createProfile 如何创建用户？")
    assert row["content"].strip() == "createProfile()" and row["start_line"] == 1
    if "confirmOrder" in suffix:
        [event] = hits("confirmOrder 如何确认订单？")
        assert "confirmOrder" in event["content"] and "refundPayment" not in event["content"]


@pytest.mark.parametrize("suffix", ["ts", "vue"])
def test_quoted_method_names_own_their_qa_sources(client, auth_header, suffix):
    body = 'const page = {"save"(){return createProfile()},"refund":()=>refundPayment()}'
    source = f"<script setup>{body}</script>" if suffix == "vue" else body
    project, _ = create(client, auth_header, {"Order." + suffix: source})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}"
    entries = client.get(url + "/functions", headers=auth_header).json()["data"]
    assert {item["qualified_name"] for item in entries} == {"page.save", "page.refund"}
    assert all(item["hash"] for item in entries)
    hit, = client.post(url + "/questions", headers=auth_header,
                       json={"question": "createProfile 如何创建用户？"}).json()["data"]["retrieval"]
    assert hit["symbol"] == "page.save" and "refundPayment" not in hit["content"]


def test_markdown_includes_scope_limitations(client, auth_header, db_session):
    diagram, _, _ = save_diagram(client, auth_header, db_session, {"a.py": "work()"}, [("a.py", 1, "work()")])
    snapshot = db_session.get(DiagramVersion, (diagram.id, 1))
    snapshot.generation_json = dict(snapshot.generation_json, reason="Provider 上下文已省略部分源码，目标代码证据不足")
    db_session.commit()
    service = ExportService(db_session)
    ref = service.export_diagram(diagram, "markdown")
    text = (service.settings.storage_path / ref["object_key"]).read_text(encoding="utf8")
    assert "省略部分源码" in text and "目标代码证据不足" in text
