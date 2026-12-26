"""用真实解析器验证多语言业务图的输入覆盖和行号。"""

import pytest

from app.agents.context_builder import build_code_context
from app.agents.orchestrator import CodeChunkContext, SourceFileContext, SymbolContext
from app.parsing import script_symbols
from app.parsing.tree_parser import parse_source


def _context(files, prompt, budget):
    sources, symbols, chunks = [], [], []
    for index, (path, code) in enumerate(files.items(), 1):
        language = "python" if path.endswith(".py") else "vue" if path.endswith(".vue") else "typescript"
        lines = len(code.splitlines())
        sources.append(SourceFileContext(index, path, language, lines, str(index)))
        chunks.append(CodeChunkContext(index, index, "module", None, 1, lines, code.rstrip("\n")))
        parsed = parse_source(code) if language == "python" else script_symbols(language, path, code)
        for item in parsed:
            symbols.append(SymbolContext(len(symbols) + 1, index, item.name, item.kind, item.qualified_name,
                                         item.start_line, item.end_line, item.signature))
    references = {}
    text = build_code_context(sources, symbols, chunks, prompt, budget, references=references)
    assert len(text) <= budget
    for key, part in references.items():
        assert f"[{key}] {part.render()}" in text
        start = part.start - 1
        assert list(part.lines) == files[part.path].splitlines()[start:start + len(part.lines)]
    return text


@pytest.mark.parametrize("suffix", ["ts", "tsx"])
def test_ui_and_awaited_script_survive_competing_messages(suffix):
    files = {
        "Book.vue": """<template>
<button @click="handleReserve">预约</button>
</template>
<script setup>
async function handleReserve() { return await store.requestSlot() }
</script>""",
        f"requests.{suffix}": (
            "".join(f"export function hint{i}() {{ return '预约申请，审核成功或失败' }}\n" for i in range(120))
            + "export async function requestSlot() { return sendRequest() }"
        ),
        "service.py": (
            "".join(f"import extras{i}\n" for i in range(180))
            + "def reserve_slot():\n    return write_order()\n"
            + "def write_order():\n    return '记录预约申请'\n"
            + "def check():\n    return '审核成功或失败'"
        ),
    }
    text = _context(files, "请画预约申请和审核成功或失败的业务流程图", 3800)
    for expected in ('@click="handleReserve"', "await store.requestSlot()", "function requestSlot()",
                     "return write_order()", "def write_order()", "def check()"):
        assert expected in text


def test_late_call_and_outcome_retain_their_real_source_ranges():
    files = {
        "approval.py": "def decide():\n    return '审批成功或失败后回退'",
        "route.py": (
            "def receive():\n    # 受理\n" + "    validate()\n" * 500
            + "    result = decide()\n    return save(result)"
        ),
    }
    text = _context(files, "从受理到审批成功或失败后回退", 3600)
    assert "def decide():" in text
    assert "result = decide()\n    return save(result)" in text
