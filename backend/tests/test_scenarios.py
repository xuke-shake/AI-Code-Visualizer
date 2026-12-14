import json
from unittest.mock import patch

from app.agents.scenario_generator import LOGIN
from app.core.config import get_settings
from test_final_index_contract import create, overwrite, run_task


def setup_login(client, headers):
    project, upload = create(client, headers, {"auth.py": LOGIN})
    assert run_task(client, headers, project)["status"] == "success"
    base = f"/api/projects/{project}"
    function = client.get(base + "/functions", headers=headers).json()["data"][0]
    return (
        project,
        upload,
        base + "/scenarios",
        dict(function_id=function["id"], version=function["version"], mode="example"),
    )


def test_review_round_trip(client, auth_header, test_database):
    project, upload, url, payload = setup_login(client, auth_header)

    def items():
        return client.get(
            url, params={"function_id": payload["function_id"]}, headers=auth_header
        ).json()["data"]["items"]

    def generate():
        response = client.post(url + "/generate", headers=auth_header, json=payload)
        assert response.status_code == 200, response.text
        return response.json()["data"]["added"]

    assert generate() == 3
    password = items()[1]
    assert password["source"]["line"] == 6
    path = f"{url}/{password['id']}"
    fields = dict(password["fields"], start=5, expected="拒绝登录")
    data = dict(fields=fields, confirm=True, revision=1)
    assert client.patch(path, headers=auth_header, json=data).status_code == 400
    data["reviewed"] = True
    assert client.patch(path, headers=auth_header, json=data).status_code == 200
    assert client.patch(path, headers=auth_header, json=data).status_code == 409
    assert generate() == 0
    assert items()[1]["confirmed"]
    assert items()[1]["fields"] == fields
    data.update(revision=2, confirm=False)
    fields["end"] = 8
    assert client.patch(path, headers=auth_header, json=data).status_code == 400
    fields.update(end=6, inputs="alice / invalid")
    assert client.patch(path, headers=auth_header, json=data).status_code == 200
    assert not items()[1]["confirmed"]
    overwrite(test_database, upload, {"auth.py": LOGIN.replace("WRONG_PASSWORD", "DENIED")})
    assert run_task(client, auth_header, project)["status"] == "success"
    assert client.post(url + "/generate", headers=auth_header, json=payload).status_code == 409
    payload["function_id"] = client.get(
        f"/api/projects/{project}/functions", headers=auth_header
    ).json()["data"][0]["id"]
    assert all(item["stale"] for item in items())
    assert client.delete(path, params={"revision": 3}, headers=auth_header).status_code == 200
    assert len(items()) == 2


def test_missing_team_key_preserves_existing_scenarios(client, auth_header, monkeypatch):
    _, _, url, payload = setup_login(client, auth_header)
    monkeypatch.setattr(get_settings(), "llm_enabled", "auto")
    monkeypatch.setattr(get_settings(), "llm_api_key", "")
    assert client.post(url + "/generate", headers=auth_header, json=payload).status_code == 200
    params = {"function_id": payload["function_id"]}
    before = client.get(url, headers=auth_header, params=params).json()["data"]
    assert not before["ai_available"] and len(before["items"]) == 3
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        for mode in ("ai", "assisted"):
            response = client.post(url + "/generate", headers=auth_header, json={**payload, "mode": mode})
            assert response.status_code == 400 and "LLM_API_KEY" in response.text
        provider.assert_not_called()
    assert client.get(url, headers=auth_header, params=params).json()["data"] == before


def test_model_failure_and_path_mapping(client, auth_header, monkeypatch):
    _, _, url, payload = setup_login(client, auth_header)
    payload["mode"] = "ai"
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "fake")
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        model = provider.return_value.chat
        model.return_value.content = json.dumps(
            {
                "scenarios": [
                    dict(
                        path=0,
                        title="未知账号",
                        condition="无此用户",
                        inputs="bob",
                        suggestion="拒绝",
                        boundary="",
                    )
                ]
            }
        )
        response = client.post(url + "/generate", headers=auth_header, json=payload)
        assert response.status_code == 200, response.text
        model.side_effect = RuntimeError("timed out")
        assert client.post(url + "/generate", headers=auth_header, json=payload).status_code == 502
        result = client.get(
            url, headers=auth_header, params={"function_id": payload["function_id"]}
        ).json()["data"]
        assert len(result["items"]) == 1
        assert result["items"][0]["source"]["line"] == 4


def test_nested_exits_use_file_lines_and_limit_path_expansion():
    import pytest
    from app.agents.scenario_generator import function_paths
    from app.core.exceptions import BadRequestException

    code = """def check(user, age):
    if user:
        if age < 18:
            raise ValueError("age")
    else:
        return False
    return True"""
    paths = function_paths(code, 10)
    assert [(p["line"], [s["taken"] for s in p["steps"]]) for p in paths] == [
        (13, [True, True]),
        (16, [True, False]),
        (15, [False]),
    ]
    assert paths[0]["behavior"].startswith("raise ValueError")
    with pytest.raises(BadRequestException, match="分支较多"):
        function_paths("def f(x):\n" + "    if x: pass\n" * 10, 1)


def test_defect_survives_deletion_and_regeneration(client, auth_header):
    _, _, url, payload = setup_login(client, auth_header)

    def post(path, **kwargs):
        response = client.post(path, headers=auth_header, json=kwargs)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def first():
        result = client.get(url, headers=auth_header, params={"function_id": payload["function_id"]})
        return result.json()["data"]["items"][0]

    post(url + "/generate", **payload)
    item = first()
    path = f"{url}/{item['id']}"
    edit = dict(revision=item["revision"], fields=item["fields"], reviewed=True, confirm=True)
    assert client.patch(path, headers=auth_header, json=edit).status_code == 200
    post(path + "/defect", action="report", revision=first()["revision"], result="登录提示错误")
    assert (
        client.delete(path, headers=auth_header, params={"revision": first()["revision"]}).status_code
        == 200
    )
    assert first()["deleted"]
    assert post(url + "/generate", **payload)["added"] == 1
    for action in ("fixed", "failed", "fixed", "passed"):
        post(
            path + "/defect",
            revision=first()["revision"],
            action=action,
            result="人工核对",
            version="new",
        )
    defect = first()["defect"]
    assert defect["original"] == item["fields"]
    assert defect["status"] == "已关闭"
    assert [r["passed"] for r in defect["retests"]] == [False, True]


def test_wrong_credentials_cannot_be_confirmed_on_unknown_account(client, auth_header):
    _, _, url, payload = setup_login(client, auth_header)
    client.post(url + "/generate", headers=auth_header, json=payload).raise_for_status()
    params = {"function_id": payload["function_id"]}
    item = client.get(url, headers=auth_header, params=params).json()["data"]["items"][1]
    edit = dict(
        revision=1,
        fields=dict(item["fields"], inputs="bob / bad-pass", condition="只有 alice，bob 不存在"),
        confirm=True,
        reviewed=True,
    )
    path = f"{url}/{item['id']}"
    response = client.patch(path, headers=auth_header, json=edit)
    assert response.status_code == 400 and "矛盾" in response.text
    edit["confirm"] = False
    client.patch(path, headers=auth_header, json=edit).raise_for_status()
    saved = client.get(url, headers=auth_header, params=params).json()["data"]["items"][1]
    assert not saved["confirmed"] and "矛盾" in saved["warning"]
    edit.update(revision=2, fields=dict(item["fields"], start=6), confirm=True)
    assert client.patch(path, headers=auth_header, json=edit).status_code == 400


def test_real_function_rules_and_unknowns(client, auth_header):
    project, _ = create(
        client,
        auth_header,
        {
            "testcases.py": """
def check(age: int):
    if age < 18:
        return False

def external(x):
    if remote(x):
        return True
    return False

def unsupported(x):
    for i in x:
        return i
"""
        },
    )
    assert run_task(client, auth_header, project)["status"] == "success"
    base = f"/api/projects/{project}"
    functions = client.get(base + "/functions", headers=auth_header).json()["data"]
    assert len(functions) == 3
    url = base + "/scenarios"
    for fn in functions:
        req = dict(version=fn["version"], function_id=fn["id"], mode="rules")
        client.post(url + "/generate", headers=auth_header, json=req).raise_for_status()
        items = client.get(url, headers=auth_header, params=dict(function_id=fn["id"])).json()["data"][
            "items"
        ]
        if fn["name"] == "check":
            assert len(items) == 2 and items[1]["source"]["behavior"] == "隐式返回 None"
            assert not any(i["warning"] for i in items)
            fields = dict(items[0]["fields"], expected="禁止", inputs='{"age":18}')
            edit = dict(revision=1, fields=fields, confirm=True, reviewed=True)
            path = f"{url}/{items[0]['id']}"
            assert client.patch(path, headers=auth_header, json=edit).status_code == 400
            fields["inputs"] = '{"age":17}'
            assert client.patch(path, headers=auth_header, json=edit).status_code == 200
        else:
            assert items and all(i["warning"] and not i["confirmed"] for i in items)
            fields = dict(items[0]["fields"], expected="核对", inputs='{"x":true}')
            edit = dict(revision=1, fields=fields, confirm=True, reviewed=True)
            path = f"{url}/{items[0]['id']}"
            assert client.patch(path, headers=auth_header, json=edit).status_code == 400


def test_numeric_boundary_deduplication(client, auth_header, monkeypatch):
    p, _ = create(
        client,
        auth_header,
        {"age.py": "def allow(age):\n    if age < 18: return False\n    return True"},
    )
    assert run_task(client, auth_header, p)["status"] == "success"
    fn = client.get(f"/api/projects/{p}/functions", headers=auth_header).json()["data"][0]
    url = f"/api/projects/{p}/scenarios"
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "fake")
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = json.dumps(
            {
                "scenarios": [
                    dict(
                        path=int(age >= 18),
                        title="限制",
                        condition="年龄检查",
                        inputs=str(age),
                        suggestion="核对",
                        boundary=label,
                    )
                    for age, label in [(10, ""), (12, ""), (17, ""), (17, "age = 17"), (18, "age=18")]
                ]
            }
        )
        req = dict(version=fn["version"], function_id=fn["id"], mode="ai")
        result = client.post(url + "/generate", headers=auth_header, json=req).json()["data"]
        assert result == {"added": 3, "duplicates": 2}
        items = client.get(url, headers=auth_header, params={"function_id": fn["id"]}).json()["data"][
            "items"
        ]
        assert [r["fields"]["inputs"] for r in items] == ["10", "17", "18"]


def test_compare_real_model_records_via_api(client, auth_header, monkeypatch):
    """Replay model text, keeping normal parsing, persistence and retrieval enabled."""
    from pathlib import Path
    from zipfile import ZipFile
    from io import BytesIO

    directory = Path(__file__).resolve().parents[2] / "examples/scenario-evaluation"
    data = client.get("/api/scenarios/business-example.zip", headers=auth_header)
    with ZipFile(BytesIO(data.content)) as archive:
        assert archive.namelist() == ["business.py"]
        code = archive.read("business.py").decode()
    project, _ = create(client, auth_header, {"business.py": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    base = f"/api/projects/{project}"
    functions = client.get(base + "/functions", headers=auth_header).json()["data"]
    assert len(functions) == 6
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "replay")
    total = 0
    for group, mode in [("direct", "ai"), ("module", "assisted")]:
        records = json.loads(
            (directory / f"results/{group}.raw.json").read_text(encoding="utf-8")
        )["runs"]
        assert len(records) == len(functions)
        for fn, record in zip(functions, records):
            assert fn["name"] == record["function"]
            req = dict(version=fn["version"], function_id=fn["id"], mode=mode)
            with patch("app.agents.scenario_generator.LLMProvider") as provider:
                chat = provider.return_value.chat
                chat.return_value.content = record["raw"]
                res = client.post(base + "/scenarios/generate", headers=auth_header, json=req)
                assert list(chat.call_args.args) == [m["content"] for m in record["messages"]]
                if mode == "ai":
                    assert res.status_code == 502
                    continue
                assert res.status_code == 200, res.text
                assert (
                    client.post(base + "/scenarios/generate", headers=auth_header, json=req).json()[
                        "data"
                    ]["added"]
                    == 0
                )
            items = client.get(
                base + "/scenarios", headers=auth_header, params={"function_id": fn["id"]}
            ).json()["data"]["items"]
            exports = json.loads(
                (directory / f"results/exports/{fn['name']}.json").read_text(encoding="utf-8")
            )
            assert len(items) == len(exports)
            for item, exported in zip(items, exports):
                assert not item["confirmed"] and not item["warning"]
                assert item["fields"]["expected"] == item["source"]["suggestion"]
                for key in ("condition", "inputs", "start", "end"):
                    assert item["fields"][key] == exported[key]
                for key in ("behavior", "steps"):
                    assert item["source"][key] == exported[key]
            total += len(items)
    assert total == 20


def test_method_inputs_ignore_the_receiver(client, auth_header):
    project, _ = create(
        client,
        auth_header,
        {
            "guard.py": """class Guard:
    def allowed(self, age: int):
        if age < 18:
            return False
        return True
"""
        },
    )
    assert run_task(client, auth_header, project)["status"] == "success"
    functions = client.get(
        f"/api/projects/{project}/functions", headers=auth_header
    ).json()["data"]
    method = next(item for item in functions if item["name"].endswith("allowed"))
    base = f"/api/projects/{project}/scenarios"
    request = dict(function_id=method["id"], version=method["version"], mode="rules")
    response = client.post(base + "/generate", headers=auth_header, json=request)
    assert response.status_code == 200 and response.json()["data"]["added"] == 2, response.text
    items = client.get(
        base, headers=auth_header, params={"function_id": method["id"]}
    ).json()["data"]["items"]
    assert len(items) == 2 and all(not item["warning"] for item in items)
    for item in items:
        assert "self" not in json.loads(item["fields"]["inputs"])
    first = items[0]
    fields = dict(first["fields"], expected="按规则核对")
    confirmed = client.patch(
        f"{base}/{first['id']}",
        headers=auth_header,
        json={
            "revision": first["revision"],
            "fields": fields,
            "reviewed": True,
            "confirm": True,
        },
    )
    assert confirmed.status_code == 200, confirmed.text

    # Older method scenarios stored self/cls inside the input JSON.  Reading and
    # confirming them must keep working without rewriting their snapshots.
    second = items[1]
    legacy_fields = dict(
        second["fields"],
        inputs=json.dumps({**json.loads(second["fields"]["inputs"]), "self": False}),
        expected="兼容旧记录",
    )
    legacy = client.patch(
        f"{base}/{second['id']}",
        headers=auth_header,
        json={
            "revision": second["revision"],
            "fields": legacy_fields,
            "reviewed": True,
            "confirm": True,
        },
    )
    assert legacy.status_code == 200, legacy.text


def test_chained_comparisons_identity_checks_and_their_boundaries():
    from app.agents.scenario_checks import boundary, condition, issue, signature, witness
    from app.agents.scenario_generator import LOGIN, ScenarioFields, function_paths

    code = """def classify(age: int, nickname):
    if 18 <= age < 60:
        return "adult"
    if nickname is None:
        return "anonymous"
    return "other"
"""
    paths = function_paths(code, 1)
    assert len(paths) == 3
    assert signature(code) == {"age": "int", "nickname": ""}
    for path in paths:
        inputs = witness(code, path)
        assert inputs is not None
        fields = ScenarioFields(
            title="test",
            condition=condition(path),
            inputs=inputs,
            expected="",
            rule="",
            start=path["steps"][0]["line"],
            end=path["end_line"],
        )
        snapshot = {
            **path,
            "code": code,
            "start": 1,
            "end": 6,
            "mode": "rules",
            "suggestion": "",
            "hash": "synthetic",
        }
        assert issue(snapshot, fields.model_dump(), LOGIN) == "", inputs

    first = {**paths[0], "code": code}
    assert boundary(first, '{"age": 30, "nickname": null}') == ""
    assert boundary(first, '{"age": 17, "nickname": null}') == "age=17"
    assert boundary(first, '{"age": 18, "nickname": null}') == "age=18"

    gate = "def gate(flag):\n    if flag is True:\n        return 'yes'\n    return 'no'"
    true_path = function_paths(gate, 1)[0]
    assert json.loads(witness(gate, true_path)) == {"flag": True}


def test_long_canonical_condition_is_capped_consistently():
    from app.agents.scenario_checks import condition, issue
    from app.agents.scenario_generator import LOGIN, ScenarioFields, function_paths

    code = "def wide(x: int):\n    if " + " or ".join(["x == 1"] * 200) + ":\n        return True\n    return False"
    path = function_paths(code, 1)[0]
    canonical = condition(path)
    assert len(canonical) == 1000
    fields = ScenarioFields(
        title="long condition",
        condition=canonical,
        inputs='{"x": 1}',
        expected="",
        rule="",
        start=2,
        end=path["end_line"],
    )
    snapshot = {
        **path,
        "code": code,
        "start": 1,
        "end": 4,
        "mode": "rules",
        "suggestion": "",
        "hash": "synthetic",
    }
    assert issue(snapshot, fields.model_dump(), LOGIN) == ""


def test_scenario_endpoints_are_scoped_to_the_project_owner(client, auth_header):
    project, _, url, payload = setup_login(client, auth_header)
    client.post(url + "/generate", headers=auth_header, json=payload).raise_for_status()
    params = {"function_id": payload["function_id"]}
    item = client.get(url, headers=auth_header, params=params).json()["data"]["items"][0]
    path = f"{url}/{item['id']}"

    other = client.post(
        "/api/auth/register",
        json={"email": "scenario-owner@example.com", "password": "password123", "nickname": "Other"},
    ).json()["data"]["access_token"]
    headers = {"Authorization": f"Bearer {other}"}
    assert client.get(
        f"/api/projects/{project}/functions", headers=headers
    ).status_code == 403
    assert client.get(url, headers=headers, params=params).status_code == 403
    assert client.post(url + "/generate", headers=headers, json=payload).status_code == 403
    assert client.patch(
        path,
        headers=headers,
        json=dict(
            revision=item["revision"],
            fields=dict(item["fields"], expected="越权"),
            confirm=True,
            reviewed=True,
        ),
    ).status_code == 403
    assert client.delete(
        path, headers=headers, params={"revision": item["revision"]}
    ).status_code == 403
    assert client.post(
        path + "/defect",
        headers=headers,
        json=dict(
            revision=item["revision"], action="report", result="越权", version=""
        ),
    ).status_code == 403
    assert len(
        client.get(url, headers=auth_header, params=params).json()["data"]["items"]
    ) == 3


def test_deleting_project_cascades_scenarios(client, auth_header, test_database):
    project, _, url, payload = setup_login(client, auth_header)
    client.post(url + "/generate", headers=auth_header, json=payload).raise_for_status()
    from app.models import Scenario

    session = test_database["session_factory"]()
    try:
        assert session.query(Scenario).filter(Scenario.project_id == project).count() == 3
    finally:
        session.close()
    deleted = client.delete(f"/api/projects/{project}", headers=auth_header)
    assert deleted.status_code == 200, deleted.text
    session = test_database["session_factory"]()
    try:
        assert session.query(Scenario).filter(Scenario.project_id == project).count() == 0
    finally:
        session.close()
