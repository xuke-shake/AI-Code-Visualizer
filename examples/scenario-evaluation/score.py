"""Check saved evidence without importing or executing the sampled business program."""

import csv
import hashlib
import json
from prompts import CODE, ROOT, functions
from app.agents.scenario_generator import assisted_candidates, function_paths

OUT = ROOT / "results"


def lookup(filename):
    with (ROOT / filename).open(encoding="utf-8", newline="") as fp:
        return {r["编号"]: r for r in csv.DictReader(fp, delimiter="\t")}


def independent_case(name, data):
    # Test oracle for this specific six-function exercise, independent of the AST solver.
    if name == "login":
        return "L1" if not data["account_found"] else "L3" if data["password_matches"] else "L2"
    if name == "register":
        if data["duplicate"]:
            return "R1"
        return "R2" if data["age"] < 18 else "R3" if data["age"] > 120 else "R4"
    if name == "withdraw":
        if data["frozen"]:
            return "W1"
        return "W2" if data["amount"] <= 0 else "W3" if data["amount"] > data["balance"] else "W4"
    if name == "reserve":
        return "S1" if data["quantity"] <= 0 else "S2" if data["quantity"] > data["stock"] else "S3"
    if name == "pay":
        return "P1" if data["already_paid"] else "P2" if data["cancelled"] else "P3"
    if name == "coupon":
        return "C1" if data["expired"] else "C2" if data["total"] < 100 else "C3"
    raise ValueError(name)


def score():
    for line in (ROOT / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        expected, path = line.split(maxsplit=1)
        # Git on Windows may checkout CRLF.  The frozen checksums describe the
        # logical file contents (LF), so normalize only line endings here.
        data = (ROOT / path).read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(data).hexdigest() == expected, path
    reference, review = lookup("reference.tsv"), lookup("review.tsv")
    assert len(reference) == 20 and reference.keys() == review.keys()
    groups = [
        json.loads((OUT / f"{g}.raw.json").read_text(encoding="utf-8"))
        for g in ("plain", "module", "direct")
    ]
    for group in groups:
        assert group["settings"] == groups[0]["settings"]
        assert group["model"] == groups[0]["model"] and group["revision"] == groups[0]["revision"]
        assert [r["function"] for r in group["runs"]] == [f[0] for f in functions()]
    module = {r["function"]: r["raw"] for r in groups[1]["runs"]}
    rows = {}
    lines = CODE.splitlines()
    for name, code, first in functions():
        source = dict(code=code, paths=function_paths(code, first))
        candidates = assisted_candidates(source, module[name])
        exports = {}
        for group in ("exports", "assisted"):
            items = json.loads(
                (OUT / group / f"{name}.json").read_text(encoding="utf-8")
            )
            sections = (OUT / group / f"{name}.md").read_text(encoding="utf-8").split("## 场景 ")[1:]
            assert len(items) == len(candidates) == len(sections)
            for item, markdown in zip(items, sections):
                assert item["origin"] == ("rules" if group == "exports" else "assisted")
                assert item["status"] == "待确认"
                assert all(
                    item[k] in markdown
                    for k in ("inputs", "condition", "behavior", "status", "version", "expected")
                )
                assert item["evidence"].replace("\n", "\n    ") in markdown
            exports[group] = items
        for item, rule, candidate in zip(exports["assisted"], exports["exports"], candidates):
            assert candidate.inputs == item["inputs"] and candidate.condition == item["condition"]
            assert candidate.suggestion == item["suggestion"] == item["expected"]
            assert all(
                item[k] == rule[k]
                for k in ("inputs", "condition", "behavior", "steps", "evidence", "start", "end")
            )
            data = json.loads(item["inputs"])
            cid = independent_case(name, data)
            if cid in rows:
                raise AssertionError("duplicate output: " + cid)
            answer = reference[cid]
            assert independent_case(name, json.loads(answer["输入JSON"])) == cid
            trace = "→".join(
                [str(s["line"]) + ("真" if s["taken"] else "假") for s in item["steps"]]
                + [str(item["end"])]
            )
            cond = (
                trace == answer["流程步骤"]
                and all(s["test"] in lines[s["line"] - 1] for s in item["steps"])
                and not item.get("warning")
                and set(data) == set(json.loads(answer["输入JSON"]))
            )
            target = answer["当前代码行为"]
            actual = item["behavior"].replace("'", '"')
            result = actual == (target if target.startswith("raise ") else f'return "{target}"')
            start, end = item["start"], item["end"]
            proof = (
                item["file"] == "business.py"
                and item["function"] == answer["函数"]
                and f"{start}-{end}" == answer["依据行"]
                and actual == lines[end - 1].strip()
                and item["evidence"] == "\n".join(lines[start - 1 : end])
                and cond
            )
            rows[cid] = dict(
                模块条件=int(cond),
                模块结果=int(result),
                模块依据=int(proof),
                模块输入=item["inputs"],
                模块行为=item["behavior"],
                源码行=f"{start}-{end}",
                模型建议=candidate.suggestion,
            )
    comparisons = []
    for cid, entry in reference.items():
        checked = rows.get(
            cid,
            dict(
                模块条件=0, 模块结果=0, 模块依据=0, 模块输入="遗漏", 模块行为="", 源码行="", 模型建议=""
            ),
        )
        comparisons.append(
            dict(
                编号=cid,
                函数=entry["函数"],
                参考条件=entry["触发条件"],
                参考行为=entry["当前代码行为"],
                **checked,
                **{k: v for k, v in review[cid].items() if k != "编号"},
            )
        )
    with (OUT / "comparison.tsv").open("w", encoding="utf-8", newline="") as fp:
        writer = csv.DictWriter(
            fp, fieldnames=comparisons[0].keys(), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(comparisons)
    for group in ["普通", "模块"]:
        correct = sum(int(r[group + "条件"]) * int(r[group + "结果"]) for r in comparisons)
        evidence = sum(int(r[group + "依据"]) for r in comparisons)
        print(group, "条件和结果", correct, "/20，依据", evidence, "/20")


if __name__ == "__main__":
    score()
