"""Freeze both groups' inputs from source only. Never read reference.tsv."""

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1] / "backend"))
CODE = (ROOT / "source/business.py").read_text(encoding="utf-8")


def functions():
    for fn in ast.parse(CODE).body:
        yield fn.name, ast.get_source_segment(CODE, fn), fn.lineno


def prepare(group):
    records = []
    for name, code, line in functions():
        system = "你是软件测试工程师。"
        user = (
            f"请根据下面的 Python 函数生成正常和失败测试场景。每条写明触发条件、具体输入、"
            f"当前返回值或异常、业务预期、源码行号和执行步骤。\n文件 business.py，第一行行号为 {line}。\n{code}"
        )
        if group in ("module", "direct"):
            from app.agents.scenario_generator import function_paths, assisted_prompt, direct_prompt

            system, user = (assisted_prompt if group == "module" else direct_prompt)(
                dict(code=code, start=line, file="business.py", paths=function_paths(code, line))
            )
        records.append(
            dict(
                function=name,
                messages=[dict(role="system", content=system), dict(role="user", content=user)],
            )
        )
    (ROOT / "results" / (group + ".json")).write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    for group in sys.argv[1:]:
        if group not in ("plain", "module", "direct"):
            raise ValueError(group)
        prepare(group)
