"""Regression tests for source-backed business flowcharts."""
from types import SimpleNamespace

import pytest

from app.agents.llm_provider import LLMProvider
from app.agents.orchestrator import (
    AgentOrchestrator, AnalysisContextSnapshot, CodeChunkContext, SourceFileContext,
    SymbolContext, _requested_structure,
)
from app.agents.source_matches import executable_lines, matching_offsets
from app.core.config import get_settings


@pytest.mark.parametrize("language,code,expected", [
    ("python", '''def check(order):
    can_delete_order(order)
    pass  # delete_order(order)
    print("delete_order(order)")
    text = """
    delete_order(order)
    """
    if allowed: delete_order(order)
''', [7]),
    ("vue", '''<template>
  <!-- <button @click="delete_order(order)"> -->
  <button title="delete_order(order)" @click="confirm()">删除</button>
  <button @click="delete_order(order)">删除</button>
</template>
<script setup lang="ts">
  const msg = "delete_order(order)"
  /* comment
    delete_order(order)
  */
  // delete_order(order)
  can_delete_order(order)
  const label = "订单"; delete_order(order)
</script>''', [3, 12]),
])
def test_business_excerpt_requires_code_and_complete_identifier(language, code, expected):
    lines = executable_lines(language, code)
    fragment = SimpleNamespace(start=1, lines=code.splitlines())
    assert matching_offsets(fragment, "delete_order(order)", lines) == expected
    if language == "vue":
        assert matching_offsets(fragment, fragment.lines[3], lines) == [3]
    # A truncated fragment cannot turn the inside of a multiline comment/string into code.
    inner = SimpleNamespace(start=6 if language == "python" else 9, lines=["    delete_order(order)"])
    assert matching_offsets(inner, "delete_order(order)", lines) == []


@pytest.mark.parametrize("prompt,second", [
    ("画中文业务流程图，不要结构图", "B"),
    ("画中文业务流程图，展示调用服务的过程", "B"),
    ("画中文业务流程图，不要函数调用图", "P"),
    ("画中文业务流程图", "P"),
])
def test_business_prompt_and_reused_id_keep_valid_references(monkeypatch, prompt, second):
    code = "def checkout(order):\n    validate_order(order)\n    return save_order(order)"
    snapshot = AnalysisContextSnapshot(
        (SourceFileContext(1, "store.py", "python", 3, "hash"),),
        (SymbolContext(1, 1, "checkout", "function", "checkout", 1, 3, "def checkout(order):"),),
        (CodeChunkContext(1, 1, "module", None, 1, 3, code),),
        "v1",
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "test-only")
    reply = f"""flowchart TD
A["校验订单"]
{second}["创建订单"]
A --> {second}
%% source A S1 | validate_order(order)
%% source {second} S1 | save_order(order)"""
    monkeypatch.setattr(LLMProvider, "chat", lambda self, *args, **kwargs: reply)
    result = AgentOrchestrator(settings).run_analysis(
        "购物", prompt, scope_paths=["store.py"], snapshot=snapshot,
    )
    assert result.generation_mode == "business"
    assert result.node_mapping["A"]["reference_line"] == 2
    assert result.node_mapping[second]["reference_line"] == 3
    assert result.node_mapping[second]["object_label"] == "创建订单"


def test_explicit_structural_requests_are_preserved():
    assert _requested_structure("生成函数调用图") == (True, True)
    assert _requested_structure("Show a call graph") == (True, True)
    assert _requested_structure("不需要业务图，画代码结构图") == (False, True)


def test_generic_vue_matches_do_not_displace_named_backend_function():
    from app.agents.context_builder import build_code_context

    vue = ['<template>', '<button @click="submitOrder">提交</button>']
    vue.extend(f'<button @click="link{i}">其他</button>' for i in range(60))
    vue.extend(['</template>', '<script setup>', 'function submitOrder() {}', '</script>'])
    py = "def create_order():\n    return save_order()"
    files = [SourceFileContext(1, "Form.vue", "vue", len(vue), "a"),
             SourceFileContext(2, "api.py", "python", 2, "b")]
    symbols = [SymbolContext(1, 1, "submitOrder", "function", "submitOrder", 65, 65, ""),
               SymbolContext(2, 2, "create_order", "function", "create_order", 1, 2, "")]
    chunks = [CodeChunkContext(1, 1, "module", None, 1, len(vue), "\n".join(vue)),
              CodeChunkContext(2, 2, "module", None, 1, 2, py)]
    context = build_code_context(files, symbols, chunks, "Vue @click submitOrder create_order", 1000)
    assert '@click="submitOrder"' in context
    assert "function submitOrder()" in context and "return save_order()" in context


def test_only_actual_event_attributes_can_link_to_template_source():
    code = """<template>
  <button title="示例 @click='deleteOrder()'" @click="check()">校验</button>
  <Button disabled
    title='示例 v-on:save="deleteOrder()"'
    @[action].stop="submitOrder()"
    v-on:[event]="run('deleteOrder()')" />
</template>"""
    visible = executable_lines("vue", code)
    fragment = SimpleNamespace(start=1, lines=code.splitlines())
    assert matching_offsets(fragment, "deleteOrder()", visible) == []
    assert matching_offsets(fragment, "@click='deleteOrder()'", visible) == []
    assert matching_offsets(fragment, "check()", visible) == [1]
    assert matching_offsets(fragment, fragment.lines[1], visible) == [1]
    assert matching_offsets(fragment, "submitOrder()", visible) == [4]
    assert matching_offsets(fragment, "run('deleteOrder()')", visible) == [5]


@pytest.mark.parametrize("source", [
    "function f(){return 1; pay()}",
    "function f(){throw Error(); pay()}",
    "function f(){if(ok){return 1}else{return 2} pay()}",
    "function f(){if(false){pay()}}",
])
def test_dead_script_calls_are_not_action_evidence(source):
    for language, code in (("typescript", source), ("vue", "<script setup>" + source + "</script>")):
        mask = executable_lines(language, code)
        fragment = SimpleNamespace(start=1, lines=[code])
        assert not matching_offsets(fragment, "pay()", mask)
    live = "function f(){if(ok)return 1; pay()}"
    assert matching_offsets(SimpleNamespace(start=1, lines=[live]), "pay()", executable_lines("typescript", live)) == [0]


@pytest.mark.parametrize("path,lang,code,note", [
    ("pay.py", "python", "def run():\n    return False; pay()", "return False; pay()"),
    ("pay.py", "python", 'logger.info("pay()")', 'logger.info("pay()")'),
    ("pay.ts", "typescript", 'const label="pay()"; run()', 'const label="pay()"'),
    ("pay.vue", "vue", '<template><button title="pay()" @click="open()"/></template>',
     '<button title="pay()" @click="open()"/>'),
])
def test_wider_excerpt_cannot_certify_a_masked_action(path, lang, code, note):
    from app.agents.context_builder import Fragment

    lines = tuple(code.splitlines())
    result = AgentOrchestrator()._business_sources(
        'flowchart TD\nA["支付"]', {"A": [("S1", note, "")]},
        {"S1": Fragment(path, "", 1, lines, ())}, [SourceFileContext(1, path, lang, len(lines), "hash")],
        [], [CodeChunkContext(1, 1, "module", None, 1, len(lines), code)], {},
    )
    assert "A" not in result


@pytest.mark.parametrize("lang,source,excerpt,live", [
    ("typescript", "function go(){while(true){return} pay()}", "pay()", False),
    ("typescript", "function go(){if(!false)return; pay()}", "pay()", False),
    ("typescript", "false && ok && pay()", "pay()", False),
    ("typescript", "true || ok || pay()", "pay()", False),
    ("typescript", "0 ?? pay()", "pay()", False),
    ("typescript", "null ?? pay()", "pay()", True),
    ("typescript", "let a = 1 || pay()", "pay()", False),
    ("typescript", "let a = true && pay()", "pay()", True),
    ("typescript", "let a = !true ? pay() : other()", "pay()", False),
    ("typescript", "const msg = \"pay (user)\"", "const msg = \"pay (user)\"", False),
    ("typescript", "flag && pay<User>()", "flag && pay<User>()", True),
    ("typescript", "function f(){return; obj?.pay?.<User>()}", "return; obj?.pay?.<User>()", False),
    ("typescript", "const run=() => { throw Error(); process?.<User>() }", "throw Error(); process?.<User>()", False),
    ("typescript", "function go(flag){while(true){if(flag) break;return} pay()}", "pay()", True),
    ("typescript", "const send = () => save(\"订单()\")", "save(\"订单()\")", True),
    ("typescript", "const send = () => save(\"Order(default)\")", "save(\"Order(default)\")", True),
    ("python", "def run():\n    if not False: return\n    pay()", "pay()", False),
    ("python", "def run():\n    while True:\n        return\n    pay()", "pay()", False),
    ("python", "def run():\n    while True:\n        break\n    pay()", "pay()", True),
    ("python", "def run():\n    if False and ok: pay()", "pay()", False),
    ("python", "def run():\n    if not True: pay()", "pay()", False),
    ("python", "def run():\n    match x:\n        case _: return\n    pay()", "pay()", False),
    ("vue", "<template><button v-if=\"!true\" @click=\"pay()\"/></template>", "pay()", False),
    ("vue", "<template><button v-if=\"false &amp;&amp; flag\" @click=\"pay()\"/></template>", "pay()", False),
    ("vue", "<template><button @click=\"pay(); return; save()\"/></template>", "save()", False),
    ("vue", "<template><button @click=\"flag &amp;&amp; pay()\">保存</button></template>", "pay()", True),
    ("typescript", "function f(){try{return 1}finally{cleanup()} pay()}", "pay()", False),
    ("typescript", "function f(x){switch(x){case 1:return; default:throw Error()} pay()}", "pay()", False),
    ("typescript", "function f(x){switch(x){case 1:break;default:return} pay()}", "pay()", True),
    ("typescript", "function f(x,b){switch(x){case 1:if(b)break;return;default:return} pay()}", "pay()", True),
    ("typescript", "function f(x){switch(x){case 1:return;pay();default:return}}", "pay()", False),
    ("typescript", "false && pay()", "pay()", False),
    ("typescript", "true || pay()", "pay()", False),
    ("typescript", "false ? pay() : go()", "pay()", False),
    ("typescript", "flag && pay()", "pay()", True),
    ("typescript", "function f(){return 1; pay?.()}", "return 1; pay?.()", False),
    ("typescript", "function f(){return 1; pay<User>()}", "return 1; pay<User>()", False),
    ("typescript", 'const label="pay<User>()"', 'const label="pay<User>()"', False),
    ("typescript", 'const label="pay?.()"', 'const label="pay?.()"', False),
    ("typescript", 'const label="pay()"', 'const label="pay()"', False),
    ("typescript", 'const label="提交订单 (立即)"; open()', 'const label="提交订单 (立即)"; open()', True),
    ("typescript", 'const v = save("订单(默认)")', 'save("订单(默认)")', True),
    ("typescript", 'save("Order (default)")', 'save("Order (default)")', True),
    ("typescript", 'log("pay ( )")', 'log("pay ( )")', False),
    ("typescript", 'if (flag) { return; pay (arg) }', 'return; pay (arg)', False),
    ("python", 'print(f"数量 {pay()}")', 'print(f"数量 {pay()}")', True),
    ("python", 'print(f"仅文字 pay()")', 'print(f"仅文字 pay()")', False),
    ("typescript", 'call<string>("订单(默认)")', 'call<string>("订单(默认)")', True),
    ("typescript", "pay?.()", "pay?.()", True),
    ("python", "def f():\n    if True: return 0\n    pay()", "pay()", False),
    ("python", "def f():\n    try: return 0\n    finally: cleanup()\n    pay()", "pay()", False),
    ("python", "def f():\n    while False: pay()", "pay()", False),
    ("python", 'save("订单(默认)")', 'save("订单(默认)")', True),
    ("vue", '<template><button @click="false && pay()"/></template>', "pay()", False),
    ("vue", '<template><button v-if="(false)" @click="pay()"/></template>', "pay()", False),
    ("vue", '<template><i v-if="((true))"/><button v-else @click="pay()"/></template>', "pay()", False),
    ("vue", '<template><button @click="pay(\'订单(默认)\')"/></template>', "pay('订单(默认)')", True),
])
def test_citations_check_only_actual_reachable_calls(lang, source, excerpt, live):
    from app.agents.context_builder import Fragment
    path = {"typescript": "m.ts", "python": "m.py", "vue": "m.vue"}[lang]
    fragment = Fragment(path, "", 1, tuple(source.splitlines()), ())
    mask = executable_lines(lang, source, path)
    assert bool(matching_offsets(fragment, excerpt, mask, require_live_calls=True)) == live
