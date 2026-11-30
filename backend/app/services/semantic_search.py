"""Offline semantic code search using deterministic feature hashing vectors."""
import hashlib
import json
import math
import re
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.code_chunk import CodeChunk
from app.models.project import Project
from app.models.source_file import SourceFile
from app.services.index_service import has_current_index


TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*|[\u4e00-\u9fff]+|\d+")
ALIASES = {
    "登录": "认证 身份 验证", "注册": "创建 用户 账号", "权限": "授权 访问 角色",
    "支付": "付款 订单 金额", "退款": "退回 支付 订单", "查询": "搜索 获取 读取",
    "删除": "移除 清理", "更新": "修改 保存", "上传": "导入 文件",
    "失败": "异常 错误 重试", "通知": "消息 邮件 发送", "订单": "购买 交易",
}


def _tokens(text: str) -> list[str]:
    raw = [t.lower() for t in TOKEN_RE.findall(text)]
    expanded = list(raw)
    for token in raw:
        expanded.extend(ALIASES.get(token, "").split())
        # Chinese business questions often combine words without spaces. Add
        # stable character bigrams and expand known terms found inside phrases.
        if re.fullmatch(r"[\u4e00-\u9fff]+", token):
            expanded.extend(token[i:i + 2] for i in range(len(token) - 1))
            for phrase, synonyms in ALIASES.items():
                if phrase in token:
                    expanded.extend(synonyms.split())
    return expanded


def _vector(text: str, dimensions: int = 256) -> list[float]:
    counts = Counter(_tokens(text))
    values = [0.0] * dimensions
    for token, count in counts.items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        slot = int.from_bytes(digest[:4], "little") % dimensions
        sign = 1.0 if digest[4] & 1 else -1.0
        values[slot] += sign * (1.0 + math.log(count))
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def build_semantic_index(db: Session, project: Project) -> int:
    """Persist vectors for chunks in the project's exact current source revision."""
    if not has_current_index(project):
        raise ValueError("当前源码尚未完成解析")
    chunks = db.scalars(select(CodeChunk).where(CodeChunk.project_id == project.id)).all()
    for chunk in chunks:
        chunk.semantic_vector = json.dumps(_vector(f"{chunk.symbol_name or ''} {chunk.content}"), separators=(",", ":"))
        chunk.index_revision = project.last_index_version
    db.flush()
    return len(chunks)


def search_semantic(db: Session, project: Project, question: str, limit: int = 8) -> list[dict]:
    """Return ranked, line-addressable chunks tied to the current source revision."""
    if not has_current_index(project):
        raise ValueError("当前源码尚未完成解析")
    chunks = db.scalars(select(CodeChunk).where(
        CodeChunk.project_id == project.id,
        CodeChunk.index_revision == project.last_index_version,
        CodeChunk.semantic_vector.is_not(None),
    )).all()
    query = _vector(question)
    ranked = []
    for chunk in chunks:
        try:
            score = _cosine(query, json.loads(chunk.semantic_vector))
        except (ValueError, TypeError):
            continue
        ranked.append((score, chunk))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].file_id, pair[1].start_line))
    files = {f.id: f.relative_path for f in db.scalars(select(SourceFile).where(SourceFile.project_id == project.id)).all()}
    return [{"file": files.get(c.file_id, ""), "start_line": c.start_line, "end_line": c.end_line,
             "symbol": c.symbol_name, "score": round(score, 4), "content": c.content,
             "revision": project.last_index_version}
            for score, c in ranked[:limit]]


def search_code(db: Session, project: Project, question: str, limit: int = 8) -> list[dict]:
    """Merge keyword and semantic retrieval, deduplicated by file and line range."""
    semantic = search_semantic(db, project, question, limit)
    tokens = set(_tokens(question))
    chunks = db.scalars(select(CodeChunk).where(
        CodeChunk.project_id == project.id,
        CodeChunk.index_revision == project.last_index_version,
    )).all()
    files = {f.id: f.relative_path for f in db.scalars(select(SourceFile).where(SourceFile.project_id == project.id)).all()}
    keyword = []
    for chunk in chunks:
        body = f"{chunk.symbol_name or ''} {chunk.content}".lower()
        hits = sum(1 for token in tokens if token and token in body)
        if hits:
            keyword.append({"file": files.get(chunk.file_id, ""), "start_line": chunk.start_line,
                            "end_line": chunk.end_line, "symbol": chunk.symbol_name,
                            "score": hits / max(len(tokens), 1), "content": chunk.content,
                            "revision": project.last_index_version, "sources": ["keyword"]})
    keyword.sort(key=lambda r: (-r["score"], r["file"], r["start_line"]))
    merged = {}
    for source, rows in (("keyword", keyword[:limit]), ("semantic", semantic)):
        for row in rows:
            key = (row["file"], row["start_line"], row["end_line"])
            if key in merged:
                merged[key]["sources"].append(source)
                merged[key]["score"] = max(merged[key]["score"], row["score"])
            else:
                merged[key] = {**row, "sources": [source]}
    return sorted(merged.values(), key=lambda r: (-r["score"], r["file"], r["start_line"]))[:limit]
