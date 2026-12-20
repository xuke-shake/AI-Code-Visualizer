"""使用 AST 的 UTF-8 字节坐标截取原文，保留调用实参及原始换行。"""
import ast
import re

from app.parsing.source_lines import split_source_lines as python_lines


class SourceText:
    def __init__(self, code: str):
        self.lines = re.split(rb"(?<=\n)|(?<=\r)(?!\n)", code.encode("utf-8"))

    def segment(self, node: ast.AST) -> str:
        if getattr(node, "lineno", None) is None or getattr(node, "end_lineno", None) is None:
            return ""
        start = node.lineno - 1
        end = node.end_lineno - 1
        if start == end:
            return self.lines[start][node.col_offset:node.end_col_offset].decode("utf-8")
        return b"".join((
            self.lines[start][node.col_offset:], *self.lines[start + 1:end],
            self.lines[end][:node.end_col_offset],
        )).decode("utf-8")

    def span(self, node: ast.AST) -> dict:
        return {
            "start_line": node.lineno, "end_line": node.end_lineno,
            "start_col": node.col_offset, "end_col": node.end_col_offset,
            "source": self.segment(node),
        }
