import pytest
from test_issue10_claims import model, reply, create, run_task, evidence, source, validate_branches, InvalidAnswer


@pytest.mark.parametrize("prefix", ["paid=False 且 paid=True", "paid=False 且 paid=False",
                                    "paid=True 且 cancelled=False 且 paid=True", "paid=False"])
def test_conflicting_claim(prefix):
    with pytest.raises(InvalidAnswer):
        validate_branches("paid=True cancelled=True",prefix+" 返回 ALREADY_PAID [2][1]",
                          [evidence(1,source),evidence(2,source)])


def test_conflicting_question():
    with pytest.raises(InvalidAnswer):
        validate_branches("paid=True paid=False","返回 ALREADY_PAID [1]",[evidence(1,source)])


@pytest.mark.parametrize("name,params,outcome,wrong", [
    ("payment_status","paid=True cancelled=True","ALREADY_PAID","paid=False 且 paid=True"),
    ("borrow_status","active=False available=False","INACTIVE_MEMBER","active=False 且 available=True 且 active=False")])
def test_bound_post_history(client, auth_header, model, name, params, outcome, wrong):
    from pathlib import Path
    folder=Path(__file__).resolve().parents[2]/"examples/new-feature-evaluation/projects"
    code=next(p.read_text(encoding="utf8") for p in folder.glob("*/*.py") if "def "+name+"(" in p.read_text(encoding="utf8"))
    pid,_=create(client,auth_header,{"target.py":code})
    assert run_task(client,auth_header,pid)["status"]=="success"
    url=f"/api/projects/{pid}"
    fn=next(x for x in client.get(url+"/functions",headers=auth_header).json()["data"] if x["name"]==name)
    for prefix,expected in [("","answered"),(params.split()[0]+" 且 "+params.split()[0],"answered"),
                            (wrong,"failed"),("本周有888笔订单。","failed"),("证据不足，但预计有 50 笔","failed"),
                            ("证据不足","insufficient_evidence")]:
        refusal="笔" in prefix or prefix=="证据不足"
        model.return_value.content=reply(prefix,False) if refusal else reply(prefix+" 返回 "+outcome+" [1]",citations=[{"id":1}])
        row=client.post(url+"/questions",headers=auth_header,json=dict(question=name+" "+params+" 返回什么？",
            function_id=fn["id"],source_revision=fn["version"])).json()["data"]
        assert row["status"]==expected,row
        assert "888" not in row["answer"] and "50" not in row["answer"]
        if expected=="answered":assert row["inference"]["branch_check"]=="verified"
        if expected=="failed":assert row["inference"]["invalid_answer"] and row["reason"]
        assert client.get(f"/api/questions/{row['id']}",headers=auth_header).json()["data"]==row
        assert row in client.get(url+"/questions",headers=auth_header).json()["data"]


@pytest.mark.parametrize("verb",["返回字符串","捕获","不会抛出","returns "])
def test_exception_not_text(verb):
    code="def check(n):\n    if n < 0:\n        raise ValueError('NEGATIVE')"
    with pytest.raises(InvalidAnswer):
        validate_branches("n=-1",verb+"ValueError('NEGATIVE') [1]",[evidence(1,code)])
