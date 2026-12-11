"""业务代码与流程分析 —— 独立验收测试。

本文件不修改业务实现，仅建立固定验收样例与人工标准答案，走真实解析入口
（POST /projects/{id}/parse 与 /sync）后逐条核对，并统计 TP/FP/FN。

统计口径（固定于运行前）：
- 统计对象 = dependencies 表 relation_type='calls' 的记录（调用边）。
- "应识别调用" = 目标能解析到项目内函数/方法的调用（直接 / from 别名 /
  import module.attr / self/cls 方法）。
- "未知调用" = 目标无法解析到项目内符号的非内置调用，要求被记为 unknown（target 为空）。
- 内置函数（len/range/print 等）不记录，单独验证。
"""
import pytest

from test_final_index_contract import create, run_task, overwrite

from app.models.dependency import Dependency
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.parsing.control_flow_analyzer import build_cfg


# ================================================================ 固定验收样例
CORPUS = {
    "helpers.py": """def add(a, b):
    return a + b


def mul(a, b):
    return a * b


def chain(x):
    return add(mul(x, 2), 1)
""",
    "auth.py": """def validate(username, password):
    if not username or not password:
        return False
    return True


def require_user(user):
    if user is None:
        raise ValueError("用户不存在")
    return user


def check(user, role):
    ok = validate(user, role)
    if not ok:
        return False
    return require_user(user)
""",
    "service.py": """from auth import validate, require_user


def login(username, password):
    ok = validate(username, password)
    if not ok:
        raise PermissionError("登录失败")
    return require_user(username)


def authorize(user, role):
    return require_user(user)
""",
    "calculator.py": """def add(a, b):
    return a + b


def mul(a, b):
    return a * b


def power(base, exp):
    result = 1
    for _ in range(exp):
        result = mul(result, base)
    return result


def compute(op, a, b):
    if op == "add":
        return add(a, b)
    return mul(a, b)


class Calc:
    def total(self, a, b):
        return add(a, b)

    def scale(self, a, k):
        return self.total(a, 0)

    def run(self, a):
        return self.total(a, 1)
""",
    "main.py": """import calculator
from service import login
from calculator import add as add_alias


def entry(username, password):
    return login(username, password)


def compute(a, b):
    return add_alias(a, b)


def via_module(a, b):
    return calculator.mul(a, b)


def unknown_call():
    return third_party.fetch(1)


def builtin_call():
    return len([1, 2, 3])
""",
    "reporter.py": """from calculator import compute


def report(op, a, b):
    value = compute(op, a, b)
    return value * 2
""",
    "pipeline.py": """from calculator import add, mul, power
from service import login


def run_all(a, b):
    s = add(a, b)
    p = mul(s, b)
    q = power(s, b)
    return q
""",
    "controller.py": """from auth import check
from service import authorize


def handle(user, role):
    if not authorize(user, role):
        return None
    return check(user, role)
""",
}

# 人工标准答案（固定于运行前）：(源文件, 调用者限定名, 目标文件, 被调者限定名, 调用行号)
GOLDEN_RESOLVED = [
    ("helpers.py", "chain", "helpers.py", "mul", 10),
    ("helpers.py", "chain", "helpers.py", "add", 10),
    ("auth.py", "check", "auth.py", "validate", 14),
    ("auth.py", "check", "auth.py", "require_user", 17),
    ("service.py", "login", "auth.py", "validate", 5),
    ("service.py", "login", "auth.py", "require_user", 8),
    ("service.py", "authorize", "auth.py", "require_user", 12),
    ("calculator.py", "power", "calculator.py", "mul", 12),
    ("calculator.py", "compute", "calculator.py", "add", 18),
    ("calculator.py", "compute", "calculator.py", "mul", 19),
    ("calculator.py", "Calc.total", "calculator.py", "add", 24),
    ("calculator.py", "Calc.scale", "calculator.py", "Calc.total", 27),
    ("calculator.py", "Calc.run", "calculator.py", "Calc.total", 30),
    ("main.py", "entry", "service.py", "login", 7),
    ("main.py", "compute", "calculator.py", "add", 11),
    ("main.py", "via_module", "calculator.py", "mul", 15),
    ("reporter.py", "report", "calculator.py", "compute", 5),
    ("pipeline.py", "run_all", "calculator.py", "add", 6),
    ("pipeline.py", "run_all", "calculator.py", "mul", 7),
    ("pipeline.py", "run_all", "calculator.py", "power", 8),
    ("controller.py", "handle", "service.py", "authorize", 6),
    ("controller.py", "handle", "auth.py", "check", 8),
]

# 应标记为未知的调用：(源文件, 调用者限定名, 被调者原文, 行号)
GOLDEN_UNKNOWN = [
    ("main.py", "unknown_call", "third_party.fetch", 19),
]

# 内置调用，不应出现在 calls 中：(源文件, 调用者限定名, 内置名, 行号)
GOLDEN_BUILTIN_EXCLUDED = [
    ("main.py", "builtin_call", "len", 23),
    ("calculator.py", "power", "range", 11),
]


# ================================================================ 工具
def _load_call_records(db, project_id):
    """从 DB 读取调用边，返回 [(源文件, 调用者qn, 目标文件, 被调者qn, 行号, unknown, evidence)]"""
    files = {f.id: f.relative_path for f in db.query(SourceFile).filter_by(project_id=project_id)}
    syms = {s.id: s for s in db.query(Symbol).filter_by(project_id=project_id)}
    out = []
    for d in db.query(Dependency).filter_by(project_id=project_id, relation_type="calls").order_by(Dependency.id):
        caller = syms[d.source_symbol_id].qualified_name if d.source_symbol_id in syms else None
        callee = syms[d.target_symbol_id].qualified_name if d.target_symbol_id in syms else None
        unknown = d.target_symbol_id is None and d.target_file_id is None
        out.append((
            files.get(d.source_file_id), caller,
            files.get(d.target_file_id), callee,
            d.line_number, unknown, d.evidence,
        ))
    return out


def _callee_from_evidence(evidence):
    if not evidence:
        return None
    s = evidence[:-2] if evidence.endswith("()") else evidence
    if s.startswith("unknown: "):
        s = s[len("unknown: "):]
    return s


# ================================================================ 任务一：函数清单
def test_task1_symbols(client, auth_header, test_database):
    project, _ = create(client, auth_header, CORPUS)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        syms = db.query(Symbol).filter_by(project_id=project).all()
        path_by_id = {f.id: f.relative_path for f in db.query(SourceFile).filter_by(project_id=project)}
        rows = [(path_by_id.get(s.file_id), s.kind, s.qualified_name, s.start_line, s.end_line) for s in syms]

    by_file = {}
    for path, kind, qn, sl, el in rows:
        by_file.setdefault(path or "?", []).append((kind, qn, sl, el))

    print("\n[TASK1] 可分析函数/方法清单：")
    for path in sorted(by_file):
        print(f"  {path}:")
        for kind, qn, sl, el in by_file[path]:
            print(f"     - {kind:<8} {qn:<18} L{sl}-{el}")

    # 关键断言：函数/方法区分、同名函数分属不同文件、类内方法带限定名
    names = set(rows)
    assert ("calculator.py", "function", "compute", 16, 19) in names
    assert ("main.py", "function", "compute", 10, 11) in names
    assert ("calculator.py", "method", "Calc.total", 23, 24) in names
    assert ("calculator.py", "class", "Calc", 22, 30) in names
    # 起止行号存在
    for _, _, _, sl, el in rows:
        assert sl is not None and el is not None


# ================================================================ 任务二/五：调用关系
def test_task2_and_5_calls(client, auth_header, test_database):
    project, _ = create(client, auth_header, CORPUS)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        actual = _load_call_records(db, project)

    # 实际（不含 unknown）
    actual_resolved = {(f, c, tf, t, ln) for (f, c, tf, t, ln, unk, ev) in actual if not unk}
    actual_unknown = {(f, c, _callee_from_evidence(ev), ln) for (f, c, tf, t, ln, unk, ev) in actual if unk}

    golden_resolved = {(a, b, d, e, ln) for (a, b, d, e, ln) in GOLDEN_RESOLVED}
    golden_unknown = {(a, b, e, ln) for (a, b, e, ln) in GOLDEN_UNKNOWN}

    tp = golden_resolved & actual_resolved
    fp = actual_resolved - golden_resolved
    fn = golden_resolved - actual_resolved
    tp_unk = golden_unknown & actual_unknown
    fn_unk = golden_unknown - actual_unknown

    print("\n[TASK2/5] 调用关系逐条核对：")
    print("  == 应识别（resolved）==")
    for (a, b, d, e, ln) in sorted(GOLDEN_RESOLVED):
        mark = "TP" if (a, b, d, e, ln) in actual_resolved else "FN(遗漏)"
        print(f"    [{mark}] {a}::{b}  ->  {d}::{e}  L{ln}")
    for (f, c, tf, t, ln) in sorted(fp):
        print(f"    [FP(误判)] {f}::{c} -> {tf}::{t} L{ln}")
    print("  == 未知标记 ==")
    for (a, b, e, ln) in sorted(GOLDEN_UNKNOWN):
        mark = "OK" if (a, b, e, ln) in actual_unknown else "MISS(未标未知/被丢)"
        print(f"    [{mark}] {a}::{b} -> unknown:{e} L{ln}")

    # 内置不应出现
    builtin_hit = []
    for (a, b, name, ln) in GOLDEN_BUILTIN_EXCLUDED:
        for (f, c, tf, t, aln, unk, ev) in actual:
            callee = _callee_from_evidence(ev) or t
            if f == a and c == b and callee == name and aln == ln:
                builtin_hit.append((a, b, name))
    print("  == 内置排除 ==")
    for (a, b, name, ln) in GOLDEN_BUILTIN_EXCLUDED:
        mark = "FAIL(被误记)" if (a, b, name) in builtin_hit else "OK(未记录)"
        print(f"    [{mark}] {a}::{b} 内置 {name}() L{ln}")

    n_tp, n_fp, n_fn = len(tp), len(fp), len(fn)
    total_golden = len(golden_resolved)
    precision = (n_tp / (n_tp + n_fp) * 100) if (n_tp + n_fp) else 100.0
    recall = (n_tp / total_golden * 100) if total_golden else 100.0
    print(f"\n  == 统计 ==  TP={n_tp}  FP={n_fp}  FN={n_fn}  未知正确={len(tp_unk)}/未知遗漏={len(fn_unk)}")
    print(f"  正确率 = {precision:.1f}%   召回率 = {recall:.1f}%    (目标: 正确率>=95%, 召回率>=85%)")

    # 不降标准，直接按目标断言（失败即真实未达标）
    assert not fn, f"存在遗漏调用 FN={sorted(fn)}"
    assert not fp, f"存在误判调用 FP={sorted(fp)}"
    assert not fn_unk, f"未知调用未标记/被丢弃 FN={sorted(fn_unk)}"
    assert not builtin_hit, f"内置函数被误记为调用 {builtin_hit}"
    assert precision >= 95.0, f"正确率未达标 {precision:.1f}%"
    assert recall >= 85.0, f"召回率未达标 {recall:.1f}%"


# ================================================================ 任务四：分析依据
def test_task4_persistence(client, auth_header, test_database):
    project, _ = create(client, auth_header, CORPUS)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        calls = db.query(Dependency).filter_by(project_id=project, relation_type="calls").all()
        files = {f.id: f for f in db.query(SourceFile).filter_by(project_id=project)}
        syms = {s.id: s for s in db.query(Symbol).filter_by(project_id=project)}

    print("\n[TASK4] 分析依据（版本/文件/行号/片段）抽查：")
    assert calls, "没有产生任何调用记录"
    for d in calls[:8]:
        sf = files.get(d.source_file_id)
        print(f"  {sf.relative_path if sf else '?'} L{d.line_number} | ver={d.version} | "
              f"snippet={d.code_snippet!r}")
    # 每条调用都必须带 文件/行号/片段/版本
    for d in calls:
        assert d.line_number is not None, "调用缺行号"
        assert d.code_snippet, "调用缺代码片段"
        assert d.version, "调用缺代码版本"
        assert d.source_file_id is not None

    # 控制流持久化
    with test_database["session_factory"]() as db:
        py = [f for f in db.query(SourceFile).filter_by(project_id=project, language="python")]
    print("  控制流持久化（每文件是否有 control_flow）：")
    for f in py:
        has_cfg = bool(f.control_flow and f.control_flow.get("nodes"))
        print(f"    {f.relative_path}: control_flow={'有' if has_cfg else '无'}, "
              f"error={f.control_flow_error!r}, version={(f.control_flow or {}).get('version')!r}")
        assert has_cfg, f"{f.relative_path} 未持久化控制流"


# ================================================================ 任务三：控制流
def test_task3_control_flow():
    biz = """def biz(x):
    if x < 0:
        return -1
    if x == 0:
        raise ValueError("zero")
    return x * 2
"""
    g = build_cfg(biz)
    nodes = {n.id: n for n in g.nodes}
    by_label = {}
    for n in g.nodes:
        by_label.setdefault(n.label, []).append(n)

    print("\n[TASK3] 控制流核对（biz）：")
    for n in g.nodes:
        outs = [(e.kind, nodes.get(e.target).label if e.target in nodes else e.target) for e in g.edges if e.source == n.id]
        print(f"  [{n.kind}] {n.label!r} L{n.start_line}  -> {outs}")

    # 提前 return：return -1 只能有一条 return 边指向 exit，不得继续 next 到后续语句
    ret_neg = next(n for n in g.nodes if n.kind == "return" and " -1" in n.label or n.label == "return -1")
    ret_outs = [e for e in g.edges if e.source == ret_neg.id]
    assert [e.kind for e in ret_outs] == ["return"], f"提前 return 应只连 exit，实际 {[(e.kind, e.target) for e in ret_outs]}"

    # if x<0: true -> return -1, false -> 第二个 if
    if_neg = next(n for n in g.nodes if n.kind == "if" and "x < 0" in n.label)
    if_neg_true = [e for e in g.edges if e.source == if_neg.id and e.kind == "true"]
    if_neg_false = [e for e in g.edges if e.source == if_neg.id and e.kind == "false"]
    assert if_neg_true and nodes[if_neg_true[0].target].kind == "return"
    assert if_neg_false and nodes[if_neg_false[0].target].kind == "if"

    # raise 应连 exception 边到 exit（无 handler）
    raise_node = next(n for n in g.nodes if n.kind == "raise")
    raise_outs = [e.kind for e in g.edges if e.source == raise_node.id]
    assert raise_outs == ["exception"], f"raise 应连 exception，实际 {raise_outs}"

    # 最终 return x*2 -> exit
    ret_norm = next(n for n in g.nodes if n.kind == "return" and "x * 2" in n.label)
    assert [e.kind for e in g.edges if e.source == ret_norm.id] == ["return"]

    # 顺序执行：第二 if 的 false 边应到最终 return（顺序衔接）
    if_zero = next(n for n in g.nodes if n.kind == "if" and "x == 0" in n.label)
    false_targets = [nodes[e.target].kind for e in g.edges if e.source == if_zero.id and e.kind == "false"]
    assert "return" in false_targets


# ================================================================ 任务四（续）：增量同步更新 + 失败保护
def test_task4_incremental_sync_updates_calls(client, auth_header, test_database):
    project, upload = create(client, auth_header, CORPUS)
    assert run_task(client, auth_header, project)["status"] == "success"

    # 修改 pipeline.py：把 mul 改成 add，期望同步后调用关系更新
    modified = dict(CORPUS)
    modified["pipeline.py"] = CORPUS["pipeline.py"].replace("p = mul(s, b)", "p = add(s, b)")
    overwrite(test_database, upload, modified)
    assert run_task(client, auth_header, project, "sync")["status"] == "success"

    with test_database["session_factory"]() as db:
        actual = _load_call_records(db, project)
        pipeline_calls = {(c, t) for (f, c, tf, t, ln, unk, ev) in actual if f == "pipeline.py" and not unk}

    print("\n[TASK4-sync] 同步后 pipeline.py 的调用：", sorted(pipeline_calls))
    # 原 run_all: add/mul/power；改后 mul 应为 2 次 add
    assert ("run_all", "add") in pipeline_calls
    assert ("run_all", "power") in pipeline_calls
    # mul 不再被调用（已改成 add）
    assert ("run_all", "mul") not in pipeline_calls, "同步后 mul 调用应被移除"


def test_task4_failure_protection(client, auth_header, test_database):
    project, upload = create(client, auth_header, {"good.py": "def ok():\n    return 1\n", "bad.py": "def broken(:\n"})
    # 首次解析：bad.py 语法错误 -> 整体失败，无旧索引可保留
    task = run_task(client, auth_header, project)
    assert task["status"] == "failed"
    assert any(d["relative_path"] == "bad.py" and d["status"] == "failed" for d in task["result_json"]["diagnostics"])
    print("\n[TASK4-fail] 首次解析失败诊断：", task["result_json"]["diagnostics"])


def test_boundary_class_instantiation_unified(client, auth_header, test_database):
    """类实例化统一不计入函数调用（from import 与 import module 两种方式一致）。"""
    files = {
        "lib.py": "class Calc:\n    def total(self, a, b):\n        return a + b\n",
        "app.py": "from lib import Calc\nimport lib\n\n\ndef make():\n    c = Calc()\n    d = lib.Calc()\n    return c.total(1, 2)\n",
    }
    project, _ = create(client, auth_header, files)
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        actual = _load_call_records(db, project)
    print("\n[BOUNDARY] 类实例化统一处理：")
    for rec in actual:
        print("  ", rec)
    resolved = [r for r in actual if not r[5]]
    unknown = [r for r in actual if r[5]]
    # 类实例化（from import 与 import module 两种方式）都不记为函数调用
    assert resolved == [], f"类实例化不应记为函数调用: {resolved}"
    # 实例变量方法调用仍标为 unknown（本期不支持类型推断，属复杂动态调用）
    assert len(unknown) == 1 and unknown[0][6] == "unknown: c.total()"
