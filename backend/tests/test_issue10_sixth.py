"""Sixth review. Expected outcomes are defined here, not by the parser."""
import pytest
from test_issue10_claims import model, create, run_task, reply, evidence, source, validate_branches, InvalidAnswer
from app.agents.qa_facts import safe_refusal


@pytest.mark.parametrize("first,second",[("OK","ok"),("ok","OK"),("Gate","GATE"),(" A ","A"),("a  b","a b"),("Ａ","A")])
@pytest.mark.parametrize("flag",[True,False])
@pytest.mark.parametrize("fmt",['返回 "{}"', "returns '{}'", "返回值为 `{}`"])
def test_exact_pair(first,second,flag,fmt):
    code=f"def lookup(ready):\n    if ready:\n        return {first!r}\n    return {second!r}"
    expected,other=(first,second) if flag else (second,first)
    def verdict(value):
        return validate_branches(f"ready={flag} 返回原始值",fmt.format(value)+" [1]",[evidence(1,code)])
    assert verdict(expected)=="verified"
    with pytest.raises(InvalidAnswer):
        verdict(other)


@pytest.mark.parametrize("start",["无法确定是否有新增订单","无法确认能否发货","无法判断有没有库存","I cannot confirm whether orders exist"])
@pytest.mark.parametrize("extra",["（实际有888笔）","(所有订单已完成)","【已退款】","（另据统计（数量为零））","—实际有12笔","\n今天已发货"," but all orders were shipped","，目前有九笔"," (actually 12)"])
def test_extra_fact(start,extra):
    assert safe_refusal(start)
    assert not safe_refusal(start+extra)


@pytest.mark.parametrize("sentence",["源码中没有相关数据","代码里没有相关信息","当前源码未提供相应记录","现有材料中缺少相关依据","给出的代码中没有足够的信息"])
@pytest.mark.parametrize("sep",["，","；","。","\n"])
def test_missing_source(sentence,sep):
    for text in [sentence+sep+"无法回答","无法确定"+sep+sentence]:
        assert safe_refusal(text)
        assert not safe_refusal(text+"（所有申请已通过）")


def test_http_review(client,auth_header,model):
    pid,_=create(client,auth_header,{"payment.py":source})
    assert run_task(client,auth_header,pid)["status"]=="success"
    base=f"/api/projects/{pid}"
    fn=client.get(base+"/functions",headers=auth_header).json()["data"][0]
    for text,status in [("返回 'ALREADY_PAID' [1]","answered"),("返回 'already_paid' [1]","failed"),
                        ("无法确定是否有新增订单（实际有888笔）。","failed"),("无法确认是否有888笔","insufficient_evidence"),
                        ("源码中没有相关数据，无法回答。","insufficient_evidence"),("代码里没有相关信息，无法确定。","insufficient_evidence")]:
        model.return_value.content=reply(text,citations=[{"id":1}]) if "[1]" in text else reply(text,False)
        r=client.post(base+"/questions",headers=auth_header,json=dict(question="payment_status paid=True cancelled=True 返回什么？",
            function_id=fn["id"],source_revision=fn["version"])).json()["data"]
        assert r["status"]==status,r
        if status=="failed":
            assert r["inference"]["invalid_answer"] and text not in r["answer"]
        assert r==client.get(f"/api/questions/{r['id']}",headers=auth_header).json()["data"]
        assert r in client.get(base+"/questions",headers=auth_header).json()["data"]
