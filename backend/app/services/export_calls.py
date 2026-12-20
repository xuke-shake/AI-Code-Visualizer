"""Verify calls against the selected snapshot, never against the latest project."""
import ast
from app.tools.diagram_evidence import read_graph


def valid_site(node, site):
    if not isinstance(site, dict) or site.get("status") != "resolved" or site.get("version") != node["file_hash"]:
        return False
    try:
        a, b, x, y = (site[k] for k in ("start_line", "end_line", "start_col", "end_col"))
        if not all(type(i) is int for i in (a,b,x,y)) or min(x,y)<0 or not node["start_line"] <= a <= b <= node["end_line"]:
            return False
        lines = node["code"].split("\n")[a-node["start_line"]:b-node["start_line"]+1]
        if len(lines)!=b-a+1 or x >= len(lines[0].encode()) or y > len(lines[-1].encode()):
            return False
        raw = [line.encode() for line in lines]
        raw[-1] = raw[-1][:y]
        raw[0] = raw[0][x:]
        text = b"\n".join(raw).decode()
        if not text or text != site["source"] or not site["caller"] or node["object_label"].split(": ",1)[-1].split(".")[-1]!=site["caller"].split(".")[-1]:
            return False
        call = ast.parse(text, mode="eval").body
        return isinstance(call, ast.Call) and site["evidence"] in (text, ast.get_source_segment(text, call.func)+"()")
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, SyntaxError, RecursionError):
        return False


def verified_mapping(code, mapping, revision):
    if not mapping or not any(isinstance(v,dict) and "calls_from" in v for v in mapping.values()):
        return mapping
    graph = read_graph(code)
    links = graph.containment_candidates() if graph else set()
    signatures = graph.object_signatures() if graph else {}
    valid = {k for k,v in mapping.items() if isinstance(v,dict) and revision and v.get("code_version")==revision
             and not v.get("unresolved") and v.get("node_id")==k and v.get("file_path") and v.get("file_hash")
             and v.get("code") and k in signatures and signatures[k][0]==v.get("object_label")}
    result = dict(mapping)
    for end,item in mapping.items():
        if not isinstance(item,dict) or "calls_from" not in item:
            continue
        groups = item["calls_from"]
        target = result[end] = dict(item)
        target.pop("calls_from")
        if end not in valid or not isinstance(groups,dict):
            continue
        for start,sites in groups.items():
            if start in valid and (start,end) in links and isinstance(sites,list):
                accepted = [site for site in sites if valid_site(mapping[start],site)]
                if accepted:
                    target.setdefault("calls_from",{})[start] = accepted
    return result
