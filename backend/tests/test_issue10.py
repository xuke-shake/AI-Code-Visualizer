from pathlib import Path
from test_code_qa import model, reply

from test_scenarios import setup_login
from test_r04_r06_contract import _setup, _analyze


def test_scope_history_citations_and_revision(client, auth_header, model):
    p, _, _, info = setup_login(client, auth_header)
    other, _, _, foreign = setup_login(client, auth_header)
    url = f"/api/projects/{p}/questions"
    body = dict(question="所选函数定义在哪里？", function_id=info["function_id"], source_revision=info["version"])
    post = lambda **kw: client.post(url, headers=auth_header, json={**body, **kw})
    assert post(source_revision="old").status_code == 409
    assert post(function_id=foreign["function_id"]).status_code == 404
    record = post().json()["data"]
    assert record["status"] == "answered" and record["function_id"] == info["function_id"]
    assert record["evidence"][0]["file"] == "auth.py"
    assert client.get(url, headers=auth_header).json()["data"][0] == record
    assert post(question="当前线上有多少用户？").json()["data"]["status"] == "insufficient_evidence"
    model.assert_not_called()
    for answer in ("没有编号", "错误的证据 [99]"):
        model.return_value.content = reply(answer, citations=[{"id": 1}])
        assert post(question="login 返回什么").json()["data"]["status"] == "failed"


def test_conditional_citations(client, auth_header, model):
    from test_final_index_contract import create, run_task
    path = Path(__file__).resolve().parents[2] / "examples/new-feature-evaluation/projects/order_service/payment.py"
    p, _ = create(client, auth_header, {"payment.py": path.read_text(encoding="utf8")})
    assert run_task(client, auth_header, p)["status"] == "success"
    url = f"/api/projects/{p}"
    fn = next(i for i in client.get(url+"/functions", headers=auth_header).json()["data"]
              if i["name"] == "payment_status")

    def ask(question, answer):
        model.return_value.content = reply(answer, citations=[{"id": 1}])
        row = client.post(url+"/questions", headers=auth_header, json=dict(
            question=question, function_id=fn["id"], source_revision=fn["version"])).json()["data"]
        assert client.get(f"/api/questions/{row['id']}", headers=auth_header).json()["data"] == row
        return row

    both = ask("payment_status 已支付与未支付且未取消时分别返回什么？",
               "paid=True 返回 ALREADY_PAID [1]。paid=False 且 cancelled=False 返回 PAID [1]。")
    assert both["status"] == "answered" and both["inference"]["branch_check"] == "verified", both
    q = "payment_status 在 paid=True、cancelled=True 时返回什么？"
    assert ask(q, "返回 ALREADY_PAID [1]")["status"] == "answered"
    for wrong in ("CANCELLED", "FAKE_RESULT"):
        failed = ask(q, "返回 "+wrong+" [1]")
        assert failed["status"] == "failed" and not failed["evidence"] and failed["retrieval"]
        assert "分支" in failed["reason"]
    assert ask("payment_status 有哪些可能结果？", "可能返回 PAID [1]")["inference"]["branch_check"] == "unverified"


def test_named_entry_point_includes_callees_not_neighbors(client, auth_header):
    from test_final_index_contract import create, run_task
    source = "def leaf(x):\n    return x\n\ndef entry(x):\n    return leaf(x)\n\ndef unused():\n    return 0\n"
    p, _ = create(client, auth_header, {"module.py": source})
    assert run_task(client, auth_header, p)["status"] == "success"
    base = f"/api/projects/{p}"
    functions = client.get(base+"/functions", headers=auth_header).json()["data"]
    fn = next(x for x in functions if x["name"] == "entry")
    for extra in ({}, {"function_id": fn["id"], "source_revision": fn["version"]}):
        rec = client.post(base+"/questions", headers=auth_header,
                          json={"question":"entry(x) 调用了哪个函数？", **extra}).json()["data"]
        assert [e["symbol"] for e in rec["retrieval"]][:2] == ["entry", "leaf"]
        if extra:
            assert len(rec["retrieval"]) == 2


def test_diagram_ownership_and_deletion(client, auth_header):
    pid, _ = _setup(client, auth_header)
    did = _analyze(client, auth_header, pid).json()["data"]["diagram_id"]
    url, history = f"/api/diagrams/{did}", f"/api/projects/{pid}/diagrams"
    other = client.post("/api/auth/register", json={"nickname":"review","email":"review@example.com",
                                                      "password":"sample-pass-1"}).json()["data"]
    foreign = {"Authorization": "Bearer " + other["access_token"]}
    assert client.get(history, headers=foreign).status_code in (403, 404)
    assert client.delete(url, headers=foreign).status_code in (403, 404)
    assert client.get(history, headers=auth_header).json()["data"][0]["id"] == did
    assert client.get(url, headers=auth_header).json()["data"]["code_version"]
    assert client.delete(url+"?base_version=2", headers=auth_header).status_code == 409
    assert client.delete(url+"?project_id=99999", headers=auth_header).status_code == 404
    assert client.delete(url, headers=auth_header).json()["data"]["deleted"]
    assert client.get(url, headers=auth_header).status_code == 404
    assert client.get(history, headers=auth_header).json()["data"] == []
    replacement = _analyze(client, auth_header, pid).json()["data"]["diagram_id"]
    assert replacement != did and client.get(url, headers=auth_header).status_code == 404


def test_external_action_requires_executable_evidence(client, auth_header, model):
    from test_final_index_contract import create, run_task
    p, _ = create(client, auth_header, {"actions.py": "def send_email(member):\n    return mail(member)\n"})
    assert run_task(client, auth_header, p)["status"] == "success"
    url = f"/api/projects/{p}/questions"
    assert client.post(url, headers=auth_header, json={"question": "send_email 通过短信发送吗？"}).json()["data"]["status"] == "insufficient_evidence"
    model.assert_not_called()
    model.return_value.content = reply("调用 mail [1]", citations=[{"id": 1}])
    assert client.post(url, headers=auth_header, json={"question": "send_email 如何发送邮件？"}).json()["data"]["status"] == "answered"
