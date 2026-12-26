"""Business nodes can carry several independently verified source locations."""
import re

from app.agents.llm_provider import LLMProvider
from app.agents.orchestrator import (
    AgentOrchestrator, AnalysisContextSnapshot, CodeChunkContext, SourceFileContext, SymbolContext,
)
from app.core.config import get_settings
from app.tools.diagram_evidence import read_graph, retain_evidence, source_locations


def render(monkeypatch, notes):
    py = "def purchase():\n    check_stock()\n    reserve()\n    return confirm()"
    ui = '<template><button @click="pay()">支付</button></template>'
    snapshot = AnalysisContextSnapshot(
        (SourceFileContext(1, "checkout.py", "python", 4, "a"),
         SourceFileContext(2, "Pay.vue", "vue", 1, "b")),
        (SymbolContext(1, 1, "purchase", "function", "purchase", 1, 4, "def purchase():"),),
        (CodeChunkContext(1, 1, "module", None, 1, 4, py),
         CodeChunkContext(2, 2, "module", None, 1, 1, ui)), "r1",
    )
    settings = get_settings().model_copy(update={"llm_enabled": "model", "llm_api_key": "offline"})

    def reply(self, system_prompt, user_prompt):
        ids = {path: ref for ref, path in re.findall(r"\[(S\d+)\] --- 文件路径: (\S+)", user_prompt)}
        return ('flowchart TD\nA["支付订单"]\nB["确认结果"]\nA --> B\n' +
                notes.format(py=ids["checkout.py"], ui=ids["Pay.vue"]))

    monkeypatch.setattr(LLMProvider, "chat", reply)
    return AgentOrchestrator(settings).run_analysis(
        "demo", "画出中文业务流程图", scope_paths=["checkout.py", "Pay.vue"], snapshot=snapshot,
    )


def test_frontend_and_backend_on_one_node(monkeypatch):
    answer = render(monkeypatch, """%% source A {ui} [点击支付] | pay()
%% source A {py}:2 [核对库存] | check_stock()
%% source A {py} [预留库存] | reserve()
%% source A {py}:1 | reserve()
%% source A S99999 | cannot_read()
%% source A {py} | not_in_this_scope()""")
    assert answer.generation_mode == "business" and "%%" not in answer.mermaid_code
    node = answer.node_mapping["A"]
    items = source_locations(node)
    assert node["file_path"] == "Pay.vue" and node["reference_line"] == 1
    assert [(i["location_label"], i["reference_line"]) for i in items] == [
        ("点击支付", 1), ("核对库存", 2), ("预留库存", 3),
    ]
    assert items[1]["symbol_id"] == 1 and items[1]["file_path"] == "checkout.py"
    assert all(i["code_version"] == "r1" and i["node_id"] == "A" and "source_locations" not in i for i in items)
    assert items[0] == {k: v for k, v in node.items() if k != "source_locations"}
    code = answer.mermaid_code
    assert "A" not in retain_evidence(code, code.replace("支付订单", "取消订单"), answer.node_mapping)
    same = retain_evidence(code, code.replace("确认结果", "展示结果"), answer.node_mapping)
    assert len(source_locations(same["A"])) == 3


def test_repeated_excerpt_does_not_erase_independent_sites(monkeypatch):
    answer = render(monkeypatch, """%% source A {py} | reserve()
%% source A {py} | check_stock()
%% source A {py} | reserve()
%% source A {ui} | pay()""")
    sites = source_locations(answer.node_mapping["A"])
    assert [(i["file_path"], i["reference_line"]) for i in sites] == [("checkout.py", 2), ("Pay.vue", 1)]


def test_drop_only_the_conflicting_anchors(monkeypatch):
    answer = render(monkeypatch, """%% source A {py}:2 | check_stock()
%% source A {py}:3 | reserve()
%% source B {py}:2 | check_stock()
%% source B {py}:4 | confirm()""")
    left, right = [answer.node_mapping[n] for n in ("A", "B")]
    assert left["reference_line"] == 3 and right["reference_line"] == 4
    assert all("source_locations" not in i for i in (left, right))


def test_edit_keeps_independent_evidence_beside_inferred_default(monkeypatch):
    from test_branch_sources import GRAPH, NOTES, generate

    answer = generate(monkeypatch, GRAPH + NOTES + """
%% source C S1:2 [预设规则图] | output = rule_view
%% source C S1:7 [记录失败] | log_failure()""")
    default, log = source_locations(answer.node_mapping["C"])
    assert default["reference_kind"] == "retained_default"
    assert default["location_label"] == "预设规则图"
    edited = retain_evidence(GRAPH, GRAPH + '\nD["结束"]', answer.node_mapping)
    assert source_locations(edited["C"]) == [default, log]
    assert default["also_cited"]
    edited = retain_evidence(GRAPH, GRAPH.replace("|失败|", "|超时|"), answer.node_mapping)
    assert edited["C"] == log and log["reference_line"] == 7


def test_bad_auxiliary_site_does_not_replace_the_primary(monkeypatch):
    answer = render(monkeypatch, """%% source A {py} | reserve()
%% source A {py} | check_stock()""")
    primary = answer.node_mapping["A"]
    sites = primary["source_locations"]
    for fields in (dict(code_version="old"), dict(node_id="B"), dict(reference_line=100),
                   dict(code="bad"), dict(unresolved=True), dict(object_label="not this step")):
        candidate = dict(primary, source_locations=[sites[0], dict(sites[1], **fields)])
        assert source_locations(candidate) == sites[:1]
    assert read_graph(answer.mermaid_code).object_signatures()["A"][0] == "支付订单"
