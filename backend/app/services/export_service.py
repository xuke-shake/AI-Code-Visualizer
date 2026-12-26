import json
from uuid import uuid4
from app.services.diagram_service import DiagramService, scope_warning
from pathlib import Path
from sqlalchemy.orm import Session
from app.core.config import get_settings
from app.core.exceptions import AppException, NotFoundException
from app.models.diagram import Diagram, DiagramVersion
from app.tools.diagram_evidence import source_locations


class ExportService:
    _DOWNLOAD_SUFFIXES = {".md"}

    def __init__(self, db: Session):
        self.db = db
        self.settings = get_settings()

    def export_diagram(self, diagram: Diagram, fmt: str, filename: str | None = None, version: int | None = None) -> dict:
        if fmt != "markdown":
            raise AppException(
                "后端尚未支持真实 SVG/PNG/PDF 导出，请使用前端已成功渲染的画布导出",
                code=40030,
            )

        export_dir = self.settings.storage_path / "exports" / str(diagram.project_id) / str(diagram.id)
        export_dir.mkdir(parents=True, exist_ok=True)
        version = version if version is not None else diagram.version
        snapshot = self.db.get(DiagramVersion, (diagram.id, version))
        if not snapshot and version != diagram.version:
            raise NotFoundException("找不到所选图表版本")
        data = DiagramService(self.db).serialize_diagram(diagram, snapshot)
        mapping = data["node_mapping_json"] or {}
        stem = filename or f"diagram_{diagram.id}_v{version}"
        safe_stem = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in stem)[:128]
        content = f"# {data['title']}\n\n```mermaid\n{data['mermaid_code']}\n```\n"
        if data.get("generation_mode") in ("business", "edited"):
            warning = scope_warning(data.get("generation_reason"))
            if warning:
                content += "\n" + warning + "\n"
        revision = data["code_version"]
        details = [
            dict(node_id=key, file_path=item["file_path"], start_line=item.get("start_line"),
                 end_line=item.get("end_line"), reference_line=item.get("reference_line"),
                 location_label=item.get("location_label"),
                 reference_kind=item.get("reference_kind") or ("model" if item.get("reference_line") else None),
                 **{k: item[k] for k in ("guard_line", "evidence_nodes", "also_cited", "evidence_role")
                    if item.get(k)})
            for key, node in mapping.items()
            for item in source_locations(node)
            if revision and item.get("node_id") == key and item.get("code_version") == revision
        ]
        locations = [[row["node_id"], row["file_path"], row["start_line"], row["end_line"]] for row in details]
        proof = dict(project=str(diagram.project_id), diagram=str(diagram.id), version=version,
                     revision=revision, draft=False, locations=locations, location_details=details)
        located = {row[0] for row in locations}
        proof["calls"] = [
            dict(site, caller_node=start, target_node=end)
            for end, item in mapping.items() if end in located
            for start, sites in item.get("calls_from", {}).items() if start in located
            for site in sites if site.get("version") == mapping[start].get("file_hash")
        ]
        content += "\n## 版本与源码位置\n\n```json\n" + json.dumps(proof, ensure_ascii=False) + "\n```\n"
        suffix = "md"
        # 以确切 diagram_id 隔离同项目不同图表的同名导出。
        object_key = f"exports/{diagram.project_id}/{diagram.id}/{safe_stem}.{suffix}"
        target = self.settings.storage_path / object_key
        try:
            with target.open("x", encoding="utf-8") as out:
                out.write(content)
        except FileExistsError:
            # An outstanding download must remain bound to its original snapshot.
            target = target.with_name(f"{safe_stem}_v{version}_{uuid4().hex}.{suffix}")
            with target.open("x", encoding="utf-8") as out:
                out.write(content)
            object_key = target.relative_to(self.settings.storage_path).as_posix()
        return {
            "download_url": f"/api/diagrams/{diagram.id}/export/{target.name}",
            "object_key": object_key,
            "format": fmt,
        }

    def resolve_export_path(self, diagram: Diagram, filename: str) -> Path:
        """解析指定图表的导出文件，并拒绝越界或非导出文件路径。

        导出目录不再通过静态文件服务公开。下载请求只能在当前图表所属
        项目的导出目录内读取单个文件；解析后的真实路径仍需位于该目录，
        因此符号链接和 ``..`` 路径也不会把请求带到 storage 外部。
        """

        if not filename or Path(filename).name != filename:
            raise NotFoundException("导出文件不存在")

        export_dir = (self.settings.storage_path / "exports" / str(diagram.project_id) / str(diagram.id)).resolve()
        candidate = (export_dir / filename).resolve()
        try:
            candidate.relative_to(export_dir)
        except ValueError as exc:
            raise NotFoundException("导出文件不存在") from exc

        if candidate.suffix.lower() not in self._DOWNLOAD_SUFFIXES or not candidate.is_file() or candidate.is_symlink():
            raise NotFoundException("导出文件不存在")
        current = export_dir
        for part in candidate.relative_to(export_dir).parts:
            current = current / part
            if current.is_symlink():
                raise NotFoundException("导出文件不存在")
        return candidate

    @staticmethod
    def media_type(path: Path) -> str:
        return {".md": "text/markdown; charset=utf-8"}.get(
            path.suffix.lower(), "application/octet-stream"
        )
