from test_issue10_claims import evidence, validate_branches, InvalidAnswer
from app.agents.qa_facts import safe_refusal
from app.agents.qa_answer import read_answer
import pytest
import json


@pytest.mark.parametrize("extra", ["unknown=False","openn=True","x=True","flag=0","unrelated == False"])
@pytest.mark.parametrize("first",[True,False])
def test_unknown_premise(extra,first):
    code="def choose(open, flag):\n    if open:\n        return 'READY'\n    return 'BLOCKED'"
    refs=[evidence(1,code)]
    condition=extra+" 且 open=True" if first else "open=True 且 "+extra
    assert validate_branches("open=True",condition+" 返回 READY [1]",refs)=="unverified"
    assert validate_branches("open=True","open=True 返回 READY [1]",refs)=="verified"


@pytest.mark.parametrize("text,ok",[
    ("没有证据支持分期付款。",True),("证据不足，无法确认是否支持分期付款。",True),
    ("无法确认第3季是否有库存。",True),("证据不足，无法判断。",True),
    ("There is insufficient evidence to answer the question.",True),
    ("证据不足。本周订单数为零。",False),("证据不足！订单已全部退款。",False),
    ("没有相关依据；所有商品已发货",False),("没有证据支持折扣，系统支持分期",False),
    ("证据不足：用户数为〇",False),("证据不足但订单均已支付",False),
    ("Insufficient evidence. All accounts are closed.",False),
    ("证据不足，今天有三百笔。",False),("证据不足。There are zero sales.",False)])
def test_refusal_scope(text,ok):
    assert safe_refusal(text) is ok
    raw=json.dumps(dict(sufficient_evidence=False,citations=[],answer=text))
    if ok:
        assert read_answer(raw,[],"v")== (text,False,[])
    else:
        with pytest.raises(InvalidAnswer):read_answer(raw,[],"v")


@pytest.mark.parametrize("text",["不会返回字符串，而是抛出 ValueError('LIMIT')",
    "抛出 ValueError('LIMIT')，没有正常返回值","does not return a string but raises ValueError('LIMIT')"])
def test_local_negation(text):
    src="def f(value):\n    if value:\n        raise ValueError('LIMIT')"
    assert validate_branches("value=True",text+" [1]",[evidence(1,src)])=="unverified"
