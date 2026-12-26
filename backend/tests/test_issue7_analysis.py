"""对比固定人工标注，并从新会话读取逐处调用和实际 CFG 边。"""
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

import pytest

from app.models.dependency import Dependency
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from test_final_index_contract import create, run_task


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "issue7"


def call_rows(db, project):
    paths = {row.id: row.relative_path for row in db.query(SourceFile).filter_by(project_id=project)}
    names = {row.id: row.qualified_name for row in db.query(Symbol).filter_by(project_id=project)}
    rows = []
    for edge in db.query(Dependency).filter(
        Dependency.project_id == project, Dependency.relation_type.in_(("calls", "unknown_call")),
    ):
        target = f"{paths[edge.target_file_id]}::{names[edge.target_symbol_id]}" if edge.target_symbol_id else None
        for site in getattr(edge, "call_sites", None) or []:
            rows.append((edge.id, paths[edge.source_file_id], target, paths.get(edge.target_file_id), site))
    return rows


def test_issue7_appendix_calls_match_independent_annotations(client, auth_header, test_database):
    root = EXAMPLES / "calls"
    files = {file.relative_to(root).as_posix(): file.read_bytes() for file in root.rglob("*.py")}
    expected = json.loads((EXAMPLES / "expected_calls.json").read_text(encoding="utf-8"))
    project, _ = create(client, auth_header, files)
    task = run_task(client, auth_header, project)
    assert task["status"] == "success"
    with test_database["session_factory"]() as db:
        rows = call_rows(db, project)
    lines = files["main.py"].splitlines()
    wanted = {}
    for line, caller, expr, target, _ in expected:
        col = lines[line - 1].rindex(expr.encode())
        wanted["main.py", line, col, caller] = (target, "resolved" if target else "unknown", expr, col + len(expr))
    actual = {
        (path, site["start_line"], site["start_col"], site["caller"]):
            (target, site["status"], site["source"], site["end_col"])
        for _, path, target, _, site in rows
    }
    assert actual == wanted
    assert len(rows) == task["result_json"]["call_sites"] == 24
    for _, path, _, _, site in rows:
        assert site["end_line"] == site["start_line"]
        assert site["version"] == sha256(files[path]).hexdigest()


def test_issue7_scope_bindings_do_not_guess_by_short_name(client, auth_header, test_database):
    files = {
        "util.py": "def charge(x): return x\nclass Rules:\n    def check(self): return 1\n",
        "main.py": """from util import charge
from util import Rules as Limits
import util
import math
def use(value, adapter):
    charge(value)
    Limits.check(adapter)
    util.missing(value)
    math.sqrt(value)
    len([])
    charge = adapter
    charge(value)
def replace(value, adapter):
    from util import charge
    charge(value)
    charge = adapter
    charge(value)
def branch(value, adapter):
    if value:
        from util import charge as estimate
        estimate(value)
    else:
        estimate = adapter
    estimate(value)
def builtin_shadow(len, value):
    return len(value)
class Own:
    def charge(self, value): return value
    def go(self, value):
        charge(value)
        self.charge(value)
        self = value
        self.charge(value)
""",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        rows = call_rows(db, project)
    actual = {
        (site["caller"], site["start_line"]): (target, hint, site["status"])
        for _, _, target, hint, site in rows
    }
    assert actual == {
        ("use", 6): (None, None, "unknown"),
        ("use", 7): ("util.py::Rules.check", "util.py", "resolved"),
        ("use", 8): (None, "util.py", "unknown"),
        ("use", 12): (None, None, "unknown"),
        ("replace", 15): ("util.py::charge", "util.py", "resolved"),
        ("replace", 17): (None, None, "unknown"),
        ("branch", 21): ("util.py::charge", "util.py", "resolved"),
        ("branch", 24): (None, None, "unknown"),
        ("builtin_shadow", 26): (None, None, "unknown"),
        ("Own.go", 30): ("util.py::charge", "util.py", "resolved"),
        ("Own.go", 31): ("main.py::Own.charge", "main.py", "resolved"),
        ("Own.go", 33): (None, None, "unknown"),
    }


@pytest.mark.parametrize("unrelated", [
    "if __name__ == '__main__':\n    print(fee(2))\n",
    'LABEL = "left\u2028right"\n',
])
def test_issue7_module_exports_are_resolved_from_python_bindings(
    client, auth_header, test_database, unrelated,
):
    files = {
        "util.py": "def fee(value): return value\n" + unrelated,
        "orders.py": "from util import fee\n\ndef bill(value): return fee(value)\n",
    }
    project, _ = create(client, auth_header, files)
    for operation in ("parse", "parse", "sync"):
        task = run_task(client, auth_header, project, operation)
        assert task["status"] == "success", task
        with test_database["session_factory"]() as db:
            [(_, _, target, _, call)] = call_rows(db, project)
            assert target == "util.py::fee" and call["status"] == "resolved"


def test_issue7_omit_known_constructors_preserve_method_and_shadowed_calls(client, auth_header, test_database):
    files = {
        "lib.py": "class Calc:\n    def total(self, a, b): return a + b\n",
        "app.py": """from lib import Calc
import lib

def make():
    c = Calc()
    d = lib.Calc()
    return c.total(1, 2)

def shadow(Calc):
    return Calc()

def known():
    return lib.Calc.total(Calc(), 1, 2)
""",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        rows = call_rows(db, project)
    assert sorted((site["caller"], site["evidence"], site["status"], target)
                  for _, _, target, _, site in rows) == [
        ("known", "lib.Calc.total()", "resolved", "lib.py::Calc.total"),
        ("make", "c.total()", "unknown", None),
        ("shadow", "Calc()", "unknown", None),
    ]


@pytest.mark.parametrize("operation", ["parse", "sync"])
def test_issue7_refresh_legacy_constructor_sites_without_changing_source_ids(
    client, auth_header, test_database, monkeypatch, operation,
):
    from app.parsing.dependency_analyzer import _CallTargets
    from test_issue7_index import committed_index
    from test_r04_r06_contract import _analyze

    project, _ = create(client, auth_header, {
        "lib.py": "class Cart: pass\n",
        "orders.py": (
            "from lib import Cart\n"
            "def save(x): return x\n"
            "def create(): return save(Cart()), Cart(), Cart.factory()\n"
            "def shadow(Cart): return Cart()\n"
        ),
    })
    original = _CallTargets._definition_target

    def legacy_target(self, file_id, binding, attributes):
        # 旧版把类实例化记成目标文件已知、目标符号未知的调用。
        return original(self, file_id, binding, attributes) or (file_id, None)

    with monkeypatch.context() as patch:
        patch.setattr(_CallTargets, "_definition_target", legacy_target)
        old = run_task(client, auth_header, project)
        assert old["status"] == "success" and old["result_json"]["call_sites"] == 5
    diagram = _analyze(client, auth_header, project).json()["data"]["diagram_id"]
    with test_database["session_factory"]() as db:
        before = committed_index(db, project)
        legacy = [edge for edge in before[4] if edge[5] == "unknown_call" and edge[6] == "Cart()" and edge[4]]
        assert len(legacy) == 1 and len(legacy[0][7]) == 2

    for _ in range(2):
        result = run_task(client, auth_header, project, operation)
        assert result["status"] == "success", result
        assert result["result_json"]["call_sites"] == 3
        assert result["result_json"]["dependencies"] == len(before[4]) - 1
        with test_database["session_factory"]() as db:
            after = committed_index(db, project)
            assert after[:4] == before[:4] and after[5] == before[5]
            assert after[4] == [edge for edge in before[4] if edge not in legacy]
    saved = client.get(f"/api/diagrams/{diagram}", headers=auth_header).json()["data"]
    assert saved["is_outdated"] is False


def test_issue7_walrus_in_comprehension_can_shadow_an_import(client, auth_header, test_database):
    files = {
        "util.py": "def fee(value): return value\n",
        "orders.py": (
            "def bill(value, adapter):\n"
            "    from util import fee\n"
            "    [(fee := adapter) for _ in (0,)]\n"
            "    return fee(value)\n"
        ),
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        [(_, _, target, _, call)] = call_rows(db, project)
        assert target is None and call["status"] == "unknown"


def test_issue7_aliases_and_assignment_do_not_invent_a_receiver(client, auth_header, test_database):
    files = {
        "util.py": "def fee(value): return value\ndef audit(value): return value\n",
        "main.py": """from builtins import staticmethod as static, classmethod as class_only
import builtins
import util
class Rules:
    def store(self, x): return x
    @static
    def first(adapter, x): return adapter.store(x)
    @builtins.staticmethod
    def second(adapter, x): return adapter.store(x)
    @class_only
    def rule(owner, x): return owner.store(x)
def override(value, adapter):
    util.fee = adapter
    util.fee(value)
    return util.audit(value)
""",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        actual = {site["start_line"]: (site["caller"], target, site["status"])
                  for _, _, target, _, site in call_rows(db, project)}
    assert actual == {
        7: ("Rules.first", None, "unknown"),
        9: ("Rules.second", None, "unknown"),
        11: ("Rules.rule", "main.py::Rules.store", "resolved"),
        14: ("override", None, "unknown"),
        15: ("override", "util.py::audit", "resolved"),
    }


def test_issue7_property_receiver_and_direct_class_member_reassignment(
    client, auth_header, test_database,
):
    files = {
        "util.py": (
            "class Rate:\n    def calculate(self, x): return x\n"
            "Rate.calculate = lambda self, x: 2 * x\n"
        ),
        "main.py": """from util import Rate as Repriced
import util
class Rules:
    def verify(self, value): return value
    @property
    def ready(self): return self.verify(4)
def apply(value):
    return Repriced.calculate(None, value), util.Rate.calculate(None, value)
""",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert sorted((site["source"], target, site["status"])
                      for _, _, target, _, site in call_rows(db, project)) == [
            ("Repriced.calculate(None, value)", None, "unknown"),
            ("self.verify(4)", "main.py::Rules.verify", "resolved"),
            ("util.Rate.calculate(None, value)", None, "unknown"),
        ]


def test_issue7_repeated_calls_keep_each_position_on_a_single_edge(
    client, auth_header, test_database,
):
    code = (EXAMPLES / "flow.py").read_bytes()
    project, _ = create(client, auth_header, {"flow.py": code})
    for operation in ("parse", "parse", "sync"):
        assert run_task(client, auth_header, project, operation)["status"] == "success"
        with test_database["session_factory"]() as db:
            evidence = defaultdict(list)
            identities = defaultdict(set)
            for edge_id, _, target, _, site in call_rows(db, project):
                assert target == "flow.py::debit"
                caller = site["caller"]
                identities[caller].add(edge_id)
                evidence[caller].append((site["start_line"], site["start_col"], site["source"]))
        assert {caller: len(edges) for caller, edges in identities.items()} == {"bill": 1, "twice": 1}
        assert {caller: sorted(sites) for caller, sites in evidence.items()} == {
            "bill": [(4, 4, "debit(amount)"), (5, 11, "debit(amount + 1)")],
            "twice": [(8, 11, "debit(amount)"), (8, 26, "debit(amount + 2)")],
        }


def test_issue7_multiline_evidence_keeps_utf8_columns_and_source_newlines(
    client, auth_header, test_database,
):
    code = (
        'def debit(amount): return amount\r\n'
        'def bill(value):\r\n'
        '    return {"税": debit(\r\n'
        '        value + 1,\r\n'
        '    )}["税"]\r\n'
    ).encode("utf-8")
    project, _ = create(client, auth_header, {"orders.py": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        [(_, path, target, _, site)] = call_rows(db, project)
        assert path == "orders.py" and target == "orders.py::debit"
        assert (site["start_line"], site["start_col"], site["end_line"], site["end_col"]) == (3, 19, 5, 5)
        assert site["source"] == "debit(\r\n        value + 1,\r\n    )"
        file = db.query(SourceFile).filter_by(project_id=project).one()
        node = next(node for node in file.control_flow["nodes"]
                    if node["function"] == "bill" and node["kind"] == "return")
        assert node["source"] == 'return {"税": debit(\r\n        value + 1,\r\n    )}["税"]'
        assert site["version"] == file.control_flow["version"] == sha256(code).hexdigest()


def test_issue7_cfg_edges_and_nested_names_are_committed(client, auth_header, test_database):
    sources = {
        "flow.py": EXAMPLES / "flow.py",
        "file_scanner.py": ROOT / "backend/app/parsing/file_scanner.py",
        "main.py": ROOT / "examples/semester-acceptance/main.py",
        "auth.py": ROOT / "examples/semester-acceptance/auth.py",
    }
    data = {name: path.read_bytes() for name, path in sources.items()}
    project, _ = create(client, auth_header, data)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        files = {row.relative_path: row for row in db.query(SourceFile).filter_by(project_id=project)}
        main = files["main.py"]
        methods = db.query(Symbol).filter_by(file_id=main.id, kind="method").all()
        assert {method.qualified_name for method in methods} == {"Outer.Inner.run", "Outer.outer"}
        scopes = {node["function"] for node in main.control_flow["nodes"] if node["kind"] == "return"}
        assert "Outer.Inner.run" in scopes
        assert "Inner.run" not in scopes
        assert_node_text(main, data["main.py"], "Outer.Inner.run", "return", "return 1")

        flow = files["flow.py"]
        assert_branches(flow, "guarded", "if value < 0", ("raise", "return"))
        assert_branches(flow, "choose", "if value < 0", ("return", "if"))
        assert_branches(flow, "choose", "if value == 0", ("return", "return"))
        assert_branches(flow, "reject_or_return", "if value < 0", ("raise", "return"))
        assert not any("unreachable" in node["label"] for node in flow.control_flow["nodes"])
        assert_node_text(flow, data["flow.py"], "guarded", "if", "value < 0")
        assert_node_text(flow, data["flow.py"], "guarded", "raise", "raise ValueError(value)")
        assert_node_text(flow, data["flow.py"], "guarded", "return", "return value")

        scanner = files["file_scanner.py"]
        nodes = [node for node in scanner.control_flow["nodes"] if node["function"] == "_read_member_bytes"]
        with_node = next(node for node in nodes if node["kind"] == "with")
        branches = [node for node in nodes if node["kind"] == "if" and node["start_line"] > with_node["start_line"]]
        assert len(branches) == 4  # 包含后台任务的超时检查
        assert_branches(scanner, "_read_member_bytes", "if not chunk", ("break", "stmt"))
        for label, false_kind in (
            ("if member_read > max_member_bytes", "if"),
            ("if total_read + member_read > max_total_bytes", "stmt"),
        ):
            assert_branches(scanner, "_read_member_bytes", label, ("raise", false_kind))


def assert_branches(file, function, label, kinds):
    graph = file.control_flow
    nodes = {node["id"]: node for node in graph["nodes"]}
    branch = next(node for node in nodes.values() if node["function"] == function and node["label"] == label)
    edges = {edge["kind"]: nodes[edge["target"]] for edge in graph["edges"] if edge["source"] == branch["id"]}
    assert tuple(edges[outcome]["kind"] for outcome in ("true", "false")) == kinds
    for node in edges.values():
        if node["kind"] in {"return", "raise"}:
            outgoing = [edge for edge in graph["edges"] if edge["source"] == node["id"]]
            assert len(outgoing) == 1
            assert outgoing[0]["kind"] == ("return" if node["kind"] == "return" else "exception")
            end = nodes[outgoing[0]["target"]]
            assert end["kind"] == "exit" and end["function"] == function


def assert_node_text(file, raw, function, kind, source):
    assert file.control_flow["version"] == file.file_hash == sha256(raw).hexdigest()
    node = next(node for node in file.control_flow["nodes"]
                if node["function"] == function and node["kind"] == kind)
    assert node["source"] == source
    assert node["start_line"] == node["end_line"]
    line = raw.splitlines()[node["start_line"] - 1]
    assert line[node["start_col"]:node["end_col"]].decode() == source

@pytest.mark.parametrize("operation", ["parse", "sync"])
def test_nested_source_root_reconciles_legacy_edges_without_replacing_index(
    client, auth_header, test_database, monkeypatch, operation,
):
    from app.models.code_chunk import CodeChunk
    from app.parsing import dependency_analyzer
    from test_issue7_index import committed_index

    project, _ = create(client, auth_header, {
        "frontend/App.vue": "<template>测试</template>",
        "backend/app/__init__.py": "from app import pricing\n",
        "backend/app/pricing.py": "class Cart: pass\r\ndef price(): return 3\r\n",
        "backend/app/export.py": "from .pricing import price\n",
        "backend/app/orders.py": (
            "from app.pricing import Cart, price\n"
            "import app.export as exported\n"
            "def checkout(): return Cart(), price(), exported.price()\n"
        ),
    })
    with monkeypatch.context() as patch:
        patch.setattr(dependency_analyzer, "_import_paths", lambda paths: paths)
        assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert call_rows(db, project) == []
        before = committed_index(db, project)
    for attempt in range(2):
        task = run_task(client, auth_header, project, operation)
        assert task["status"] == "success", task
        with test_database["session_factory"]() as db:
            after = committed_index(db, project)
            assert after[:4] == before[:4]
            assert all(edge[4] for edge in after[4] if edge[5] == "imports")
            rows = call_rows(db, project)
            assert [(target, site["source"]) for _, _, target, _, site in rows] == [
                ("backend/app/pricing.py::price", "price()"),
                ("backend/app/pricing.py::price", "exported.price()"),
            ]
            edges = list(dependency_analyzer.frozen_calls(
                db.query(SourceFile).filter_by(project_id=project).all(),
                db.query(Symbol).filter_by(project_id=project).all(),
                db.query(CodeChunk).filter_by(project_id=project).all(),
            ))
            assert [e.call_sites for e in edges] == [[row[-1] for row in rows]]
            if attempt:
                assert after == before
            before = after


def test_nested_source_roots_do_not_merge_ambiguous_packages(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "first/src/app/price.py": "def fee(): return 1\n",
        "second/backend/app/price.py": "def fee(): return 2\n",
        "main.py": "from app.price import fee\ndef checkout(): return fee()\n",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        edges = db.query(Dependency).filter_by(project_id=project).all()
        assert edges and all(edge.target_file_id is None for edge in edges)


def test_callable_receiver_is_not_a_constructor(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "worker.py": """class Worker:
    def __call__(self): return 1
    def run(this): return this(), Worker()
    @classmethod
    def make(cls): return cls()
class Proxy:
    def invoke(self): return self()
""",
    })
    for operation in ("parse", "sync"):
        assert run_task(client, auth_header, project, operation)["status"] == "success"
        with test_database["session_factory"]() as db:
            rows = call_rows(db, project)
            assert {site["source"]: target for _, _, target, _, site in rows} == {
                "this()": "worker.py::Worker.__call__", "self()": None,
            }
            assert len(rows) == 2


@pytest.mark.parametrize("package", ["backend", "src"])
def test_source_folder_package_reexports_relative_imports(client, auth_header, test_database, package):
    project, _ = create(client, auth_header, {
        f"{package}/__init__.py": "",
        f"{package}/pricing.py": "def price(): return 9\n",
        f"{package}/export.py": "from .pricing import price\ndef own(): return price()\n",
        "main.py": f"from {package}.export import price\ndef order(): return price()\n",
    })
    for operation in ("parse", "sync"):
        assert run_task(client, auth_header, project, operation)["status"] == "success"
        with test_database["session_factory"]() as db:
            rows = call_rows(db, project)
            assert {(path, target) for _, path, target, _, _ in rows} == {
                (f"{package}/export.py", f"{package}/pricing.py::price"),
                ("main.py", f"{package}/pricing.py::price"),
            }


def test_source_root_aliases_do_not_capture_outside_imports(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "backend/helpers.py": "def lookup(): return 1\n",
        "backend/worker.py": "from helpers import lookup\ndef run(): return lookup()\n",
        "backend/json.py": "def loads(data): return 9\n",
        "src/billing/__init__.py": "from .fees import charge\n",
        "src/billing/fees.py": "def charge(): return 7\n",
        "main.py": (
            "import json\nfrom helpers import lookup\nfrom billing import charge\n"
            "def order(): return json.loads('5'), lookup(), charge()\n"
        ),
    })
    for operation in ("parse", "sync"):
        assert run_task(client, auth_header, project, operation)["status"] == "success"
        with test_database["session_factory"]() as db:
            main = db.query(SourceFile).filter_by(project_id=project, relative_path="main.py").one()
            imports = db.query(Dependency).filter_by(
                project_id=project, source_file_id=main.id, relation_type="imports",
            )
            assert {edge.evidence for edge in imports if edge.target_file_id} == {"from billing import charge"}
            assert {(path, target) for _, path, target, _, _ in call_rows(db, project)} == {
                ("backend/worker.py", "backend/helpers.py::lookup"),
                ("main.py", "src/billing/fees.py::charge"),
            }


def test_implicit_class_receivers_are_not_callable_instances(client, auth_header, test_database):
    project, _ = create(client, auth_header, {
        "worker.py": """class Worker:
    def __new__(kind, retry=True):
        if retry: return kind(False)
        return super().__new__(kind)
    def __init_subclass__(kind): kind()
    def __class_getitem__(kind, item): return kind()
    def __call__(self): return 1
    def run(instance): return instance()
""",
    })
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        assert [(site["caller"], target) for _, _, target, _, site in call_rows(db, project)
                if site["source"] in {"kind(False)", "kind()", "instance()"}] == [
            ("Worker.run", "worker.py::Worker.__call__"),
        ]
