"""Regressions for verified business locations and project indexing."""
import re

import pytest

import test_branch_sources as branches
from app.agents.orchestrator import _requested_structure
from app.agents.source_matches import executable_lines, matching_offsets
from app.agents.context_builder import Fragment
from app.core.config import get_settings
from app.models import Dependency, Project, SourceFile, Symbol
from app.parsing.search_terms import source_terms
from app.parsing.vue_parser import parse_vue, vue_runtime
from app.services.qa_scope import scoped_evidence
from app.services.semantic_search import search_code
from app.tools.diagram_evidence import retain_evidence, source_locations
from test_final_index_contract import create, run_task


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("quoted", [False, True])
def test_decision_notation_keeps_locations_across_edits(monkeypatch, inline, quoted):
    graph = branches.GRAPH.replace('A["尝试生成"]', 'A{"尝试生成"}')
    result = branches.generate(monkeypatch, graph + branches.NOTES)
    assert result.node_mapping["C"]["reference_kind"] == "retained_default"
    new = graph
    if inline:
        new = new.replace('A{"尝试生成"}\n', '').replace('A -->|成功|', 'A{"尝试生成"} -->|成功|')
    if not quoted:
        new = new.replace('{"尝试生成"}', '{尝试生成}')
    kept = retain_evidence(graph, new, result.node_mapping)
    assert all(source_locations(kept[k]) == source_locations(result.node_mapping[k]) for k in "ABC")
    assert retain_evidence(new, graph, kept) == kept
    assert "C" not in retain_evidence(graph, new.replace("|失败|", "|通过|"), result.node_mapping)
    assert "A" not in retain_evidence(graph, new.replace("尝试生成", "重新生成"), result.node_mapping)


@pytest.mark.parametrize("failure", [
    "match bool(result):\n            case False:\n                return error_view",
    "match problem():\n            case output:\n                pass",
    "for msg in ['failed']:\n            return msg",
    "for output in [error_view]:\n            log_failure()",
    "from defaults import error_view as output",
])
@pytest.mark.parametrize("explicit", [False, True])
def test_failure_must_reach_original_output(monkeypatch, failure, explicit):
    body = branches.CODE.split("    if not valid")[0].replace("log_failure()", failure)
    monkeypatch.setattr(branches, "CODE", body + "    return output")
    note = "\n%% source C S1:2 | output = rule_view" if explicit else ""
    result = branches.generate(monkeypatch, branches.GRAPH + branches.NOTES + note)
    assert result.node_mapping["C"]["unresolved"]
    assert result.node_mapping["B"]["reference_line"] == 5


@pytest.mark.parametrize("language,code", [
    ("python", "for order in []:\n    sendOrder(order)"),
    ("python", "items = [sendOrder(order) for order in ()]"),
    ("typescript", "for (; false;) { sendOrder(order) }"),
    ("typescript", "for (const order of [] as Order[]) { sendOrder(order) }"),
    ("vue", '<template><button v-for="order in 0" @click="sendOrder(order)" /></template>'),
    ("vue", '<template><button v-for="order in []" @click="sendOrder(order)" /></template>'),
])
def test_dead_iteration_is_not_an_execution_site(language, code):
    fragment = Fragment("sample", "module", 1, tuple(code.splitlines()), ())
    assert not matching_offsets(fragment, "sendOrder(order)", executable_lines(language, code))


@pytest.mark.parametrize("text", [
    "请画出用户从上传源码到查看结构图的业务流程图",
    "请画业务流程图，成功时显示业务图，失败时显示原来的结构图",
    "画出源码分析的业务流程图，展示用户导出调用图的流程",
    "请画出用户查看调用关系时的业务流程图",
    "画出业务流程图，失败时，提供原来的结构图",
])
def test_chart_names_inside_steps_do_not_change_the_requested_format(text):
    assert _requested_structure(text) == (False, False)
    assert _requested_structure(text + "，再画函数调用图") == (True, True)
    assert _requested_structure(text + "，另外帮我导出调用图") == (True, True)


@pytest.mark.parametrize("source,token,role", [
    ("return console.warn('fallback')", "return", "notice"),
    ("statusMessage.value = 'fallback'", "statusMessage", "notice"),
    ("output = ruleGraph; console.warn('fallback')", "output", None),
    ("output = ruleGraph; console.warn('fallback')", "console", "notice"),
])
def test_notice_does_not_override_an_adjacent_operation(source, token, role):
    graph = 'flowchart TD\nA["回退为规则图"]'
    row = dict(file_id=1, node_id="A", object_label="回退为规则图", file_path="logic.ts",
               code=source, start_line=1, reference_line=1, reference_column=source.index(token))
    result = branches.reconcile_branches(graph, {"A": row}, lambda _: source)
    assert result["A"].get("evidence_role") == role


@pytest.mark.parametrize("component", [
    '<template><button v-memo="[broken" @click="submit()" /></template>',
    '<script lang="ts">import {ref} from "vue"; export default {}</script>'
    '<script lang="ts" setup>import { ref } from "other"</script>',
    '<script setup lang="ts">const props = defineProps<{value:string}>()</script>'
    '<template><input v-model="value" /></template>',
    '<script setup>const a = init(); const p = defineProps({count:{default:a}})</script>',
    '<script setup lang="ts">const a = init(); withDefaults(defineProps<{count?:number}>(),{count:a})</script>',
])
def test_invalid_component_also_loses_event_anchors(component):
    with pytest.raises(SyntaxError):
        parse_vue(component)
    assert vue_runtime(component) == ((), ())


def test_valid_hoisted_literal_and_identical_imports():
    parse_vue('<script>import {ref} from "vue";export default {}</script>'
              '<script setup>import {ref} from "vue";const a=0;defineProps({count:{default:a}})</script>')


def test_regex_interpolation_and_script_comment_evidence(client, auth_header, test_database, monkeypatch):
    vue = '''<template><p>{{ text.replace(/</g, "") }}</p><button @click="submit()">提交</button></template>
<script setup lang="ts">
function submit(){
    // sendEmailNotification(user)
    return 42
}
</script>'''
    ts = "export function remove() {\n /* sendSmsNotification(user) */\n return 0\n}"
    pid, _ = create(client, auth_header, {"src/Order.vue": vue, "src/order.ts": ts, "api.py": "def ok(): return 1"})
    assert run_task(client, auth_header, pid)["status"] == "success"
    monkeypatch.setattr(get_settings(), "llm_enabled", "off")
    with test_database["session_factory"]() as db:
        project = db.get(Project, pid)
        func = db.query(Symbol).filter_by(project_id=pid, name="submit").one()
        assert func.start_line == 3
        assert not search_code(db, project, "sendEmailNotification", function=func)
        for question in ("邮件通知是在哪里发送的？", "请定位发送短信通知的代码"):
            hits = search_code(db, project, question)
            assert not scoped_evidence(db, project, question, None, hits)[0]
            response = client.post(f"/api/projects/{pid}/questions", json={"question": question}, headers=auth_header)
            assert response.json()["data"]["status"] == "insufficient_evidence"


def test_comment_filter_keeps_real_call_after_url_and_unicode():
    source = 'const url="https://local/"; /* 中文 sendSmsNotification(user) */ sendEmailNotification(user)'
    terms = source_terms(source, script_path="test.ts")
    assert "email" in terms.code[1] and "sms" not in terms.code[1]


@pytest.mark.parametrize("root", ["release-1.0/backend", "release-1.0/src"])
def test_relative_import_preserves_directory_dots(client, auth_header, test_database, root):
    path = root + "/checkout/"
    pid, _ = create(client, auth_header, {
        "readme.py": "# empty", path + "__init__.py": "",
        path + "purchase.py": "from .payments import pay\n\ndef checkout_cart():\n    return pay()\n",
        path + "payments.py": "def pay():\n    return 10\n",
    })
    assert run_task(client, auth_header, pid)["status"] == "success"
    with test_database["session_factory"]() as db:
        target = db.query(SourceFile).filter_by(project_id=pid, relative_path=path + "payments.py").one()
        names = {s.id: s.qualified_name for s in db.query(Symbol).filter_by(project_id=pid)}
        calls = db.query(Dependency).filter_by(project_id=pid, relation_type="calls", target_file_id=target.id)
        assert [(names[c.source_symbol_id], names[c.target_symbol_id]) for c in calls] == [("checkout_cart", "pay")]


@pytest.mark.parametrize("path,code", [
    ("Page.vue", '<template><button v-for="order in []" @click="sendOrder(order)">发送</button></template>\n'
                 "<script setup>\nfunction begin(){startTask()}\nfunction recover(){console.warn('fallback')}\n</script>"),
    ("App.ts", "function f(){\n startTask()\n for(;false;){sendOrder(order)}\n console.warn('fallback')\n}"),
])
def test_diagram_api_separates_logs_unreachable_and_live_calls(client, auth_header, monkeypatch, path, code):
    import app.agents.llm_provider as provider

    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-test")

    def reply(self, system_prompt, user_prompt):
        chunks = re.findall(r"\[(S\d+)\] --- 文件路径: [^ ]+[^\n]*\n(.*?)(?=\n\n\[S\d+\]|$)", user_prompt, re.S)
        graph = 'flowchart TD\nA["发送订单"]\nB["回退为规则图"]\nC["开始任务"]\nC --> A\nC --> B'
        for node, key in [("A", "sendOrder(order)"), ("B", "console.warn('fallback')"), ("C", "startTask()")]:
            # Even if the dead template is omitted, simulate a model citing it anyway.
            ref = next((ref for ref, fragment in chunks if key in fragment), "S1")
            graph += f"\n%% source {node} {ref} | {key}"
        return graph

    monkeypatch.setattr(provider.LLMProvider, "chat", reply)
    pid, _ = create(client, auth_header, {path: code})
    assert run_task(client, auth_header, pid)["status"] == "success"
    request = {"prompt": "画出提交订单的业务流程图", "parameters": {"selectedPaths": [path]}}
    res = client.post(f"/api/projects/{pid}/analysis", headers=auth_header, json=request)
    did = res.json()["data"]["diagram_id"]
    result = client.get(f"/api/diagrams/{did}", headers=auth_header).json()["data"]
    assert result["generation_mode"] == "business"
    mapping = result["node_mapping_json"]
    assert mapping["A"]["unresolved"]
    assert mapping["B"]["evidence_role"] == "notice"
    assert mapping["C"]["reference_line"] and not mapping["C"].get("evidence_role")
