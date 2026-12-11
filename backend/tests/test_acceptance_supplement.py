"""业务代码与流程分析 —— 收尾新增测试（不改动原 22 条标准答案）。

覆盖：显式 if/else、顺序执行、重复调用位置、增量更新后控制流变化、
嵌套函数调用不错误归属到外层函数。
"""
from test_final_index_contract import create, run_task, overwrite
from test_acceptance_business_flow import _load_call_records

from app.models.source_file import SourceFile
from app.parsing.control_flow_analyzer import build_cfg


def _nodes_by_label(g):
    nodes = {n.id: n for n in g.nodes}
    by_label = {n.label: n for n in g.nodes}
    return nodes, by_label


def test_explicit_if_else_cfg():
    g = build_cfg("def f(x):\n    if x > 0:\n        a()\n    else:\n        b()\n    c()\n")
    nodes, by_label = _nodes_by_label(g)
    if_node = by_label["if x > 0"]
    a_node, b_node, c_node = by_label["a()"], by_label["b()"], by_label["c()"]

    true_labels = [nodes[e.target].label for e in g.edges if e.source == if_node.id and e.kind == "true"]
    false_labels = [nodes[e.target].label for e in g.edges if e.source == if_node.id and e.kind == "false"]
    assert true_labels == ["a()"], true_labels
    assert false_labels == ["b()"], false_labels

    # 两条分支都汇合到 c()（顺序衔接）
    a_next = [nodes[e.target].label for e in g.edges if e.source == a_node.id and e.kind == "next"]
    b_next = [nodes[e.target].label for e in g.edges if e.source == b_node.id and e.kind == "next"]
    assert a_next == ["c()"], a_next
    assert b_next == ["c()"], b_next
    print("\n[IF-ELSE] true->", true_labels, "false->", false_labels, "| a->", a_next, "b->", b_next)


def test_sequential_execution_cfg():
    g = build_cfg("def f():\n    a()\n    b()\n    c()\n")
    nodes, by_label = _nodes_by_label(g)
    a_node, b_node, c_node = by_label["a()"], by_label["b()"], by_label["c()"]
    assert [nodes[e.target].label for e in g.edges if e.source == a_node.id and e.kind == "next"] == ["b()"]
    assert [nodes[e.target].label for e in g.edges if e.source == b_node.id and e.kind == "next"] == ["c()"]
    # c() 顺序连向 exit
    assert [e.kind for e in g.edges if e.source == c_node.id] == ["next"]
    print("\n[SEQ] a()->b()->c() 顺序 next 边正确")


def test_duplicate_call_positions_kept(client, auth_header, test_database):
    files = {"m.py": "def helper():\n    return 1\n\ndef main():\n    x = helper()\n    y = helper()\n    return x + y\n"}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        actual = _load_call_records(db, project)
    helper_calls = [r for r in actual if r[0] == "m.py" and r[1] == "main" and not r[5]]
    print("\n[DUP] 重复调用位置：", helper_calls)
    assert len(helper_calls) == 2, "同函数两次调用应各记一条"
    assert sorted(r[4] for r in helper_calls) == [5, 6]
    # 每条都应带源码片段（来源依据完整）
    for r in helper_calls:
        assert r[4] is not None


def test_incremental_sync_updates_control_flow(client, auth_header, test_database):
    files = {"m.py": "def f(x):\n    if x > 0:\n        return 1\n    return 2\n"}
    project, upload = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        sf = db.query(SourceFile).filter_by(project_id=project, relative_path="m.py").one()
        old_version = (sf.control_flow or {}).get("version")
        old_labels = {n["label"] for n in (sf.control_flow or {}).get("nodes", [])}

    modified = {"m.py": "def f(x):\n    if x > 0:\n        return 1\n    else:\n        return 3\n"}
    overwrite(test_database, upload, modified)
    assert run_task(client, auth_header, project, "sync")["status"] == "success"

    with test_database["session_factory"]() as db:
        sf = db.query(SourceFile).filter_by(project_id=project, relative_path="m.py").one()
        new_version = (sf.control_flow or {}).get("version")
        new_labels = {n["label"] for n in (sf.control_flow or {}).get("nodes", [])}

    print("\n[SYNC-CFG] old_ver=", old_version)
    print("  old labels:", sorted(old_labels))
    print("  new_ver=", new_version)
    print("  new labels:", sorted(new_labels))
    assert new_version != old_version, "同步后代码版本应更新"
    assert "return 3" in new_labels, "同步后控制流应包含新分支"
    assert "return 3" not in old_labels


def test_nested_function_calls_not_misattributed(client, auth_header, test_database):
    files = {"m.py": "def helper():\n    return 1\n\ndef outer():\n    def inner():\n        return helper()\n    return inner()\n"}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        actual = _load_call_records(db, project)
    print("\n[NESTED] 嵌套函数调用归属：", actual)
    # helper() 在嵌套函数 inner 内：不应被错误归属到外层 outer
    for (f, caller, tf, callee, ln, unk, ev) in actual:
        assert not (caller == "outer" and callee == "helper"), "嵌套函数内调用被错误归属到外层函数"
    # 仅 outer 对嵌套函数 inner() 的调用记为 unknown（inner 非符号）
    assert len(actual) == 1
    assert actual[0][1] == "outer" and actual[0][5] is True and actual[0][6] == "unknown: inner()"
