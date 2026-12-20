"""Verify identities and directed containment in the subset emitted by the rule diagrams.

The browser still renders full Mermaid. A construct this reader cannot account
for cannot serve as source evidence for a model response or a manual edit.
"""
from collections import Counter
from dataclasses import dataclass, field
import re
import ast


IDENTIFIER = r"[a-zA-Z_][a-zA-Z0-9_-]*"
FLOW_NODE = rf'({IDENTIFIER})(?:\[(?:"([^"\r\n]*)"|([^\[\]";]+))\])?'
FLOW_LINK = re.compile(
    rf'{FLOW_NODE}\s*(?:(-->|---|==>|-\.->)\s*(?:\|([^|;\r\n]*)\|\s*)?'
    rf'|--\s+("[^"]*"|[^"\[\]{{}};|]+?)\s+-->\s*){FLOW_NODE}'
)
STATE = re.compile(rf'state\s+"([^"]*)"\s+as\s+({IDENTIFIER})')
STATE_LINK = re.compile(rf'(?:{IDENTIFIER}|\[\*\])\s*-->\s*(?:{IDENTIFIER}|\[\*\])(?:\s*:.*)?')
PARTICIPANT = re.compile(rf'(participant|actor)\s+({IDENTIFIER})(?:\s+as\s+([^;]+))?')
SEQUENCE_EVENT = re.compile(
    rf'(?:note\s+(?:over|left of|right of)\s+{IDENTIFIER}(?:\s*,\s*{IDENTIFIER})?'
    rf'|{IDENTIFIER}\s*[-.]+[)>x]+\s*[+-]?\s*{IDENTIFIER})\s*:.*',
    re.IGNORECASE,
)
CLASS = re.compile(rf'class\s+({IDENTIFIER})(?:\["([^"]*)"\])?\s*(\{{)?')
CLASS_RELATION = re.compile(
    rf'{IDENTIFIER}(?:\s+"[^"]*")?\s*(?:<\||[<*o])?(?:--|\.\.)(?:\|>|[>*o])?'
    rf'\s*(?:"[^"]*"\s+)?{IDENTIFIER}(?:\s*:[^;]*)?'
)
MEMBER = re.compile(r'([+\-#~]?)([\w.]+)\([^(){};]*\)(?:\s+[\w~.<>, ]+)?')
HEADERS = {
    "flowchart": "flowchart",
    "graph": "flowchart",
    "stateDiagram": "state",
    "stateDiagram-v2": "state",
    "sequenceDiagram": "sequence",
    "classDiagram": "architecture",
}


@dataclass
class GraphEvidence:
    diagram_type: str
    objects: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    links: list[tuple[str, str, str, str | None]] = field(default_factory=list)

    def declare(self, node_id: str, signature: tuple[str, ...], *, unique: bool = False) -> None:
        if node_id in self.objects and (unique or self.objects[node_id] != signature):
            self.objects[node_id] = None
        else:
            self.objects[node_id] = signature

    def object_signatures(self) -> dict[str, tuple[str, ...]]:
        return {
            node_id: signature
            for node_id, signature in self.objects.items()
            if signature is not None
            and ("+" not in node_id or self.objects.get(node_id.split("+", 1)[0]) is not None)
        }

    def containment_candidates(self) -> set[tuple[str, str]]:
        # The renderer's edge ID joins two IDs with an underscore. Suppress
        # parallel edges and collisions before treating an SVG path as evidence.
        counts = Counter(f"{start}_{end}" for start, end, _, _ in self.links)
        return {
            (start, end) for start, end, arrow, label in self.links
            if arrow == "-->" and label is None and counts[f"{start}_{end}"] == 1
        }


def read_graph(code: str) -> GraphEvidence | None:
    lines = code.strip().splitlines()
    header = lines[0].strip().split()[0] if lines else ""
    diagram_type = HEADERS.get(header)
    if not diagram_type:
        return None
    graph = GraphEvidence(diagram_type)
    owner = None
    for raw_line in lines[1:]:
        line = raw_line.strip().removesuffix(";").rstrip()
        if not line or line.startswith("%%"):
            continue
        if diagram_type == "flowchart":
            # A diamond has its own signature. Changing shape invalidates old evidence.
            decision = re.fullmatch(r'(?:(.+?-->\s*(?:\|[^|;\n]*\|\s*)?))?(' + IDENTIFIER + r')\{"([^"{};\n]+)"\}',line)
            if decision:
                prefix, ident, label = decision.groups()
                graph.declare(ident, (label.strip(), "decision"))
                if not prefix:
                    continue
                line = prefix + ident
            if link := FLOW_LINK.fullmatch(line):
                start, quoted_start, plain_start, arrow, label, inline_label, end, quoted_end, plain_end = link.groups()
                graph.links.append((start, end, arrow or "-->", inline_label if inline_label is not None else label))
                nodes = [(start, quoted_start, plain_start), (end, quoted_end, plain_end)]
            elif node := re.fullmatch(FLOW_NODE, line):
                nodes = [node.groups()]
            elif re.fullmatch(r"(?:style|classDef|class|linkStyle)\s+[\w ,#.:%-]+", line):
                continue
            else:
                return None
            for node_id, quoted, plain in nodes:
                if quoted is not None or plain is not None:
                    graph.declare(node_id, ((quoted if quoted is not None else plain).strip(),))
        elif diagram_type == "state":
            if state := STATE.fullmatch(line):
                graph.declare(state[2], (state[1],))
            elif not STATE_LINK.fullmatch(line) or ";" in line:
                return None
        elif diagram_type == "sequence":
            if participant := PARTICIPANT.fullmatch(line):
                kind, node_id, label = participant.groups()
                graph.declare(node_id, ((label or node_id).strip(), kind), unique=True)
            elif not SEQUENCE_EVENT.fullmatch(line) or ";" in line:
                return None
        elif owner is not None:
            if line == "}":
                owner = None
            elif member := MEMBER.fullmatch(line):
                graph.declare(f"{owner}+{member[2]}", (line,), unique=True)
            elif re.fullmatch(r"[+\-#~]?[\w.]+(?:\s+[\w.]+)?", line):
                continue
            else:
                return None
        elif declaration := CLASS.fullmatch(line):
            node_id, label, opens_block = declaration.groups()
            graph.declare(node_id, (label or node_id,), unique=True)
            if opens_block:
                owner = node_id
        elif CLASS_RELATION.fullmatch(line):
            # A class relation neither defines an object nor proves a source relationship.
            continue
        elif not re.fullmatch(rf'note\s+for\s+{IDENTIFIER}\s+"[^"]*"', line):
            return None
    return graph if owner is None else None


def bind_rule_evidence(code: str, mapping: dict) -> dict:
    graph = read_graph(code)
    if not graph:
        return {}
    objects = graph.object_signatures()
    confirmed = {
        node_id: {**mapping[node_id], "node_id": node_id, "object_label": signature[0]}
        for node_id, signature in objects.items() if node_id in mapping
    }
    for start, end in sorted(graph.containment_candidates()):
        if start in confirmed and end in confirmed:
            parents = confirmed[end].setdefault("structure_from", [])
            if start not in parents:
                parents.append(start)
    return confirmed


def retain_evidence(baseline: str, code: str, mapping: dict | None) -> dict:
    previous, current = read_graph(baseline), read_graph(code)
    if not mapping or not previous or not current or previous.diagram_type != current.diagram_type:
        return {}
    old_objects = previous.object_signatures()
    new_objects = current.object_signatures()
    retained = {}
    for node_id, signature in new_objects.items():
        original = mapping.get(node_id)
        owner = node_id.split("+", 1)[0]
        if (
            isinstance(original, dict)
            and original.get("node_id") == node_id
            and original.get("object_label") == signature[0]
            and signature == old_objects.get(node_id)
            and old_objects.get(owner) == new_objects.get(owner)
        ):
            retained[node_id] = {key: value for key, value in original.items() if key not in ("structure_from", "calls_from")}

    allowed_edges = previous.containment_candidates() & current.containment_candidates()
    for end, item in retained.items():
        sources = [
            start for start in mapping[end].get("structure_from", [])
            if start in retained and (start, end) in allowed_edges
        ]
        calls = {start: sites for start, sites in mapping[end].get("calls_from", {}).items()
                 if start in retained and (start, end) in allowed_edges}
        if calls:
            item["calls_from"] = calls
        if sources:
            item["structure_from"] = sources
    return retained



def normalize_decision_quotes(text: str) -> str:
    """Only repair escaped literal quotes inside a single quoted return label."""
    if not text.lstrip().startswith(("flowchart ", "graph ")):
        return text
    return re.sub(r'(\["return )\\"([A-Za-z_][A-Za-z0-9_]*)\\"("\])', r'\1#quot;\2#quot;\3', text)


def _decision(signature):
    return signature[1:] == ("decision",) or bool(re.fullmatch(r"if (?:not )?[A-Za-z_]\w*", signature[0]))


def decision_proof(text: str, mapping: dict) -> bool:
    """Support a straight chain of boolean guards with literal string returns only."""
    graph = read_graph(text)
    if not graph or graph.diagram_type != "flowchart":
        return False
    nodes = graph.object_signatures()
    if len(nodes) != len(graph.objects):
        return False
    decisions = {k for k,v in nodes.items() if _decision(v)}
    if not decisions:
        return False
    starts = [(a,b) for a,b,arrow,label in graph.links if b in decisions and a not in decisions
              and arrow == "-->" and label is None]
    if len(starts) != 1:
        return False
    owner, current = starts[0]
    item = mapping.get(owner) or {}
    if not item.get("symbol_id") or not item.get("file_path") or item.get("unresolved"):
        return False
    try:
        fn, = ast.parse(item["code"]).body
        if not isinstance(fn, ast.FunctionDef) or item["object_label"] != "function: "+fn.name:
            return False
        body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
        args = {a.arg for a in fn.args.args if isinstance(a.annotation,ast.Name) and a.annotation.id=="bool"}
        def outcome(stmt, ident):
            if not isinstance(stmt,ast.Return) or not isinstance(stmt.value,ast.Constant) or type(stmt.value.value)!=str:
                return False
            label=nodes[ident][0].replace("&quot;",'"').replace("#quot;",'"')
            match=re.fullmatch(r'(?:return\s+|返回[:：]?\s*)("?)(\w+)\1',label)
            return bool(match and match[2]==stmt.value.value)
        used=set()
        for step in body[:-1]:
            if not isinstance(step,ast.If) or step.orelse or len(step.body)!=1 or current not in decisions-used:
                return False
            used.add(current)
            test=ast.unparse(step.test)
            name=test.removeprefix("not ")
            if name not in args:
                return False
            label=nodes[current][0].removeprefix("if ").rstrip("？? ").strip()
            if label in (name, name+" 为真",name+" 是否为真"):
                positive=True
            elif label in ("not "+name,name+" 为假",name+" 是否为假"):
                positive=False
            else:
                return False
            paths={}
            for a,b,arrow,lbl in graph.links:
                if a!=current:
                    continue
                value=(lbl or "").strip('"')
                if value==name+" 为真" and positive:
                    value="真"
                if arrow!="-->" or value not in {"是","真","true","否","假","false","否则",label}:
                    return False
                truth=(value in {"是","真","true",label})==positive
                if truth in paths:
                    return False
                paths[truth]=b
            taken=test==name
            if not outcome(step.body[0],paths[taken]):
                return False
            used.add(paths[taken])
            current=paths[not taken]
        used.add(current)
        if not outcome(body[-1],current) or not decisions <= used:
            return False
        if len(used) != 2*len(decisions)+1 or owner in used:
            return False
        entry=(owner,starts[0][1],"-->",None)
        structure=[edge for edge in graph.links if edge[0] not in decisions and edge!=entry]
        return graph.links.count(entry) == 1 and _structure(nodes,structure,mapping,used,owner)
    except (KeyError,ValueError,IndexError,TypeError,SyntaxError,RecursionError):
        return False


def _structure(nodes, edges, mapping, business, owner=None):
    """Prove the complete containment tree outside the AST. A project root
    has a retained signature but supplies no source. UI placeholders have neither.
    """
    containment = []
    seen_calls = set()
    for start, end, arrow, label in edges:
        target = mapping.get(end) or {}
        sites = target.get("calls_from", {}).get(start)
        if not sites:
            containment.append((start, end, arrow, label))
            continue
        caller = mapping.get(start) or {}
        if (arrow != "-->" or label is not None or (start, end) in seen_calls
                or not caller.get("symbol_id") or not target.get("symbol_id")
                or caller.get("code_version") != target.get("code_version")
                or any(site.get("version") != caller.get("file_hash") or site.get("status") != "resolved"
                       for site in sites)):
            return False
        seen_calls.add((start, end))
    edges = containment
    ids=set(nodes)-business
    if not ids or len(edges)!=len(ids)-1:
        return False
    parents={}
    for start,end,arrow,label in edges:
        if (start not in ids or end not in ids or end in parents or arrow!="-->"
                or label is not None or start not in mapping.get(end,{}).get("structure_from",())):
            return False
        parents[end]=start
    roots=ids-parents.keys()
    if len(roots)!=1:
        return False
    root=next(iter(roots))
    versions=set()
    for key in ids:
        info=mapping.get(key) or {}
        if info.get("node_id")!=key or (info.get("object_label"),)!=nodes[key]:
            return False
        if key!=root:
            if info.get("unresolved") or not info.get("code") or not info.get("file_path"):
                return False
            if info.get("code_version"):
                versions.add(info["code_version"])
        seen=set()
        at=key
        while at in parents:
            if at in seen:
                return False
            seen.add(at)
            at=parents[at]
    if owner:
        file=parents.get(owner)
        if file not in parents or parents[file]!=root:
            return False
        if any(mapping[file].get(k)!=mapping[owner].get(k) for k in ("file_path","file_id","file_hash","code_version")):
            return False
    return len(versions)<=1


def source_problem(baseline, text, mapping, version=None):
    """Return a diagnostic or None. Shared by generation and offline replay."""
    old=read_graph(baseline)
    graph=read_graph(text)
    if not old or not graph or old.diagram_type!=graph.diagram_type:
        return "图结构无法解析或类型不一致"
    if graph.diagram_type!="flowchart":
        return None
    nodes=graph.object_signatures()
    if len(nodes)!=len(graph.objects) or not re.fullmatch(
            r"(?:graph|flowchart)\s+(?:TD|TB|LR|RL|BT);?",text.strip().splitlines()[0].strip()):
        return "图头或节点声明冲突"
    for key,signature in old.object_signatures().items():
        info=mapping.get(key) or {}
        if nodes.get(key)!=signature or info.get("node_id")!=key or info.get("object_label")!=signature[0]:
            return "项目、文件或函数标签与基准不一致"
        if version and info.get("code_version") not in (None,version):
            return "源码版本不一致"
    if any(_decision(v) for v in nodes.values()):
        if not decision_proof(text,mapping):
            return "条件路径、结构连线或返回节点缺少源码证明"
    elif not _structure(nodes,graph.links,mapping,set()):
        return "包含、调用方向或节点缺少同版本源码证明"
    return None
