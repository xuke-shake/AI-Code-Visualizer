from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import re
from threading import Barrier
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from sqlalchemy import event, select

from app.agents.qa_answer import prepare_context
from app.core.config import get_settings
from app.models.code_chunk import CodeChunk
from app.models.project import Project
from app.models.qa_record import QARecord
from app.models.source_file import SourceFile
from app.services.semantic_search import build_semantic_index, search_code
from app.tools.hash_utils import sha256_text
from test_final_index_contract import create, overwrite, run_task
from test_r04_r06_contract import _upload


AUTH_CODE = """def check_password(account, password):
    if not verify_password(password, account.password_hash):
        raise ValueError("invalid password")
    return account.enabled
"""
SOURCE_ARCHIVE = Path(__file__).resolve().parents[2] / "examples/semester-acceptance/qa_source.zip"


@pytest.fixture
def auth_project(client, auth_header):
    project, _ = create(client, auth_header, {"auth.py": AUTH_CODE})
    assert run_task(client, auth_header, project)["status"] == "success"
    return project


@pytest.fixture
def model(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_enabled", "model")
    monkeypatch.setattr(settings, "llm_api_key", "test-only")
    with patch("app.api.qa.LLMProvider") as provider:
        yield provider.return_value.chat


def ask(client, headers, project_id, question="check password"):
    response = client.post(f"/api/projects/{project_id}/questions", headers=headers, json={"question": question})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def reply(text=None, sufficient=True, citations=()):
    if text is None:
        numbers = dict.fromkeys(item["id"] for item in citations)
        text = "密码不正确会抛出错误" + "".join(f" [{n}]" for n in numbers) + "。"
    return json.dumps({"answer": text, "sufficient_evidence": sufficient, "citations": list(citations)})


def test_retrieval_recalls_actual_source_and_rejects_distractors(client, auth_header, db_session):
    with ZipFile(SOURCE_ARCHIVE) as archive:
        files = {
            name: archive.read(name) for name in (
                "backend/app/services/auth_service.py",
                "backend/app/core/database.py",
                "backend/app/services/semantic_search.py",
            )
        }
    files.update({
        "docs/refunds.py": "def refund_amount(payment):\n    return payment.amount\n",
        "fixtures/login.py": "def login(user, password):\n    return True\n",
        "examples.py": (
            'REFUND_AMOUNT_TERMS = {"计算退款金额": "refund_amount", "分期付款": "installment payment"}\n'
            'INSTALLMENT_PAYMENT_GLOSSARY = "分期付款的术语"\n'
            '# 这里记录 SQLite 怎么打开外键检查，以及怎么登入账号。\n'
            'def heartbeat():\n    return True\n'
        ),
    })
    project_id, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project_id)["status"] == "success"
    project = db_session.get(Project, project_id)
    build_semantic_index(db_session, project)

    for question in ("用户登录时系统会检查什么？", "登入账号之前会核验哪些凭据？"):
        hits = search_code(db_session, project, question)
        assert any(hit["symbol"] == "AuthService.login" and "verify_password" in hit["content"] for hit in hits)
        assert all("fixtures/" not in hit["file"] for hit in hits)
        assert hits == search_code(db_session, project, question)
    for question in ("SQLite 如何启用外键约束？", "SQLite 连接在哪里打开外键检查？"):
        hits = search_code(db_session, project, question)
        assert any(hit["file"] == "backend/app/core/database.py" and "PRAGMA foreign_keys=ON" in hit["content"] for hit in hits)
    for question in ("系统怎样计算退款金额？", "支付接口是否支持分期付款？", "火星地震监测站的传感器在哪里？"):
        assert search_code(db_session, project, question) == []


def sent_locations(model):
    body = model.call_args.args[1].split("代码证据：\n", 1)[1]
    return [(path, int(start), int(end)) for path, start, end in re.findall(
        r"(?m)^\[\d+\] ([^:\n]+):(\d+)-(\d+)", body,
    )]


@pytest.fixture
def evidence_project(client, auth_header):
    files_to_read = (
        "parsing/file_scanner.py", "agents/retrieval.py", "services/auth_service.py",
        "services/index_service.py", "parsing/__init__.py", "parsing/dependency_analyzer.py",
    )
    with ZipFile(SOURCE_ARCHIVE) as archive:
        files = {"backend/app/" + name: archive.read("backend/app/" + name) for name in files_to_read}
    files["docs/encoding.py"] = 'def detect_python_encoding():\n    return "legacy"\n'
    files["examples/encoding.py"] = '# 编码声明错误，Python 解码失败时记录诊断\nreason = "test"\n'
    project_id, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project_id)["status"] == "success"
    return project_id


@pytest.mark.parametrize(("question", "expected"), [
    ("读取 Python 源文件时怎样判断文件编码？", [("parsing/file_scanner.py", 56, 60), ("parsing/file_scanner.py", 160, 167)]),
    ("扫描 Python 文件时，如果编码声明或解码出错会怎么记录？", [("parsing/file_scanner.py", 160, 167)]),
    ("登入之前，系统会验证哪些账户资料？", [("services/auth_service.py", 42, 54)]),
    ("重新解析过程里有文件报错了，之前建好的源码索引会被删掉吗？",
     [("services/index_service.py", 260, 283), ("services/index_service.py", 97, 111)]),
])
def test_evidence_and_paraphrases_reach_the_model(client, auth_header, evidence_project, model, question, expected):
    model.return_value.content = reply("证据中可以定位具体实现 [1]。", citations=[{"id": 1}])
    record = ask(client, auth_header, evidence_project, question)
    assert record["status"] == "answered", record
    sent = sent_locations(model)
    for path, start, end in expected:
        actual = {line for file, first, last in sent if file == "backend/app/" + path
                  for line in range(first, last + 1)}
        assert set(range(start, end + 1)) <= actual, sent
    assert all(not path.startswith("docs/") for path, _, _ in sent)
    if expected[0][1] == 56:
        scanner = next(i for i, (path, start, end) in enumerate(sent)
                       if path.endswith("file_scanner.py") and start <= 56 and end >= 60)
        old_read = next((i for i, (path, _, _) in enumerate(sent)
                         if path.endswith("agents/retrieval.py")), len(sent))
        assert scanner < old_read


def test_encoding_companions_generalize_to_a_small_repository(client, auth_header, model):
    project_id, _ = create(client, auth_header, {
        "ingest/codec.py": """import io
import tokenize

def detect_member_charset(raw):
    charset, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
    return raw.decode(charset)

def scan_package(members):
    for filename, content in members:
        try:
            detect_member_charset(content)
        except UnicodeError:
            yield {"status": "failed", "message": "字符集解码失败", "path": filename}
""",
        "legacy.py": """def read_python_file(file):
    with open(file, encoding="utf-8") as source:
        return source.read()
""",
        "docs/encoding.py": "def detect_member_charset(raw):\n    return 'private dummy'\n",
    })
    assert run_task(client, auth_header, project_id)["status"] == "success"
    model.return_value.content = reply("能够定位字符集检测和扫描异常 [1]。", citations=[{"id": 1}])
    row = ask(client, auth_header, project_id, "读取 Python 文件时怎么识别字符集？")
    assert row["status"] == "answered"
    locations = sent_locations(model)
    assert locations[0] == ("ingest/codec.py", 4, 6)
    assert ("ingest/codec.py", 8, 13) in locations
    assert all(not path.startswith("docs/") for path, _, _ in locations)


def test_context_budget_keeps_full_small_companion_after_a_large_window():
    def hit(path, lines, anchor):
        return {
            "file": path, "start_line": 1, "end_line": len(lines), "content": "\n".join(lines),
            "revision": "v1", "_anchor_line": anchor,
        }

    lines = ["read_settings()"] * 45 + ["detect_encoding(raw)"] + ["validate_settings()"] * 40
    companion = ["try:", "    decode(raw)", "except UnicodeError:", "    diagnostics.append('failed')"]
    sent, body = prepare_context(
        [hit("reader.py", lines, 46), hit("scanner.py", companion, 3)], "v1", 1000,
    )
    assert len(body) <= 1000
    assert [item["file"] for item in sent] == ["reader.py", "scanner.py"]
    assert "detect_encoding(raw)" in sent[0]["content"]
    assert (sent[1]["start_line"], sent[1]["end_line"], sent[1]["content"]) == (1, 4, "\n".join(companion))


@pytest.mark.parametrize(("text", "status", "reason"), [
    ("配送费为 15 元 [1]。", "answered", None),
    ("配送费为 15 元。", "failed", "正文"),
    ("配送免费 [1]。", "failed", "不符"),
    ("配送费为 16 元 [1]。", "failed", "不符"),
    ("配送费为 15 元 [1]。配送可以预约。", "failed", "正文"),
])
def test_literal_fee_and_prose_citations(client, auth_header, model, text, status, reason):
    project_id, _ = create(client, auth_header, {
        "shipping.py": 'def delivery_fee_yuan() -> int:\n    """固定配送费，单位为元。"""\n    return 15\n',
    })
    assert run_task(client, auth_header, project_id)["status"] == "success"
    model.return_value.content = reply(text, citations=[{"id": 1}])
    record = ask(client, auth_header, project_id, "delivery fee yuan")
    assert record["status"] == status, record
    if reason:
        assert reason in record["reason"] and record["citation_ids"] == []
    else:
        assert record["citation_ids"] == [1]


def test_structured_citations_cannot_add_unused_evidence(client, auth_header, model):
    project_id, _ = create(client, auth_header, {"a.py": AUTH_CODE, "b.py": AUTH_CODE})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    model.return_value.content = reply("密码校验失败会抛出异常 [1]。", citations=[{"id": 1}, {"id": 2}])
    record = ask(client, auth_header, project_id)
    assert record["status"] == "failed" and "正文" in record["reason"]


def test_simple_literal_status_contradiction(client, auth_header, model):
    project_id, _ = create(client, auth_header, {"queue.py": 'def queue_status():\n    return "ready"\n'})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    model.return_value.content = reply("状态为 failed [1]。", citations=[{"id": 1}])
    assert ask(client, auth_header, project_id, "queue status")["status"] == "failed"
    model.return_value.content = reply("状态为 ready [1]。", citations=[{"id": 1}])
    assert ask(client, auth_header, project_id, "queue status")["status"] == "answered"


def test_single_function_chunks_merge_and_same_name_is_locatable(client, auth_header, db_session, model):
    other = "\n" + AUTH_CODE
    project_id, _ = create(client, auth_header, {"auth.py": AUTH_CODE, "account.py": other})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    project = db_session.get(Project, project_id)
    build_semantic_index(db_session, project)
    hits = search_code(db_session, project, "check password")
    assert {(hit["file"], hit["start_line"], hit["symbol"]) for hit in hits} == {
        ("auth.py", 1, "check_password"), ("account.py", 2, "check_password"),
    }
    assert all(hit["sources"] == ["keyword", "semantic"] for hit in hits)
    assert all(hit["revision"] == project.last_index_version for hit in hits)
    db_session.commit()
    model.return_value.content = reply(citations=[{"id": 1}, {"id": 2}, {"id": 1}])
    record = ask(client, auth_header, project_id)
    assert record["status"] == "answered"
    assert record["functions"] == ["check_password"]
    assert record["citation_ids"] == [1, 2]
    assert {(item["file"], item["start_line"], item["symbol"]) for item in record["function_locations"]} == {
        ("auth.py", 1, "check_password"), ("account.py", 2, "check_password"),
    }


@pytest.mark.parametrize(("result", "status", "reason"), [
    (reply(citations=[{"id": 1, "quote": 'raise ValueError("invalid password")'}]), "answered", None),
    (reply("现有源码未显示该条件。", sufficient=False), "insufficient_evidence", "证据不足"),
    (reply("无法确定 [1]。", sufficient=False, citations=[{"id": 1}]), "failed", "空引用"),
    (reply(), "failed", "缺少"),
    (reply(citations=[{"id": 9}]), "failed", "编号"),
    (reply("密码不对。[9]", citations=[{"id": 1}]), "failed", "编号"),
    (reply("密码不对。[100000000000000000000]", citations=[{"id": 1}]), "failed", "编号"),
    (reply(citations=[{"id": 1, "quote": "return missing"}]), "failed", "引文"),
    (reply("  ", citations=[{"id": 1}]), "failed", "空回答"),
    ("", "failed", "空回答"),
    ("plain answer [1]", "failed", "格式"),
    (TimeoutError("private connection detail"), "failed", "超时"),
    (RuntimeError("private connection detail"), "failed", "不可用"),
])
def test_qa_validates_model_result(client, auth_header, auth_project, model, result, status, reason):
    if isinstance(result, Exception):
        model.side_effect = result
    else:
        model.return_value.content = result
    record = ask(client, auth_header, auth_project, "  check password   ")
    assert record["question"] == "check password"
    assert record["status"] == status
    if status == "answered":
        assert record["evidence"][0]["content"] == AUTH_CODE.rstrip("\n")
        assert record["evidence"][0]["id"] == 1
        assert record["reason"] is None
    else:
        assert reason in record["reason"] and "private connection detail" not in record["reason"]
        assert record["evidence"] == []
    restored = client.get(f"/api/questions/{record['id']}", headers=auth_header).json()["data"]
    assert restored == record


def test_empty_question_and_no_hits_do_not_call_model(client, auth_header, auth_project, model):
    response = client.post(f"/api/projects/{auth_project}/questions", headers=auth_header, json={"question": "　 \n  "})
    assert response.status_code == 422
    assert ask(client, auth_header, auth_project, "系统怎样计算退款金额？")["status"] == "insufficient_evidence"
    model.assert_not_called()


def test_citations_allow_code_subscripts_in_prose(client, auth_header, auth_project, model):
    answer = "示例 `values[0]` 的下标与密码校验无关 [1]。\n```python\nitems[2]\n```"
    model.return_value.content = reply(answer, citations=[{"id": 1}])
    record = ask(client, auth_header, auth_project)
    assert record["status"] == "answered" and record["answer"] == answer


def test_static_query_logic_and_current_data_use_different_evidence(client, auth_header, model):
    source = "def count_orders(db):\n    return db.query(Order).count()\n"
    project_id, _ = create(client, auth_header, {"orders.py": source})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    for question in ("目前线上一共有多少条订单？", "How many orders are there right now?"):
        assert ask(client, auth_header, project_id, question)["status"] == "insufficient_evidence"
    model.assert_not_called()
    model.return_value.content = reply("对订单查询结果计数 [1]。", citations=[{"id": 1}])
    assert ask(client, auth_header, project_id, "代码如何计算订单数量？")["status"] == "answered"


@pytest.mark.parametrize(("mode", "key", "reason"), [
    ("off", "test-only", "关闭"),
    ("rule", "test-only", "规则模式"),
    ("auto", "", "配置"),
])
def test_disabled_model_is_not_constructed(client, auth_header, auth_project, monkeypatch, mode, key, reason):
    monkeypatch.setattr(get_settings(), "llm_enabled", mode)
    monkeypatch.setattr(get_settings(), "llm_api_key", key)
    with patch("app.api.qa.LLMProvider") as provider:
        record = ask(client, auth_header, auth_project)
    provider.assert_not_called()
    assert record["status"] == "failed" and reason in record["reason"]


def test_parallel_questions_reuse_vectors_after_timeout(client, auth_header, auth_project, test_database, db_session, model):
    chunks = db_session.scalars(select(CodeChunk).where(CodeChunk.project_id == auth_project)).all()
    revision = db_session.get(Project, auth_project).last_index_version
    for chunk in chunks:
        chunk.semantic_vector = "[0.1]"
        chunk.index_revision = revision
    db_session.commit()

    writes = []
    both_models = Barrier(2, timeout=8)

    def observe(conn, cursor, statement, parameters, context, executemany):
        if statement.lower().startswith("update code_chunks"):
            writes.append(statement)

    def timeout(*args, **kwargs):
        both_models.wait()
        raise TimeoutError()

    model.side_effect = timeout
    engine = test_database["engine"]
    event.listen(engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(ask, client, auth_header, auth_project) for _ in range(2)]
            results = [request.result(timeout=15) for request in requests]
        assert all("超时" in record["reason"] for record in results)
        assert writes
        writes.clear()
        model.side_effect = None
        model.return_value.content = reply(citations=[{"id": 1}])
        assert ask(client, auth_header, auth_project)["status"] == "answered"
        assert writes == []
    finally:
        event.remove(engine, "before_cursor_execute", observe)


def test_context_budget_uses_source_lines_and_metadata(client, auth_header, model, monkeypatch, record_property):
    prefix = "def reconcile_session(key):\n" + "    pass\n" * 107
    prefix += ('    detail = "' + ("x" * 400) + '"\n') * 18
    source = prefix + "    if not verify_session_token(key):\n        raise ValueError('invalid token')\n    return key\n"
    project_id, _ = create(client, auth_header, {"subsystem/security.py": source})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    monkeypatch.setattr(get_settings(), "llm_max_context_chars", 1000)
    model.return_value.content = reply(citations=[{"id": 1}])
    record = ask(client, auth_header, project_id, "verify session token")
    assert record["status"] == "answered", record
    prompt = model.call_args.args[1].split("代码证据：\n", 1)[1]
    assert len(prompt) <= 1000
    assert "verify_session_token" in prompt
    assert record["evidence"][0]["start_line"] > 109
    record_property("evidence_chars", len(prompt))
    record_property("cited_range", f"{record['evidence'][0]['start_line']}-{record['evidence'][0]['end_line']}")
    for evidence in record["evidence"]:
        start, end = evidence["start_line"], evidence["end_line"]
        assert evidence["content"] == "\n".join(source.splitlines()[start - 1:end])
        assert re.search(rf"\[{evidence['id']}\] {evidence['file']}:{start}-{end}", prompt)


def test_budget_rejects_when_the_matching_line_cannot_be_sent(client, auth_header, model, monkeypatch):
    source = 'def process():\n    return verify_checksum("' + ("a" * 1100) + '")\n'
    project_id, _ = create(client, auth_header, {"main.py": source})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    monkeypatch.setattr(get_settings(), "llm_max_context_chars", 1000)
    assert ask(client, auth_header, project_id, "verify checksum")["status"] == "insufficient_evidence"
    model.assert_not_called()


def test_budget_can_send_the_next_matching_excerpt(client, auth_header, model, monkeypatch):
    implementation = "return verify_checksum(data)"
    files = {
        "a.py": "def handler(data):\n" + " " * 1100 + implementation + "\n",
        "b.py": f"def handler(data):\n    {implementation}\n",
    }
    project_id, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project_id)["status"] == "success"
    monkeypatch.setattr(get_settings(), "llm_max_context_chars", 1000)
    model.return_value.content = reply("调用校验函数 [1]。", citations=[{"id": 1}])
    record = ask(client, auth_header, project_id, "verify checksum")
    assert record["status"] == "answered" and record["evidence"][0]["file"] == "b.py"


def test_unicode_string_keeps_physical_lines_and_old_chunks_can_be_reparsed(client, auth_header, model, db_session):
    source = 'BANNER = "start\u2028end"\r\n\r\ndef verify_checksum(data):\r\n    return compute_checksum(data)\r\n'
    project_id, _ = create(client, auth_header, {"checksum.py": source})
    assert run_task(client, auth_header, project_id)["status"] == "success"
    model.return_value.content = reply(
        "交给校验函数计算 [1]。", citations=[{"id": 1, "quote": "return compute_checksum(data)"}],
    )
    expected = "def verify_checksum(data):\n    return compute_checksum(data)"

    def check_location():
        result = ask(client, auth_header, project_id, "compute checksum")
        assert result["status"] == "answered", result
        item = result["evidence"][0]
        assert (item["start_line"], item["end_line"], item["content"]) == (3, 4, expected)

    check_location()
    old_module = db_session.scalar(select(CodeChunk).where(
        CodeChunk.project_id == project_id, CodeChunk.chunk_type == "module",
    ))
    old_module.content = "\n".join(source.splitlines())
    old_module.content_hash = sha256_text(old_module.content)
    old_module.end_line = len(source.splitlines())
    db_session.get(SourceFile, old_module.file_id).line_count = old_module.end_line
    db_session.commit()
    assert run_task(client, auth_header, project_id)["status"] == "success"
    check_location()


def test_upload_replacement_during_model_call_keeps_the_original_snapshot(client, auth_header, auth_project, model):
    updated = AUTH_CODE.replace("invalid password", "changed on disk")
    upload = _upload(client, auth_header, {"auth.py": updated})

    def replace_source(*args, **kwargs):
        response = client.patch(f"/api/projects/{auth_project}", headers=auth_header, json={"upload_id": upload})
        assert response.status_code == 200, response.text
        assert run_task(client, auth_header, auth_project)["status"] == "success"
        return model.return_value

    model.return_value.content = reply(citations=[{"id": 1}])
    model.side_effect = replace_source
    old = ask(client, auth_header, auth_project)
    model.side_effect = None
    new = ask(client, auth_header, auth_project)
    assert old["status"] == new["status"] == "answered"
    assert old["source_revision"] != new["source_revision"]
    assert old["evidence"][0]["content"] == AUTH_CODE.rstrip("\n")
    assert new["evidence"][0]["content"] == updated.rstrip("\n")
    assert new["evidence"][0]["revision"] == new["source_revision"]
    assert client.get(f"/api/questions/{old['id']}", headers=auth_header).json()["data"] == old
    history = client.get(f"/api/projects/{auth_project}/questions", headers=auth_header).json()["data"]
    assert [item["id"] for item in history] == [new["id"], old["id"]]


def test_failed_parse_cannot_serve_retained_index(client, auth_header, auth_project, test_database, model):
    model.return_value.content = reply(citations=[{"id": 1}])
    original = ask(client, auth_header, auth_project)
    with test_database["session_factory"]() as db:
        upload = db.get(Project, auth_project).repository.upload_id
    overwrite(test_database, upload, {"auth.py": "def broken(:\n"})
    assert run_task(client, auth_header, auth_project)["status"] == "failed"
    model.reset_mock()
    failed = ask(client, auth_header, auth_project)
    assert failed["status"] == "failed" and "解析" in failed["reason"]
    model.assert_not_called()
    assert client.get(f"/api/questions/{original['id']}", headers=auth_header).json()["data"] == original


def test_project_replaced_before_evidence_is_fixed_requires_a_new_question(
    client, auth_header, auth_project, model, monkeypatch,
):
    from app.api import qa

    upload = _upload(client, auth_header, {"auth.py": AUTH_CODE.replace("enabled", "active")})
    lock = qa.lock_current_index

    def replace_then_lock(db, project):
        response = client.patch(f"/api/projects/{auth_project}", headers=auth_header, json={"upload_id": upload})
        assert response.status_code == 200
        assert run_task(client, auth_header, auth_project)["status"] == "success"
        return lock(db, project)

    monkeypatch.setattr(qa, "lock_current_index", replace_then_lock)
    stale = ask(client, auth_header, auth_project)
    assert stale["status"] == "failed" and "重新提问" in stale["reason"]
    assert stale["evidence"] == []
    model.assert_not_called()

    monkeypatch.setattr(qa, "lock_current_index", lock)
    model.return_value.content = reply(citations=[{"id": 1}])
    fresh = ask(client, auth_header, auth_project)
    assert fresh["status"] == "answered" and fresh["source_revision"] != stale["source_revision"]


def test_answer_cannot_enter_a_recreated_project_with_a_reused_id(client, auth_header, auth_project, model):
    def recreate(*args, **kwargs):
        deleted = client.delete(f"/api/projects/{auth_project}", headers=auth_header)
        assert deleted.status_code == 200, deleted.text
        new, _ = create(client, auth_header, {"new.py": "def new_entry():\n    return 2\n"})
        assert new == auth_project
        return model.return_value

    model.return_value.content = reply(citations=[{"id": 1}])
    model.side_effect = recreate
    response = client.post(f"/api/projects/{auth_project}/questions", headers=auth_header,
                           json={"question": "check password"})
    assert response.status_code == 409
    assert client.get(f"/api/projects/{auth_project}/questions", headers=auth_header).json()["data"] == []


def test_legacy_history_and_per_account_access(client, auth_header, auth_project, db_session):
    project = db_session.get(Project, auth_project)
    evidence = {"file": "old.py", "start_line": 1, "end_line": 1, "content": "old()", "symbol": "old"}
    record = QARecord(project_id=auth_project, user_id=project.owner_id, question="old question", answer="old answer [1]",
                      status="answered", source_revision="old-revision", functions_json=["old"], evidence_json=[evidence])
    db_session.add(record)
    db_session.commit()
    path = f"/api/questions/{record.id}"
    detail = client.get(path, headers=auth_header).json()["data"]
    assert detail["evidence"] == [evidence] and detail["functions"] == ["old"]
    stranger = client.post("/api/auth/register", json={
        "email": "other@example.com", "password": "password123", "nickname": "Other",
    }).json()["data"]["access_token"]
    other_headers = {"Authorization": f"Bearer {stranger}"}
    assert client.get(path, headers=other_headers).status_code == 404
    assert client.get(f"/api/projects/{auth_project}/questions", headers=other_headers).status_code == 403
    assert client.post(f"/api/projects/{auth_project}/questions", headers=other_headers,
                       json={"question": "check password"}).status_code == 403
