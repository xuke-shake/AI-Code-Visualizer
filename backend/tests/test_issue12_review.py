"""Issue #12 的独立回归用例。

复制到 backend/tests/，在 backend 目录执行
python -m pytest -q tests/test_issue12_review.py
直接复用项目临时数据库、上传、解析与 API 测试。模型只回放随附文本。
用例按修复后应有的行为写，原提交会出现失败。不会执行被分析的源码。
"""
import json
from pathlib import Path
from unittest.mock import patch

from app.core.config import get_settings
from test_final_index_contract import create, run_task


def project_for(client, headers, code, file="sample.py"):
    project, _ = create(client, headers, {file: code})
    assert run_task(client, headers, project)["status"] == "success"
    base = f"/api/projects/{project}"
    result = client.get(base + "/functions", headers=headers)
    assert result.status_code == 200, result.text
    return base + "/scenarios", result.json()["data"]


def generate(client, headers, url, fn, mode="rules"):
    payload = {"function_id": fn["id"], "version": fn["version"], "mode": mode}
    return client.post(url + "/generate", headers=headers, json=payload)


def rows(client, headers, url, fn):
    result = client.get(url, headers=headers, params={"function_id": fn["id"]})
    assert result.status_code == 200, result.text
    return result.json()["data"]["items"]


def save(client, headers, url, item, confirm=True, **changes):
    payload = {
        "revision": item["revision"],
        "reviewed": confirm,
        "confirm": confirm,
        "fields": {**item["fields"], **changes},
    }
    return client.patch(f"{url}/{item['id']}", headers=headers, json=payload)


def initial(client, headers, code):
    url, (fn,) = project_for(client, headers, code)
    result = generate(client, headers, url, fn)
    assert result.status_code == 200, result.text
    return url, fn, rows(client, headers, url, fn)


def test_or_must_preserve_the_operand(client, auth_header):
    """空串回退到 guest。若暂不支持该表达式，拒绝确认也可以。"""
    code = '''def greet(name: str):
    if (name or "guest") == "guest":
        return "GUEST"
    return "MEMBER"
'''
    url, fn, items = initial(client, auth_header, code)
    item = next(r for r in items if "MEMBER" in r["source"]["behavior"])
    print("MEMBER 原始输入与警告", item["fields"]["inputs"], repr(item["warning"]))
    reply = save(client, auth_header, url, item, inputs='{"name":""}',
                 expected="访客模式", rule="空名按访客处理")
    stored = next(r for r in rows(client, auth_header, url, fn) if r["id"] == item["id"])
    assert reply.status_code in (400, 422) and not stored["confirmed"], (
        reply.status_code, stored["confirmed"], stored["fields"]["inputs"]
    )


def test_placeholder_is_not_an_expectation(client, auth_header, monkeypatch):
    """使用交付包中 coupon 的原始模型回答。拒收整批或保存不可确认的草稿均可。"""
    folder = Path(__file__).resolve().parents[2] / "examples" / "scenario-evaluation"
    raw = json.loads((folder / "results/module.raw.json").read_text(encoding="utf-8"))
    output = next(r["raw"] for r in raw["runs"] if r["function"] == "coupon")
    source = (folder / "source/business.py").read_text(encoding="utf-8")
    url, functions = project_for(client, auth_header, source, "business.py")
    fn = next(f for f in functions if f["name"] == "coupon")
    monkeypatch.setattr(get_settings(), "llm_enabled", "model")
    monkeypatch.setattr(get_settings(), "llm_api_key", "replay-only")
    with patch("app.agents.scenario_generator.LLMProvider") as provider:
        provider.return_value.chat.return_value.content = output
        response = generate(client, auth_header, url, fn, mode="assisted")
    if response.status_code == 502:
        assert not rows(client, auth_header, url, fn)
        return
    assert response.status_code == 200, response.text
    drafts = rows(client, auth_header, url, fn)
    assert len(drafts) == 3
    replies = [save(client, auth_header, url, draft).status_code for draft in drafts]
    accepted = [r["fields"]["expected"] for r in rows(client, auth_header, url, fn)
                if r["confirmed"] and r["fields"]["expected"].strip() in ("", "缺乏业务预期建议")]
    assert not accepted, (replies, accepted)


def test_confirm_needs_all_conditions_in_evidence(client, auth_header):
    """证据片段只有后半段，应拒绝确认或补齐全部步骤的依据。"""
    code = '''def coupon(expired: bool, total: int):
    if expired:
        return "EXPIRED"
    if total < 100:
        return "BELOW_MINIMUM"
    return "APPLIED"
'''
    url, fn, items = initial(client, auth_header, code)
    item = next(r for r in items if "APPLIED" in r["source"]["behavior"])
    result = save(client, auth_header, url, item, start=4, end=6,
                  expected="可用", rule="仅未过期且满 100 可用")
    saved = next(r for r in rows(client, auth_header, url, fn) if r["id"] == item["id"])
    lines = [s["line"] for s in saved["source"]["steps"]]
    assert not saved["confirmed"] or all(
        saved["fields"]["start"] <= n <= saved["fields"]["end"] for n in lines
    ), (result.status_code, saved["fields"]["start"], lines, saved["confirmed"])


def test_implicit_return_evidence_covers_function_end(client, auth_header):
    """隐式返回需要证明路径走到了函数末尾，单个 if 行不足以独立复核。"""
    code = '''def check(age: int):
    if age < 18:
        return False
'''
    url, fn, items = initial(client, auth_header, code)
    item = next(r for r in items if r["source"].get("implicit"))
    reply = save(client, auth_header, url, item, expected="无需提示", rule="成年时不提示")
    saved = next(r for r in rows(client, auth_header, url, fn) if r["id"] == item["id"])
    assert not saved["confirmed"] or saved["fields"]["end"] == saved["source"]["end"], (
        reply.status_code, saved["fields"]["start"], saved["fields"]["end"], saved["source"]["end"]
    )


def test_edits_cannot_swallow_a_missing_boundary(client, auth_header):
    """17 岁改成普通值 10 岁，重新生成应保留人工修改并恢复 17 岁。"""
    code = '''def allow(age: int):
    if age < 18:
        return False
    return True
'''
    url, fn, items = initial(client, auth_header, code)
    item = next(r for r in items if json.loads(r["fields"]["inputs"])["age"] == 17)
    reply = save(client, auth_header, url, item, inputs='{"age":10}',
                 expected="拒绝", rule="年龄须满 18 岁")
    assert reply.status_code == 200, reply.text
    result = generate(client, auth_header, url, fn)
    assert result.status_code == 200, result.text
    saved = rows(client, auth_header, url, fn)
    ages = sorted(json.loads(r["fields"]["inputs"])["age"] for r in saved if not r["deleted"])
    assert ages == [10, 17, 18], (result.json()["data"], ages)
    assert next(r for r in saved if r["id"] == item["id"])["confirmed"]
    assert generate(client, auth_header, url, fn).json()["data"]["added"] == 0


def test_property_getter_is_not_its_setter(client, auth_header):
    """同一文件内 @property 和 @status.setter 的限定名相同，不能串出对方的场景。"""
    code = '''class Account:
    @property
    def status(self):
        return "ACTIVE"

    @status.setter
    def status(self, value: str):
        return None
'''
    url, functions = project_for(client, auth_header, code)
    assert len(functions) == 2
    getter, setter = sorted(functions, key=lambda fn: fn["start_line"])
    res = generate(client, auth_header, url, getter)
    if res.status_code in (400, 409, 422):
        assert not rows(client, auth_header, url, setter)
        return
    assert res.status_code == 200, res.text
    assert len(rows(client, auth_header, url, getter)) == 1
    others = rows(client, auth_header, url, setter)
    assert others == [], [(r["source"]["start"], r["source"]["behavior"], r["stale"]) for r in others]


def test_different_business_expectation_is_allowed(client, auth_header):
    """对照用例。代码与已经核实的业务预期不一致，可以记录为缺陷。"""
    code = '''def check(age: int):
    if age < 18:
        return "BLOCK"
    return "ALLOW"
'''
    url, fn, items = initial(client, auth_header, code)
    item = next(r for r in items if "ALLOW" in r["source"]["behavior"])
    reply = save(client, auth_header, url, item, inputs='{"age":18}',
                 expected="应拒绝", rule="独立约定要求满 21 岁")
    assert reply.status_code == 200, reply.text
    saved = next(r for r in rows(client, auth_header, url, fn) if r["id"] == item["id"])
    assert saved["confirmed"] and "ALLOW" in saved["source"]["behavior"]
    assert saved["fields"]["expected"] == "应拒绝"


def test_unresolved_steps_remain_pending(client, auth_header):
    """对照用例。无法确定外部调用时不允许靠勾选直接通过。"""
    code = '''def check(n: int):
    if remote(n):
        return "A"
    return "B"
'''
    url, fn, items = initial(client, auth_header, code)
    assert items
    for item in items:
        reply = save(client, auth_header, url, item, inputs='{"n":1}',
                     expected="需核对", rule="按远端响应处理")
        assert reply.status_code in (400, 422), reply.text
    assert not any(r["confirmed"] for r in rows(client, auth_header, url, fn))