"""复审样例经上传、全量任务及独立会话验证。"""
from hashlib import sha256
import re

import pytest

from app.models.code_chunk import CodeChunk
from app.models.dependency import Dependency
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from test_final_index_contract import create, run_task
from test_issue7_index import committed_index


RATES = """def original(value): return value + 1
def replacement(value): return value + 2
"""
LOOPS = RATES + """
def calculate(values):
    price = original
    for value in values:
        price(value)
        price = replacement

def calculate_import(values):
    from rates import original as price
    for value in values:
        price(value)
        from rates import replacement as price

def calculate_direct(values):
    for value in values:
        original(value)
"""
PACKAGE = """from rates import fee as price
import rates
from rates.core import fee as direct

def bill(value):
    return price(value), rates.fee(value), direct(value)
"""
DECORATED = """def identity(function): return function
def price(value): return value + 1

@(
    identity
)
def cost(value): return price(value)

def bill(value): return cost(value)
"""
EARLY_RETURN = """from rates import standard as fee

def bill(value, manual):
    from rates import standard as price
    if value < 0:
        price = manual
        return 0
    return price(value)
"""
METHODS = """class Rates:
    def charge(self, value): return value + 1
    def bill(self, value): return self.charge(value)

def replacement(self, value): return value + 2
Rates.charge = replacement

def top(rates, value): return Rates.charge(rates, value)
"""


def call_evidence(db, project):
    files = {file.id: file for file in db.query(SourceFile).filter_by(project_id=project)}
    symbols = {symbol.id: symbol for symbol in db.query(Symbol).filter_by(project_id=project)}
    result = {}
    for edge in db.query(Dependency).filter(
        Dependency.project_id == project, Dependency.relation_type.in_(("calls", "unknown_call")),
    ):
        for site in edge.call_sites:
            file = files[edge.source_file_id]
            key = (file.relative_path, site["caller"], site["start_line"], site["start_col"])
            assert key not in result, key
            assert file.parse_status == "parsed" and site["version"] == file.file_hash
            owner = symbols.get(edge.source_symbol_id)
            target = symbols.get(edge.target_symbol_id)
            result[key] = (site, edge.relation_type, owner, target, files.get(edge.target_file_id))
    return result


def check_calls(db, project, files, expected):
    actual = call_evidence(db, project)
    for caller, line, source, expected_target in expected:
        source_line = files["main.py"].splitlines()[line - 1]
        match, = re.finditer(r"(?<![\w.])" + re.escape(source), source_line)
        col = len(source_line[:match.start()].encode())
        key = ("main.py", caller, line, col)
        assert key in actual, actual.keys()
        site, relation, owner, target, target_file = actual.pop(key)
        assert owner is not None and owner.qualified_name == caller
        assert owner.start_line <= line <= owner.end_line
        assert (site["end_line"], site["end_col"], site["source"]) == (line, col + len(source.encode()), source)
        assert site["version"] == sha256(files["main.py"].encode()).hexdigest()
        if expected_target is None:
            assert (relation, site["status"], target) == ("unknown_call", "unknown", None)
        else:
            assert (relation, site["status"]) == ("calls", "resolved")
            assert f"{target_file.relative_path}::{target.qualified_name}" == expected_target
    assert not actual


CASES = [
    pytest.param({"main.py": LOOPS, "rates.py": RATES}, [
        ("calculate", 7, "price(value)", None),
        ("calculate_import", 13, "price(value)", None),
        ("calculate_direct", 18, "original(value)", "main.py::original"),
    ], id="A-loop"),
    pytest.param({"main.py": PACKAGE, "rates/__init__.py": "from .core import fee\n",
                  "rates/core.py": "def fee(value): return value + 1\n"}, [
        ("bill", 6, "price(value)", "rates/core.py::fee"),
        ("bill", 6, "rates.fee(value)", "rates/core.py::fee"),
        ("bill", 6, "direct(value)", "rates/core.py::fee"),
    ], id="B-exports"),
    pytest.param({"main.py": DECORATED}, [
        ("cost", 7, "price(value)", "main.py::price"),
        ("bill", 9, "cost(value)", "main.py::cost"),
    ], id="C-decorator"),
    pytest.param({"main.py": EARLY_RETURN, "rates.py": "def standard(value): return value + 1\n"}, [
        ("bill", 8, "price(value)", "rates.py::standard"),
    ], id="D-return"),
    pytest.param({"main.py": METHODS}, [
        ("Rates.bill", 3, "self.charge(value)", None),
        ("top", 8, "Rates.charge(rates, value)", None),
    ], id="E-replaced-method"),
]


@pytest.mark.parametrize("files,expected", CASES)
def test_review_minimal_projects(client, auth_header, test_database, files, expected):
    project, _ = create(client, auth_header, files)
    task = run_task(client, auth_header, project)
    assert task["status"] == "success", task
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, expected)
        assert task["result_json"]["call_sites"] == len(expected)
        if files["main.py"] == DECORATED:
            cost = db.query(Symbol).filter_by(project_id=project, qualified_name="cost").one()
            assert (cost.start_line, cost.end_line) == (4, 7)
            chunk = db.query(CodeChunk).filter_by(project_id=project, symbol_name="cost").one()
            assert chunk.content.startswith("@(\n")


def test_review_loop_condition_continue_and_rebinding(client, auth_header, test_database):
    files = {"rates.py": RATES, "main.py": """def running(value, skip):
    from rates import original as price
    while price(value):
        if skip:
            from rates import replacement as price
            continue
        price(value + 1)
        break

def reset(values):
    from rates import original as price
    for value in values:
        from rates import original as price
        price(value)
        from rates import replacement as price

def reset_direct(values):
    from rates import original, replacement
    for value in values:
        price = original
        price(value)
        price = replacement

def single_round(value):
    from rates import original as price
    while True:
        price(value)
        if False:
            from rates import replacement as price
            continue
        break
"""}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("running", 3, "price(value)", None),
            ("running", 7, "price(value + 1)", None),
            ("reset", 14, "price(value)", "rates.py::original"),
            ("reset_direct", 21, "price(value)", "rates.py::original"),
            ("single_round", 27, "price(value)", "rates.py::original"),
        ])


@pytest.mark.parametrize("end", [
    "break",
    "return price(value + 1)",
    "raise ValueError(price(value + 1))",
    "try:\n            continue\n        finally:\n            break",
])
def test_review_loop_terminators_have_no_back_edge(client, auth_header, test_database, end):
    files = {"rates.py": RATES, "main.py": f"""def once(values):
    from rates import original as price
    for value in values:
        price(value)
        from rates import replacement as price
        {end}
"""}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    expected = [("once", 4, "price(value)", "rates.py::original")]
    if "price(value + 1)" in end:
        expected.append(("once", 6, "price(value + 1)", "rates.py::replacement"))
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, expected)


def test_review_chained_exports_cycles_conflicts_and_external(client, auth_header, test_database):
    files = {
        "main.py": """import rates
from rates import quote, cycle, mixed, sqrt
def bill(value): return quote(value), rates.quote(value), cycle(value), mixed(value), sqrt(value)
""",
        "rates/__init__.py": """from .api import local as quote
from .api import cycle
from .core import fee as mixed
if FLAG:
    from .core import other as mixed
from math import sqrt
""",
        "rates/api.py": "from .core import fee as local\nfrom . import cycle\n",
        "rates/core.py": "def fee(x): return x\ndef other(x): return x + 1\n",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("bill", 3, "quote(value)", "rates/core.py::fee"),
            ("bill", 3, "rates.quote(value)", "rates/core.py::fee"),
            ("bill", 3, "cycle(value)", None),
            ("bill", 3, "mixed(value)", None),
        ])
        for key, (site, _, _, _, hint) in call_evidence(db, project).items():
            if site["status"] == "unknown":
                assert hint is not None and hint.relative_path == "rates/__init__.py", key


def test_review_package_reexports_submodule_without_overriding_a_bound_name(
    client, auth_header, test_database,
):
    files = {
        "main.py": """import rates
from rates import core, renamed, reserved
def bill(value): return core.fee(value), rates.core.fee(value), renamed.fee(value), reserved.fee(value)
""",
        "rates/__init__.py": "from . import core\nfrom . import core as renamed\nreserved = 0\nfrom . import reserved\n",
        "rates/core.py": "def fee(x): return x\n",
        "rates/reserved.py": "def fee(x): return x\n",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("bill", 3, "core.fee(value)", "rates/core.py::fee"),
            ("bill", 3, "rates.core.fee(value)", "rates/core.py::fee"),
            ("bill", 3, "renamed.fee(value)", "rates/core.py::fee"),
            ("bill", 3, "reserved.fee(value)", None),
        ])


def test_review_decorated_duplicate_functions_use_their_own_ranges(client, auth_header, test_database):
    code = DECORATED + """
@(
    identity
)
def cost(value):
    return price(value)  # 同行注释
    # 函数体尾随注释
"""
    project, _ = create(client, auth_header, {"main.py": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, {"main.py": code}, [
            ("cost", 7, "price(value)", "main.py::price"),
            ("bill", 9, "cost(value)", "main.py::cost"),
            ("cost", 15, "price(value)", "main.py::price"),
        ])
        sources = {site["start_line"]: owner.start_line for site, _, owner, _, _ in call_evidence(db, project).values()}
        assert sources == {7: 4, 9: 9, 15: 11}
        target = next(target for site, _, _, target, _ in call_evidence(db, project).values() if site["caller"] == "bill")
        assert target.start_line == 11 and target.end_line >= 15


def test_review_fallthrough_join_and_terminal_expressions(client, auth_header, test_database):
    files = {"rates.py": RATES, "main.py": """def price_with_cleanup(value, manual, lock):
    from rates import original as price
    with lock:
        try:
            if value < 0:
                price = manual
                raise ValueError(price(value - 1))
            if value == 0:
                price = manual
                return price(value + 1)
        finally:
            pass
    return price(value)

def either(flag, value):
    if flag:
        from rates import original as price
    else:
        from rates import replacement as price
    return price(value)
"""}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("price_with_cleanup", 7, "price(value - 1)", None),
            ("price_with_cleanup", 10, "price(value + 1)", None),
            ("price_with_cleanup", 13, "price(value)", "rates.py::original"),
            ("either", 20, "price(value)", None),
        ])


def test_review_class_receiver_keeps_actual_class_identity(client, auth_header, test_database):
    files = {"main.py": """class Rates:
    @classmethod
    def charge(cls, value): return value
    @classmethod
    def bill(cls, value): return cls.charge(value)
class Other:
    @classmethod
    def charge(cls, value): return value
    @classmethod
    def bill(cls, value): return cls.charge(value)
    @classmethod
    def reset(cls, value):
        cls.charge = replacement
        return Other.charge(value)
def replacement(cls, value): return value + 2
Rates.charge = replacement
def top(value): return Rates.charge(value), Other.charge(value)
"""}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("Rates.bill", 5, "cls.charge(value)", None),
            ("Other.bill", 10, "cls.charge(value)", "main.py::Other.charge"),
            ("Other.reset", 14, "Other.charge(value)", None),
            ("top", 17, "Rates.charge(value)", None),
            ("top", 17, "Other.charge(value)", "main.py::Other.charge"),
        ])


def test_review_nested_method_receiver_uses_the_replaced_class_identity(client, auth_header, test_database):
    files = {"main.py": """class Outer:
    class Rates:
        def charge(self, value): return value
        def bill(self, value): return self.charge(value)
    class Other:
        def charge(self, value): return value
        def bill(self, value): return self.charge(value)
def replacement(self, value): return value + 1
Outer.Rates.charge = replacement
def top(obj, value): return Outer.Rates.charge(obj, value)
"""}
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        check_calls(db, project, files, [
            ("Outer.Rates.bill", 4, "self.charge(value)", None),
            ("Outer.Other.bill", 7, "self.charge(value)", "main.py::Outer.Other.charge"),
            ("top", 10, "Outer.Rates.charge(obj, value)", None),
        ])


def test_review_v4_wrong_target_rebuilds_with_same_upload_and_hash(client, auth_header, test_database):
    files = {"main.py": METHODS}
    project, upload = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    sessions = test_database["session_factory"]
    with sessions() as db:
        instance = db.get(Project, project)
        assert instance.repository.upload_id == upload
        revision = instance.last_index_version.split(":")
        instance.last_index_version = ":".join((*revision[:2], "v4", revision[-1]))
        old_version = instance.last_index_version
        target = db.query(Symbol).filter_by(project_id=project, qualified_name="Rates.charge").one()
        edge = next(edge for edge in db.query(Dependency).filter_by(project_id=project)
                    if any(site["source"] == "self.charge(value)" for site in (edge.call_sites or [])))
        edge.relation_type = "calls"
        edge.target_file_id, edge.target_symbol_id = target.file_id, target.id
        edge.call_sites = [{**site, "status": "resolved"} for site in edge.call_sites]
        db.commit()
        before = committed_index(db, project)
    sync = run_task(client, auth_header, project, "sync")
    assert sync["status"] == "failed" and "全量解析" in sync["message"]
    with sessions() as db:
        assert committed_index(db, project) == before
    parse = run_task(client, auth_header, project)
    assert parse["status"] == "success" and parse["result_json"]["unchanged"] is False
    with sessions() as db:
        current = committed_index(db, project)
        assert current[0] == old_version.replace(":v4:", ":v5:", 1)
        assert db.get(Project, project).repository.upload_id == upload
        assert current[1][0][2] == before[1][0][2]
        check_calls(db, project, files, [("Rates.bill", 3, "self.charge(value)", None),
                                        ("top", 8, "Rates.charge(rates, value)", None)])
    for operation in ("parse", "sync"):
        task = run_task(client, auth_header, project, operation)
        assert task["status"] == "success" and task["result_json"]["call_sites"] == 2
        with sessions() as db:
            assert committed_index(db, project) == current
