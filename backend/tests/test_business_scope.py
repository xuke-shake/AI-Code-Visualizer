"""Check business flow prompts, constrained input and verifiable source locations."""
import re

import pytest

from app.agents.context_builder import build_code_context
from app.agents.llm_provider import LLMProvider
from app.agents.orchestrator import CodeChunkContext, SourceFileContext, SymbolContext, _requested_structure
from app.core.config import get_settings
from test_final_index_contract import create, run_task


@pytest.mark.parametrize("text", [
    "画中文业务流程图，不画结构图",
    "只要中文业务流程图，不生成结构图",
    "请画一个中文业务流程图，不能退回为结构图",
    "只画业务流程，不要调用链和代码导航",
])
def test_negative_diagram_requests_keep_business_citations(text):
    assert _requested_structure(text) == (False, False)


def test_positive_diagram_request_in_separate_clause():
    assert _requested_structure("不画调用图，改为结构图") == (False, True)
    assert _requested_structure("不生成结构图，但要画函数调用关系") == (True, True)
    assert _requested_structure("不要省略调用关系") == (True, True)


@pytest.mark.parametrize("prompt", ["画中文业务流程图", "请展示用户从点击付款到确认订单的业务流程"])
def test_module_dependencies_cannot_crowd_out_both_sides_of_flow(prompt):
    imports = [f"import store_{i}" for i in range(180)]
    view = ["<template>", '<button @click="pay">付款</button>', "</template>",
            "<script setup>", "function pay() { return checkout() }", "watch(user, pay)", "</script>"]
    py = imports + ["def confirm(order):", "    return store_1.save(order)"]
    files = [SourceFileContext(1, "Pay.vue", "vue", len(view), "a"),
             SourceFileContext(2, "service.py", "python", len(py), "b")]
    symbols = [SymbolContext(1, 1, "pay", "function", "pay", 5, 5, ""),
               SymbolContext(2, 2, "confirm", "function", "confirm", 181, 182, "")]
    chunks = [CodeChunkContext(i, i, "module", None, 1, len(lines), "\n".join(lines))
              for i, lines in [(1, view), (2, py)]]
    refs = {}
    text = build_code_context(files, symbols, chunks, prompt, 3000, references=refs)
    assert len(text) <= 3000
    assert '@click="pay"' in text and "function pay()" in text and "return store_1.save(order)" in text
    assert "import store_1\n" in text
    for key, part in refs.items():
        assert f"[{key}] {part.render()}" in text


@pytest.mark.parametrize("path,code,quote,line", [
    ("store.py", "def hidden(): return unrelated()\n\ndef pay(order):\n    return save_order(order)\n",
     "return save_order(order)", 4),
    ("Pay.vue", "<script setup>\nfunction hidden() { unrelated() }\nfunction pay(order) {\n"
                "  return saveOrder(order)\n}\n</script>", "return saveOrder(order)", 4),
])
def test_function_scope_uses_module_for_validation_only(client, auth_header, monkeypatch, path, code, quote, line):
    project, _ = create(client, auth_header, {path: code})
    assert run_task(client, auth_header, project)["status"] == "success"
    url = f"/api/projects/{project}"
    functions = client.get(url + "/functions", headers=auth_header).json()["data"]
    fn = next(f for f in functions if f["name"] == "pay")
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-only")
    prompts = []

    def reply(self, system_prompt, user_prompt):
        prompts.append(user_prompt)
        ref = re.search(r"\[(S\d+)\] --- 文件路径: .*符号: pay", user_prompt)[1]
        return (f'flowchart TD\nA["保存订单"]\nB["无依据"]\nA --> B\n'
                f"%% source A {ref} | {quote}\n%% source B {ref} | unrelated()")

    monkeypatch.setattr(LLMProvider, "chat", reply)
    by_id = dict(function_id=fn["id"], source_revision=fn["source_revision"])
    for scope in [by_id, dict(by_id, parameters={"selectedPaths": [path]}),
                  {"parameters": {"selectedFunction": f"{path}::pay"}}]:
        resp = client.post(url + "/analysis", headers=auth_header, json={
            "prompt": "画中文业务流程图，不画结构图", "diagram_type": "flowchart", **scope,
        })
        assert resp.status_code == 200
        assert quote in prompts[-1] and "unrelated()" not in prompts[-1]
        diagram_id = resp.json()["data"]["diagram_id"]
        diagram = client.get(f"/api/diagrams/{diagram_id}", headers=auth_header).json()["data"]
        assert diagram["generation_mode"] == "business"
        nodes = diagram["node_mapping_json"]
        assert nodes["A"]["reference_line"] == line
        assert nodes["A"]["file_path"] == path and nodes["A"]["symbol_id"] == fn["id"]
        assert nodes["B"]["unresolved"] and not nodes["B"].get("file_path")
