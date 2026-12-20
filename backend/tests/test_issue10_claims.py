from pathlib import Path
import pytest
from app.agents.qa_branches import validate_branches, InvalidAnswer
from test_code_qa import model, reply
from test_final_index_contract import create, run_task

source = (Path(__file__).resolve().parents[2]/"examples/new-feature-evaluation/projects/order_service/payment.py").read_text(encoding="utf8").split("\n\ndef ")[0].strip()
wrapper = "def wrapper(paid,cancelled):\n    return payment_status(paid,cancelled)"
question = "wrapper paid=True、cancelled=True 时返回什么？"


def evidence(n, code):
    return dict(kind="function", id=n, start_line=1, end_line=len(code.splitlines()),
                symbol_start_line=1, symbol_end_line=len(code.splitlines()), content=code)


@pytest.mark.parametrize("refs", ["[1][2]", "[2][1]"])
def test_every_claim(refs):
    ev = [evidence(1,source), evidence(2,wrapper)]
    first = "返回 ALREADY_PAID [1]。"
    with pytest.raises(InvalidAnswer,match="分支"):
        validate_branches(question,first+"也会返回 CANCELLED "+refs,ev)
    details=[]
    assert validate_branches(question,first+"还会自动扣款 "+refs,ev,details)=="unverified"
    assert [x["status"] for x in details]==["verified","unverified"]
    assert validate_branches(question,"返回 ALREADY_PAID "+refs,[ev[0],evidence(2,source)])=="verified"
    assert validate_branches("分别返回什么","paid=True 返回 ALREADY_PAID [1]。paid=False 且 cancelled=False 返回 PAID [2]",[ev[0],evidence(2,source)])=="verified"
    assert validate_branches(question,"",ev)=="unverified"


def test_controlled_history(client, auth_header, model):
    pid,_=create(client,auth_header,{"x.py":source+"\n\n"+wrapper})
    assert run_task(client,auth_header,pid)["status"]=="success"
    base=f"/api/projects/{pid}"
    fn=next(f for f in client.get(base+"/functions",headers=auth_header).json()["data"] if f["name"]=="wrapper")
    for tail,status in [("也会返回 CANCELLED [1][2]","failed"),("还会自动扣款 [2][1]","answered"),
                        ("还会自动扣款 [2][2]","failed"),("还会自动扣款 [3]","failed"),("还会自动扣款","failed")]:
        model.return_value.content=reply("返回 ALREADY_PAID [2]。"+tail,citations=[{"id":1},{"id":2}])
        row=client.post(base+"/questions",headers=auth_header,json=dict(question=question,function_id=fn["id"],source_revision=fn["version"])).json()["data"]
        assert row["status"]==status,row["reason"]
        assert client.get(f"/api/questions/{row['id']}",headers=auth_header).json()["data"]==row
        if status=="answered":
            assert row["inference"]["branch_check"]=="unverified"
            assert len(row["inference"]["claim_checks"])==2
        else:
            assert row["reason"] and not row["evidence"]
