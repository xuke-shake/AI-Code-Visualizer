"""函数级调用关系识别（extract_calls）的契约测试。"""
import pytest

from test_final_index_contract import create, run_task

from app.models.dependency import Dependency
from app.models.source_file import SourceFile
from app.models.symbol import Symbol


def _call_edges(db, project):
    """返回 [(source_qualified_name, target_qualified_name)]，target 未解析时为 None。"""
    edges = []
    for dep in db.query(Dependency).filter_by(project_id=project, relation_type="calls").all():
        src = db.get(Symbol, dep.source_symbol_id) if dep.source_symbol_id else None
        tgt = db.get(Symbol, dep.target_symbol_id) if dep.target_symbol_id else None
        edges.append((src.qualified_name if src else None, tgt.qualified_name if tgt else None))
    return sorted(edges)


def test_same_file_function_call(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def helper():\n    return 1\n\ndef main():\n    return helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == [("main", "helper")]


def test_cross_file_call_via_from_import(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "from helpers import greet\n\ndef main():\n    return greet()\n",
        "helpers.py": "def greet():\n    return 'hi'\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == [("main", "greet")]


def test_cross_file_call_via_import(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "import helpers\n\ndef main():\n    return helpers.greet()\n",
        "helpers.py": "def greet():\n    return 'hi'\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == [("main", "greet")]


def test_method_call_resolves_within_class(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "class C:\n    def helper(self):\n        return 1\n    def main(self):\n        return self.helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == [("C.main", "C.helper")]


def test_builtin_calls_are_not_recorded(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def main():\n    print('x')\n    return len([1, 2])\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == []


def test_duplicate_calls_are_deduplicated(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def helper():\n    return 1\n\ndef main():\n    return helper() + helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert _call_edges(db, project) == [("main", "helper")]


def test_call_records_line_snippet_and_version(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def helper():\n    return 1\n\ndef main():\n    return helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        dep = db.query(Dependency).filter_by(project_id=project, relation_type="calls").one()
        sf = db.query(SourceFile).filter_by(project_id=project, relative_path="main.py").one()
        assert dep.line_number == 5
        assert dep.code_snippet == "helper()"
        assert dep.version == sf.file_hash


def test_unresolved_call_recorded_as_unknown(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def main():\n    return missing_helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        dep = db.query(Dependency).filter_by(project_id=project, relation_type="calls").one()
        assert dep.target_symbol_id is None and dep.target_file_id is None
        assert dep.evidence == "unknown: missing_helper()"
        assert float(dep.confidence) == 20


def test_distinct_unknown_calls_are_not_collapsed(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "main.py": "def main():\n    a = foo()\n    b = bar()\n    return a + b\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        deps = db.query(Dependency).filter_by(project_id=project, relation_type="calls").all()
        assert sorted(d.evidence for d in deps) == ["unknown: bar()", "unknown: foo()"]


def test_extract_calls_raises_on_syntax_error():
    from app.parsing.dependency_analyzer import extract_calls

    with pytest.raises(SyntaxError):
        extract_calls(None, 1, 1, "def broken(:\n    pass\n")


def test_extract_imports_raises_on_syntax_error():
    from app.parsing.dependency_analyzer import extract_imports

    with pytest.raises(SyntaxError):
        extract_imports(None, 1, 1, "def broken(:\n    pass\n")


def test_relationships_endpoint_exposes_calls_and_functions(client, auth_header):
    project, _ = create(client, auth_header, {
        "main.py": "def helper():\n    return 1\n\ndef main():\n    return helper()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    resp = client.get(f"/api/projects/{project}/relationships", headers=auth_header)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    funcs = [f["qualified_name"] for f in data["functions"]]
    assert "helper" in funcs and "main" in funcs
    assert len(data["calls"]) == 1
    call = data["calls"][0]
    assert call["caller"] == "main" and call["callee"] == "helper"
    assert call["line_number"] == 5 and call["unknown"] is False
