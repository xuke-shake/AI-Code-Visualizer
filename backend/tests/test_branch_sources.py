"""Regression cases for exact scope, citations, and branch evidence."""
import re

import pytest

from app.agents.branch_sources import reconcile_branches
from app.agents.context_builder import Fragment
from app.agents.llm_provider import LLMProvider
from app.agents.orchestrator import (
    AgentOrchestrator, AnalysisContextSnapshot, CodeChunkContext, SourceFileContext, SymbolContext,
    _requested_structure,
)
from app.agents.source_matches import executable_lines, matching_offsets
from app.core.config import get_settings
from app.tools.diagram_evidence import retain_evidence, source_locations
from test_final_index_contract import create, run_task


@pytest.mark.parametrize("prompt", [
    "画一张中文业务流程图，说明模型失败时如何回退到结构图",
    "请画一张业务流程图，展示大模型失败后如何生成规则结构图",
    "请画一个业务流程图，说明失败时展示文件结构图",
    "画一张中文业务流程图，展示模型失败后用户看到结构图的过程",
    "画一张业务流程图，展示调用图表生成服务的过程",
    "结构图不用画，只要业务流程图",
    "请画业务流程图，结构图就不用了",
    "调用图不用画，画业务流程图",
    "给我画中文业务流程图，失败时沿用规则结构图",
    "画业务流程图，失败时保留原结构图",
    "画一个不包含调用图的业务流程图",
    "请画业务流程图，模型失败后展示规则结构图",
    "请画业务流程图，模型失败时沿用规则生成的结构图",
    "生成业务流程图并展示失败后回退到已有结构图的过程",
    "用业务流程图说明页面如何展示结构图",
])
def test_graphs_as_subject_not_format(prompt):
    assert _requested_structure(prompt) == (False, False)


def test_explicit_structure_request_is_not_a_fallback_action():
    assert _requested_structure("请在工作台展示结构图") == (False, True)
    assert _requested_structure("先画业务流程图，再展示规则结构图") == (False, True)


@pytest.mark.parametrize("language,code", [
    ("python", 's = f"ignored(x) {record(x)} {other(\'ignored(x)\')}"'),
    ("vue", '<script setup>const s = `ignored(x) ${record(x)} ${other("ignored(x)")}`</script>'),
    ("typescript", 'const msg = `ignored(x) ${record(x)}`'),
])
def test_interpolations_only(language, code):
    f = Fragment("example", "test", 1, (code,), ())
    mask = executable_lines(language, code)
    assert matching_offsets(f, "record(x)", mask) == [0]
    if "`" in code:
        literal = code[code.index("`"):code.rindex("`") + 1]
        assert matching_offsets(f, literal, mask) == [0]
    assert not matching_offsets(f, "ignored(x)", mask)


CODE = """def choose():
    output = rule_view
    result = generate()
    if result:
        output = result
    else:
        log_failure()
    if not valid(output):
        output = rule_view
    return output"""
GRAPH = """flowchart TD
A["尝试生成"]
B["采用生成结果"]
C["保留规则视图"]
A -->|成功| B
A -->|失败| C"""
NOTES = """
%% source A S1 | result = generate()
%% source B S1 | output = result"""


def generate(monkeypatch, reply):
    count = len(CODE.splitlines())
    snapshot = AnalysisContextSnapshot(
        (SourceFileContext(1, "mod.py", "python", count, "a"),),
        (SymbolContext(1, 1, "choose", "function", "choose", 1, count, "def choose():"),),
        (CodeChunkContext(1, 1, "module", None, 1, count, CODE),), "v1",
    )
    settings = get_settings().model_copy(update={"llm_enabled": "model", "llm_api_key": "test-only"})
    monkeypatch.setattr(LLMProvider, "chat", lambda *_args, **_kwargs: reply)
    return AgentOrchestrator(settings).run_analysis(
        "demo", "画一张业务流程图，展示失败时如何回退到结构图", scope_paths=["mod.py"], snapshot=snapshot,
    )


@pytest.mark.parametrize("note", ["", "S1 | output = rule_view", "S1 | output = result", "S1:2 | output = rule_view"])
def test_prove_default_only_when_assignment_is_preserved(monkeypatch, note):
    result = generate(monkeypatch, GRAPH + NOTES + ("\n%% source C " + note if note else ""))
    assert result.generation_mode == "business" and result.mermaid_code.strip() == GRAPH
    node = result.node_mapping["C"]
    assert node["reference_line"] == 2 and node["guard_line"] == 4
    assert node["reference_kind"] == "retained_default"
    assert result.node_mapping["B"]["reference_line"] == 5
    original = dict(result.node_mapping, C={"unresolved": True})
    for text in (None, CODE.replace("log_failure()", "output = alternate"), CODE.replace("generate()", "other()")):
        assert reconcile_branches(GRAPH, original, lambda _: text)["C"]["unresolved"]
    assert "C" not in retain_evidence(GRAPH, GRAPH.replace("失败", "成功"), result.node_mapping)


@pytest.mark.parametrize("anchor", ["result = generate()", "if result:"])
def test_default_survives_log_and_rejects_later_validation(monkeypatch, anchor):
    reply = GRAPH + NOTES.replace("result = generate()", anchor) + """
%% source C S1:7 [记录失败] | log_failure()
%% source C S1:9 [再次校验] | output = rule_view"""
    mapping = generate(monkeypatch, reply).node_mapping
    default, log = source_locations(mapping["C"])
    assert default["reference_line"] == 2 and default["guard_line"] == 4
    assert default["reference_kind"] == "retained_default"
    assert log["reference_line"] == 7 and log["location_label"] == "记录失败"
    assert reconcile_branches(GRAPH, mapping, lambda _: CODE) == mapping
    edited = retain_evidence(GRAPH, GRAPH.replace("失败", "超时"), mapping)
    assert edited["C"] == log


def test_conflicting_support_revokes_default_but_not_log(monkeypatch):
    graph = GRAPH + '\nD["其他动作"]\nD --> A'
    notes = NOTES + "\n%% source C S1:7 [记录失败] | log_failure()"
    before = generate(monkeypatch, graph + notes).node_mapping
    assert len(source_locations(before["C"])) == 2
    after = generate(monkeypatch, graph + notes + "\n%% source D S1:3 | result = generate()").node_mapping
    assert after["A"]["unresolved"] and after["D"]["unresolved"]
    assert after["C"]["reference_line"] == 7 and "source_locations" not in after["C"]
    # Reopening an older snapshot cannot trust the stale derived location.
    stale = dict(after, C=before["C"])
    assert reconcile_branches(graph, stale, lambda _: CODE)["C"] == after["C"]


@pytest.mark.parametrize("clear,expect_default", [
    ("offer = None", True),
    ("unrelated = None", False),
    ("offer = replacement", False),
    ("offer = None; return 0", False),
    ("offer = None; offer = replacement", False),
])
def test_conditional_invalidation_before_final_choice(clear, expect_default):
    code = f"""def price():
    output = rule_price
    offer = get_offer()
    if offer:
        if expired(offer):
            {clear}
            log_expired()
    if offer:
        output = offer
    else:
        record_reason()
    return output"""
    lines = code.splitlines()

    def loc(key, label, n):
        return dict(file_id=1, symbol_id=2, file_path="price.py", file_hash="test", code_version="v1",
                    node_id=key, object_label=label, code=lines[n-1], start_line=n, end_line=n, reference_line=n)

    mapping = {"A": loc("A", "尝试生成", 5), "B": loc("B", "采用生成结果", 9),
               "C": loc("C", "保留规则视图", 11)}
    result = reconcile_branches(GRAPH, mapping, lambda _: code)
    rows = source_locations(result["C"])
    assert [r["reference_line"] for r in rows] == ([2, 11] if expect_default else [11])
    assert rows[-1] == mapping["C"]
    assert reconcile_branches(GRAPH, result, lambda _: code) == result


def test_default_rejected_when_producer_was_overwritten(monkeypatch):
    mapping = generate(monkeypatch, GRAPH + NOTES).node_mapping
    code = CODE.replace("    if result:", "    result = other()\n    if result:")
    lines = code.splitlines()
    for key, line in (("A", 3), ("B", 6)):
        mapping[key].update(start_line=line, end_line=line, reference_line=line, code=lines[line - 1])
    assert reconcile_branches(GRAPH, mapping, lambda _: code)["C"]["unresolved"]


@pytest.mark.parametrize("action", ["return replacement", "raise ValueError", "output = alternate"])
def test_no_retained_default_on_replacement_or_early_exit(action):
    code = CODE.replace("log_failure()", action)
    lines = code.splitlines()

    def ref(key, label, line):
        return dict(file_id=1, symbol_id=1, file_path="demo.py", file_hash="hash", code_version="v1",
                    node_id=key, object_label=label, start_line=line, end_line=line,
                    reference_line=line, code=lines[line - 1], unresolved=False)

    mapping = {"A": ref("A", "尝试生成", 3), "B": ref("B", "采用生成结果", 5),
               "C": {"unresolved": True}}
    assert reconcile_branches(GRAPH, mapping, lambda _: code)["C"]["unresolved"]
    mapping["C"] = ref("C", "保留规则视图", 5)
    assert reconcile_branches(GRAPH, mapping, lambda _: code)["C"]["unresolved"]
    assert not mapping["C"]["unresolved"]


@pytest.mark.parametrize("note,expected,reason", [
    ("S1:2 | output = rule_view", 2, ""),
    ("S1:9 | output = rule_view", 9, ""),
    ("S1:4 | output = rule_view", None, "指定行"),
    ("S1 | output = rule_view", None, "2 处"),
    ("S9 | output = rule_view", None, "范围"),
    ("S1:2 | output = rule_view\n%% source C S1:9 | output = rule_view", None, "多条"),
    ("S1:0 | output = rule_view", None, "格式"),
    ("S1 | output = result", None, "同一行"),
])
def test_repeated_excerpt_requires_exact_line(monkeypatch, note, expected, reason):
    code = GRAPH.replace("保留规则视图", "更新视图")
    reply = "```mermaid\n" + code + "\n```" + NOTES + "\n%% source C " + note
    result = generate(monkeypatch, reply)
    assert result.generation_mode == "business" and "%%" not in result.mermaid_code
    node = result.node_mapping["C"]
    assert node.get("reference_line") == expected
    if reason:
        assert node["unresolved"] and reason in node["reason"]


@pytest.mark.parametrize("path", ["Pay.vue", "order.ts", "order.tsx"])
def test_same_line_isolation(client, auth_header, monkeypatch, path):
    text = "function hidden() { unrelated() } function pay(order: string) { return saveOrder(order) }"
    if path.endswith(".vue"):
        text = '<script setup lang="ts">/* 中文 */ ' + text + "</script>"
    project, _ = create(client, auth_header, {path: text})
    result = run_task(client, auth_header, project)
    assert result["status"] == "success"
    if not path.endswith(".vue"):
        assert result["result_json"]["typescript_files"] == 1
    assert run_task(client, auth_header, project, "sync")["result_json"]["unchanged"]
    url = f"/api/projects/{project}"
    fns = client.get(url + "/functions", headers=auth_header).json()["data"]
    fn = next(f for f in fns if f["name"] == "pay")
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "local-only")
    prompts = []

    def reply(self, system_prompt, user_prompt):
        prompts.append(user_prompt)
        ref = re.search(r"\[(S\d+)\] --- 文件路径: .*符号: pay", user_prompt)[1]
        return (f'flowchart TD\nA["保存订单"]\nB["其他动作"]\nA --> B\n'
                f"%% source A {ref}:1 | saveOrder(order)\n%% source B {ref} | unrelated()")

    monkeypatch.setattr(LLMProvider, "chat", reply)
    for scope in (dict(function_id=fn["id"], source_revision=fn["source_revision"]),
                  {"parameters": {"selectedFunction": f"{path}::pay"}}):
        res = client.post(url + "/analysis", json={"prompt": "画业务流程图", "diagram_type": "flowchart", **scope},
                          headers=auth_header)
        assert res.status_code == 200
        assert "saveOrder(order)" in prompts[-1] and "unrelated()" not in prompts[-1]
        did = res.json()["data"]["diagram_id"]
        saved = client.get(f"/api/diagrams/{did}", headers=auth_header).json()["data"]
        nodes = saved["node_mapping_json"]
        assert nodes["A"]["symbol_id"] == fn["id"] and nodes["A"]["reference_line"] == 1
        assert "unrelated()" not in nodes["A"]["code"]
        assert nodes["B"]["unresolved"] and not nodes["B"].get("file_path")


@pytest.mark.parametrize("action", ["return alternate", "raise ValueError()", "output = replacement"])
@pytest.mark.parametrize("anchor", [2, 9])
def test_impossible_fallback_is_not_certified_by_direct_reference(monkeypatch, action, anchor):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.replace("log_failure()", action))
    note = f"\n%% source C S1:{anchor} [保留规则] | output = rule_view"
    assert generate(monkeypatch, GRAPH + NOTES + note).node_mapping["C"]["unresolved"]


def test_same_line_replacement_does_not_prove_default(monkeypatch):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.replace("generate()", "generate(); result = fake()"))
    assert generate(monkeypatch, GRAPH + NOTES).node_mapping["C"]["unresolved"]


@pytest.mark.parametrize("annotation", ["", "\n%% source C S1:2 | output = rule_view"])
def test_inverse_decision_and_presentation_only_edits_keep_valid_locations(monkeypatch, annotation):
    graph = GRAPH.replace("尝试生成", "生成失败？").replace("|成功|", "|否|").replace("|失败|", "|是|")
    mapping = generate(monkeypatch, graph + NOTES + annotation).node_mapping
    assert mapping["C"]["reference_line"] == 2 and mapping["C"]["guard_line"] == 4
    assert bool(mapping["C"].get("also_cited")) == bool(annotation)
    for code in (graph + "\n%% 仅增加备注", graph.replace("flowchart TD", "flowchart LR")):
        assert retain_evidence(graph, code, mapping)["C"] == mapping["C"]


def test_literal_warning_markers_do_not_change_context_status(monkeypatch):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE + "  # 上下文省略 证据不足")
    result = generate(monkeypatch, GRAPH + NOTES)
    assert "上下文已省略" not in result.reason and "目标代码证据不足" not in result.reason


@pytest.mark.parametrize("text", [
    "用业务流程图展示大模型调用失败后，系统自动展示规则结构图的过程",
    "画业务流程图，失败后改用规则结构图",
    "生成项目业务流程图，包含用户点击生成结构图按钮的步骤",
    "画一张业务流程图，展示失败时怎么生成规则结构图",
])
def test_workflow_not_structure(text):
    assert _requested_structure(text) == (False, False)


@pytest.mark.parametrize("yes,no,title", [
    ('"成功"', '"失败或回退"', '生成有效？'),
    ('否', '是', '生成失败了吗？'),
    ('成功', '校验失败', '生成有效？'),
])
def test_quoted_compound_or_inverted_choice(monkeypatch, yes, no, title):
    graph = GRAPH.replace('尝试生成', title).replace('|成功|', f'|{yes}|').replace('|失败|', f'|{no}|')
    mapping = generate(monkeypatch, graph + NOTES + "\n%% source C S1:9 | output = rule_view").node_mapping
    assert [r["reference_line"] for r in source_locations(mapping["C"])] == [2]


@pytest.mark.parametrize("tail", ["output = alternate\n    return output", "return alternate"])
@pytest.mark.parametrize("direct", [True, False])
def test_do_not_prove_discarded_output(monkeypatch, tail, direct):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.split("if not valid")[0] + tail)
    notes = NOTES + ("\n%% source C S1:2 | output = rule_view" if direct else "")
    assert generate(monkeypatch, GRAPH + notes).node_mapping["C"]["unresolved"]


def test_exit_from_both_arms_invalidates_default_and_dead_code(monkeypatch):
    code = CODE.replace("log_failure()", "if flag: return alt\n        else: raise ValueError()")
    monkeypatch.setitem(generate.__globals__, "CODE", code)
    out = generate(monkeypatch, GRAPH + NOTES + "\n%% source C S1:2 | output = rule_view")
    assert out.node_mapping["C"]["unresolved"]
    src = "def work():\n    return 0\n    payNow()\n\ndef real():\n    payNow()"
    frag = Fragment("file.py", "function", 1, tuple(src.splitlines()), ())
    assert matching_offsets(frag, "payNow()", executable_lines("python", src)) == [5]


def test_activation_gate_and_secondary_validation_are_not_final_choice(monkeypatch):
    code = """def choose():
    output = rule_view
    if enabled and ready:
        result, issue = generate()
        if result:
            if another_mode or not has_sources:
                if too_big:
                    issue = "large"
                if invalid or issue:
                    result = None
        if result:
            output = result
        else:
            reason = "fallback"
    return output"""
    monkeypatch.setitem(generate.__globals__, "CODE", code)
    graph = GRAPH.replace('A["尝试生成"]', 'A{"生成有效？"}')
    notes = """
%% source A S1:3 | if enabled and ready:
%% source A S1:8 | issue = "large"
%% source A S1:9 | if invalid or issue:
%% source B S1:12 | output = result
%% source C S1:14 | reason = "fallback" """
    rows = generate(monkeypatch, graph + notes).node_mapping
    assert [r["reference_line"] for r in source_locations(rows["A"])] == [11, 3]
    assert rows["A"]["reference_kind"] == "branch_guard"
    assert source_locations(rows["A"])[1]["evidence_role"] == "precondition"
    assert [r["reference_line"] for r in source_locations(rows["C"])] == [2, 14]
    assert rows["C"]["guard_line"] == 11
    assert source_locations(rows["C"])[1]["evidence_role"] == "notice"
    assert reconcile_branches(graph, rows, lambda _: code) == rows
    assert retain_evidence(graph, graph + '\nD["附录"]', rows)["A"] == rows["A"]
    no_gate = notes.replace("%% source A S1:3 | if enabled and ready:", "")
    result = generate(monkeypatch, graph + no_gate).node_mapping
    assert result["C"]["reference_line"] == 14
    only_check = no_gate.split("%% source A S1:8")[0] + "%% source A S1:5 | if result:\n%% source B S1:12 | output = result"
    recovered = generate(monkeypatch, graph + only_check).node_mapping
    assert recovered["A"]["reference_line"] == 11
    assert source_locations(recovered["A"])[1]["evidence_role"] == "secondary_check"
    assert recovered["C"]["reference_line"] == 2 and recovered["C"]["guard_line"] == 11
    assert reconcile_branches(graph, recovered, lambda _: code) == recovered


@pytest.mark.parametrize("tail", [
    "log(output)\n    output = other\n    return output",
    "if enabled:\n        output = a\n    else:\n        output = b\n    return output",
    "if True:\n        output = other\n    return output",
    "try:\n        return alternate\n    finally:\n        cleanup()",
    "raise RuntimeError(output)",
])
def test_default_depends_on_final_result(monkeypatch, tail):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.split("if not valid")[0] + tail)
    reply = GRAPH + NOTES + "\n%% source C S1:2 | output = rule_view"
    assert generate(monkeypatch, reply).node_mapping["C"]["unresolved"]


@pytest.mark.parametrize("body,keep", [
    ("return output", True),
    ("if flag: return output\n        else: return output", True),
    ("if flag: output = other\n        else: output = extra", False),
    ("if True: return alternate", False),
])
def test_direct_and_derived_defaults_agree(monkeypatch, body, keep):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.replace("log_failure()", body))
    reply = GRAPH + NOTES + "\n%% source C S1:2 | output = rule_view"
    item = generate(monkeypatch, reply).node_mapping['C']
    if keep:
        assert item["reference_line"] == 2 and item["also_cited"] and item["guard_line"] == 4
    else:
        assert item["unresolved"]


@pytest.mark.parametrize("title,negative", [
    ("生成不成功？", True), ("未成功？", True), ("大模型调用异常？", True),
    ("生成失败了吗？", True), ("是否成功？", False), ("不是失败？", False), ("没有失败？", False),
])
def test_question_polarity(title, negative):
    from app.agents.branch_sources import _choices
    from app.tools.diagram_evidence import read_graph

    text = GRAPH.replace("尝试生成", title).replace("|成功|", "|是|").replace("|失败|", "|否|")
    assert list(_choices(read_graph(text))) == [("A", "C", "B") if negative else ("A", "B", "C")]


@pytest.mark.parametrize("prompt", [
    "画业务流程图，如果大模型失败，就显示规则结构图",
    "请画业务流程图，模型失败时页面会改为显示规则结构图",
    "画一张业务流程图，描述用户点击“生成结构图”按钮的过程",
    "展示业务流程图，失败时系统自动展示原先的结构图",
])
def test_workflow_including_structural_outputs(prompt):
    assert _requested_structure(prompt) == (False, False)
    assert _requested_structure(prompt + "，再画一张结构图") == (False, True)


@pytest.mark.parametrize("tail", [
    "with context():\n        output = other\n    return output",
    "log(output := other)\n    return output",
    "return len(output)",
    "return bool(output)",
    "return convert(output)",
    "if result:\n        return output\n    return other",
    "if not result:\n        return other\n    return output",
    "return output if result else other",
])
@pytest.mark.parametrize("direct", [True, False])
def test_failure_must_return_the_actual_default(monkeypatch, tail, direct):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.split("if not valid")[0] + tail)
    note = "\n%% source C S1:2 | output = rule_view" if direct else ""
    assert generate(monkeypatch, GRAPH + NOTES + note).node_mapping["C"]["unresolved"]


@pytest.mark.parametrize("final,keep", [
    ("return other", False), ("output = other", False), ("cleanup()", True),
])
def test_enclosing_finally_is_checked_before_return(monkeypatch, final, keep):
    from textwrap import indent

    body = CODE.split("if not valid")[0].split("\n", 1)[1].rstrip()
    text = "def choose():\n    try:\n" + indent(body, "    ") + "\n    finally:\n        " + final + "\n    return output"
    monkeypatch.setitem(generate.__globals__, "CODE", text)
    row = generate(monkeypatch, GRAPH + NOTES + "\n%% source C S1:3 | output = rule_view").node_mapping["C"]
    assert bool(row.get("unresolved")) != keep


def test_finally_return_overrides_failure_return(monkeypatch):
    from textwrap import indent

    body = CODE.split("if not valid")[0].split("\n", 1)[1] + "return output"
    monkeypatch.setitem(generate.__globals__, "CODE",
                        "def choose():\n    try:\n" + indent(body, "    ") + "\n    finally:\n        return other")
    assert generate(monkeypatch, GRAPH + NOTES).node_mapping["C"]["unresolved"]


@pytest.mark.parametrize("replacement", ["output = other", "output = build()", "if True: output = other"])
def test_direct_old_default_rejected_on_prior_write(monkeypatch, replacement):
    code = CODE.replace("result = generate()", replacement + "\n    result = generate()")
    monkeypatch.setitem(generate.__globals__, "CODE", code)
    row = generate(monkeypatch, GRAPH + NOTES + "\n%% source C S1:2 | output = rule_view").node_mapping["C"]
    assert row["unresolved"]


@pytest.mark.parametrize("text", ["大模型是不是失败了？", "大模型是否返回空结果？", "大模型生成是否未通过校验？",
                                  "大模型是否发生了错误？", "大模型没有生成有效结果？"])
def test_negative_business_decisions(monkeypatch, text):
    g = GRAPH.replace('A["尝试生成"]', 'A{"' + text + '"}').replace("|成功|", "|否|").replace("|失败|", "|是|")
    rows = generate(monkeypatch, g + NOTES).node_mapping
    assert rows["A"]["reference_line"] == 4
    assert rows["C"]["reference_line"] == 2


@pytest.mark.parametrize("prompt", [
    "请画一个业务流程图，模型失败时，显示结构图",
    "请画一个业务流程图，模型失败时，改为显示结构图",
    "请用中文画流程图，展示模型失败时显示结构图的过程",
    "请画一个业务流程图，说明模型失败后如何展示规则生成的结构图",
    "请用业务流程图展示用户点击“查看结构图”后的流程",
    "请画业务流程图，失败时走结构图分支",
])
def test_action_in_workflow_does_not_switch_diagram_kind(prompt):
    assert _requested_structure(prompt) == (False, False)
    assert _requested_structure(prompt + "，再画一张结构图") == (False, True)


def test_fallback_message_stays_auxiliary_without_a_matched_pair(monkeypatch):
    monkeypatch.setitem(generate.__globals__, "CODE", CODE.replace("log_failure()", 'reason = "回退为结构图"'))
    notice = '\n%% source C S1 | reason = "回退为结构图"'
    partial = generate(monkeypatch, GRAPH + NOTES.split("\n%% source B")[0] + notice)
    assert partial.node_mapping["C"]["evidence_role"] == "notice"
    assert generate(monkeypatch, GRAPH + notice).generation_mode == "structural_fallback"


def test_conditional_status_in_async_submission_is_not_completion():
    from app.tools.diagram_evidence import pack_locations
    graph = 'flowchart TD\nA["申请处理"]'
    def site(n, text, label):
        return dict(node_id="A", object_label="申请处理", file_path="ui.ts", file_id=1,
                    file_hash="x", code_version="v", start_line=n, end_line=n, code=text,
                    reference_line=n, location_label=label)
    start = site(1, 'await actions.submit("async")', "提交任务")
    status = site(2, "x.status = response.status === 'success' ? 'ready' : 'running'", "成功后任务就绪")
    done = site(3, "x.status = 'ready'", "成功后任务就绪")
    original = {"A": pack_locations([start, status, done])}
    checked = reconcile_branches(graph, original, lambda _: None)
    one, condition, complete = source_locations(checked["A"])
    assert one == start and complete == done
    assert condition["evidence_role"] == "condition" and "提交" in condition["location_label"]
    assert "成功后" not in condition["location_label"]
    assert source_locations(original["A"])[1] == status
    assert reconcile_branches(graph, checked, lambda _: None) == checked
    assert reconcile_branches(graph, {"A": status}, lambda _: None)["A"] == status


@pytest.mark.parametrize("tail", [
    "if result and ready:\n        return output\n    return other",
    "if not result or flag:\n        return other\n    return output",
    "if bool(result):\n        return output\n    return other",
    "if result:\n        result = new()\n    if result:\n        return output\n    return other",
    "while True:\n        return other\n    return output",
    "match result:\n        case _:\n            return other\n    return output",
    "try:\n        output = alternate\n    except Exception:\n        pass\n    return output",
    "def unrelated():\n        result = True\n    if result: return output\n    return other",
])
def test_compound_or_terminating_failure_cannot_prove_default(tail):
    import ast
    from app.agents.branch_sources import _failure_reaches_output

    tree = ast.parse(CODE.split("if not valid")[0] + tail)
    parents = {child: p for p in ast.walk(tree) for child in ast.iter_child_nodes(p)}
    assert not _failure_reaches_output(parents, tree.body[0].body[2], "output")


@pytest.mark.parametrize("condition", [
    "没有返回结果？", "调用有没有失败？", "模型有无报错？", "结果为空吗？", "大模型输出是否为空？",
    "模型是不是未能通过校验？", "未生成有效的结果？", "生成失败了没？", "大模型有没有返回空结果？",
])
def test_negative_outcome_words(condition):
    test_question_polarity(condition, True)


@pytest.mark.parametrize("condition", [
    "没有失败？", "大模型是否没有出错？", "没有超时吗？", "大模型输出不为空？", "有没有生成有效的结果？",
])
def test_positive_outcome_words(condition):
    test_question_polarity(condition, False)


@pytest.mark.parametrize("clause", [
    "包含用户点击“重新生成结构图”后的操作", "失败时，给用户展示结构图", "若生成失败，应显示结构图",
    "说明失败时如何回退并展示规则结构图", "模型不可用时，默认显示代码结构图", "点击「显示调用关系」后发生的操作",
])
def test_business_context_is_not_an_output_format(clause):
    test_workflow_including_structural_outputs("请画业务流程图，" + clause)


def test_implicit_else_and_annotated_default(monkeypatch):
    src = CODE.replace("output = rule_view", "output: str = rule_view", 1).replace("    else:\n        log_failure()\n", "")
    monkeypatch.setitem(generate.__globals__, "CODE", src)
    result = generate(monkeypatch, GRAPH + NOTES).node_mapping["C"]
    assert result.get("reference_line") == 2 and result.get("guard_line") == 4
