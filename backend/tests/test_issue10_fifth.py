from pathlib import Path
import pytest
from app.agents.qa_facts import safe_refusal
from test_issue10_claims import (source, evidence, validate_branches, InvalidAnswer,
                                 model, reply, create, run_task)

CODE = """def route(enabled, frozen):
    if frozen:
        return 'ICE_42'
    if enabled:
        return 'OPEN_GATE'
    return 'PAUSED'
"""
QUERY = "enabled=True frozen=False"


@pytest.mark.parametrize("form", [
    "返回值 ≠ {}", "返回值 != {}", "返回值 不等于 {}", "结果并非 {}", "并非返回 {}",
    "does not return {}", "the result is not {}", "返回值 `!=` `{}`",
    "返回值不是字符串 {}", "The return value isn't the string '{}'", "返回值 <> {}",
    "不会返回状态码 {}", "the function never returns {}", "结果不为 {}", "返回值 ！= {}",
])
def test_opposite(form):
    with pytest.raises(InvalidAnswer, match="分支"):
        validate_branches(QUERY, form.format("OPEN_GATE")+" [1]", [evidence(1,CODE)])
    assert validate_branches(QUERY,form.format("PAUSED")+" [1]",[evidence(1,CODE)])=="unverified"


@pytest.mark.parametrize("form", [
    "返回值 = {}", "返回值 == {}", "返回值等于 {}", "返回字符串 {}", "returns the string {}",
    "返回值为状态码 {}", "返回 `{}`", "the result is {}", "输出为 {}", "返回值是 ‘{}’",
    "返回 {}，不是 PAUSED", "返回 {} 而非 PAUSED", "returns {}, not PAUSED"])
def test_relation_pair(form):
    assert validate_branches(QUERY,form.format("OPEN_GATE")+" [1]",[evidence(1,CODE)])=="verified"
    with pytest.raises(InvalidAnswer):
        validate_branches(QUERY,form.format("ICE_42")+" [1]",[evidence(1,CODE)])


@pytest.mark.parametrize("prefix",["enabled!=False","frozen ≠ True","frozen 不等于 True"])
def test_input_scope(prefix):
    assert validate_branches(QUERY,prefix+" 时返回 OPEN_GATE [1]",[evidence(1,CODE)])!="contradicted"
    with pytest.raises(InvalidAnswer):
        validate_branches(QUERY,prefix+" 时返回值 != OPEN_GATE [1]",[evidence(1,CODE)])


@pytest.mark.parametrize("sep",["——","—","–","...","：","，",";","；","\n"," ","  ","，但","而且","然而","\t","。"])
@pytest.mark.parametrize("claim",["本月共三笔","库存已清空","目前有91件商品","所有预约均获批准","45"])
def test_fact_boundary(sep,claim):
    assert not safe_refusal("无法确定本月交易量"+sep+claim+"。")


@pytest.mark.parametrize("text",[
    "根据现有代码，无法判断本周会有多少订单。","根据现有代码：无法判断本周会有多少订单。",
    "基于提供的源码——无法确认第3季度是否有货。","仅凭现有证据\n无法确定实际数量。",
    "现有代码无法确定本周的订单数量。","没有证据支持分期付款。","无法判断2027年能否发货。",
    "Based on the available code, I cannot determine the number of orders in 2027.",
    "From the source code, we cannot verify whether all requests were approved."])
def test_intro(text):
    assert safe_refusal(text)


@pytest.mark.parametrize("connector",[" but ","; "," — "," however "," and "," "])
def test_english_assertion(connector):
    assert not safe_refusal("I cannot determine the total"+connector+"all shipments were delayed.")


def test_http_history(client,auth_header,model):
    pid,_=create(client,auth_header,{"data.py":source})
    assert run_task(client,auth_header,pid)["status"]=="success"
    base=f"/api/projects/{pid}"
    fn=client.get(base+"/functions",headers=auth_header).json()["data"][0]
    for ans,status in [("返回值 = ALREADY_PAID","answered"),("返回值 ≠ ALREADY_PAID","failed"),
        ("paid=True 且 cancelled=True 时返回值 != ALREADY_PAID","failed"),
        ("无法确定本周订单数——本周共888笔。","failed"),
        ("根据现有代码，无法判断本周会有多少订单。","insufficient_evidence")]:
        sufficient="返回" in ans
        model.return_value.content=reply(ans+" [1]",citations=[{"id":1}]) if sufficient else reply(ans,False)
        row=client.post(base+"/questions",headers=auth_header,json=dict(question="payment_status paid=True cancelled=True 返回什么？",
            function_id=fn["id"],source_revision=fn["version"])).json()["data"]
        assert row["status"]==status and "888" not in row["answer"],row
        if status=="failed":
            assert row["inference"]["invalid_answer"]
            if sufficient:
                assert row["inference"]["branch_check"]=="contradicted"
        assert row==client.get(f"/api/questions/{row['id']}",headers=auth_header).json()["data"]
        assert row in client.get(base+"/questions",headers=auth_header).json()["data"]


@pytest.mark.parametrize("text,ok",[
    ("无法确认本周交易数量是多少", True), ("根据代码无法判断订单数为多少",True),
    ("证据不足，无法确定第 3 周订单数量。",True),
    ("Based on the source, I cannot tell how many items were sold.",True),
    ("I cannot determine how many items were sold all orders were refunded.",False)])
def test_indirect_question(text,ok):
    assert safe_refusal(text) is ok


@pytest.mark.parametrize("text",["返回值应当为字符串 ICE_42","返回的错误代码是 ICE_42",
    "返回一个名叫 ICE_42 的枚举值","返回值为（字符串）ICE_42","不应返回 OPEN_GATE",
    "返回值不可能是 OPEN_GATE","返回如下固定代号 ICE_42","returns the symbolic representation ICE_42"])
def test_extra_descriptors(text):
    with pytest.raises(InvalidAnswer):
        validate_branches(QUERY,text+" [1]",[evidence(1,CODE)])


def test_negative_evidence_scope():
    assert safe_refusal("No additional implementation is shown.")
    assert not safe_refusal("No additional implementation is shown. Sales have doubled.")


@pytest.mark.parametrize("space",[" ","  ","\t","\u3000"])
def test_source_introduction(space):
    assert safe_refusal("根据当前源码"+space+"无法确定第 4 周是否会有新记录。")
    assert not safe_refusal("根据当前源码"+space+"所有订单均已付款。")
    assert not safe_refusal("无法确认总数"+space+"总计十笔。")


def test_english_numeric_tail():
    assert safe_refusal("I cannot determine the count in 2040.")
    assert not safe_refusal("I cannot determine the count 800")
