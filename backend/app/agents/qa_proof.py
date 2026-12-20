"""Additional proofs based on versioned, dependency-resolved search hits."""
import ast
import re
import time
import textwrap

from app.agents.qa_answer import InvalidAnswer
from app.agents.llm_provider import ModelTimeoutError


def definition(item, version):
    if (item.get("revision") != version or item.get("kind") != "function"
            or item.get("start_line") != item.get("symbol_start_line")
            or item.get("end_line") != item.get("symbol_end_line")):
        return
    try:
        node, = ast.parse(textwrap.dedent(item["content"])).body
        if (isinstance(node, ast.FunctionDef) and node.name == item["symbol"]
                and not node.decorator_list and node.lineno == 1
                and node.end_lineno == item["end_line"] - item["start_line"] + 1):
            return node
    except (KeyError, SyntaxError, TypeError, ValueError, RecursionError):
        return


def complete_call(question, answer, cited, evidence, version, info):
    """Attach only a unique indexed definition of the direct delegated call."""
    if not re.search(r"调用.{0,6}(?:哪个|什么|哪些)|which function", question, re.I):
        return answer, cited
    for item in evidence:
        if "definition" not in item.get("sources", []):
            continue
        fn = definition(item, version)
        if not fn or fn.name not in question:
            continue
        body = [s for s in fn.body if not isinstance(s, ast.Expr)]
        if len(body)!=1 or not isinstance(body[0],ast.Return):
            continue
        call=body[0].value
        if not isinstance(call,ast.Call) or not isinstance(call.func,ast.Name):
            continue
        name=call.func.id
        targets=[x for x in evidence if x.get("symbol")==name and "call" in x.get("sources",[])]
        if (len(targets)!=1 or not definition(targets[0],version)
                or not re.search(r"\b"+re.escape(name)+r"\b",answer,re.ASCII)):
            raise InvalidAnswer("直接调用缺少唯一、同版本且完整的被调用函数依据")
        missing=[x for x in (item,targets[0]) if x not in cited]
        if missing:
            info["indexed_citations"]=[x["id"] for x in missing]
            answer=answer.rstrip("。 .")+" "+''.join(f"[{x['id']}]" for x in missing)+"。"
            cited=[*cited,*missing]
        break
    return answer,cited


def timed_answer(provider,info,*args,**kwargs):
    """Retry inference only, before validation or database writes."""
    attempts=info["attempts"]=[]
    configured=getattr(getattr(provider,"settings",None),"llm_timeout_seconds",30)
    limit=min(configured,75) if isinstance(configured,(int,float)) else 30
    deadline=time.monotonic()+2*limit
    for n in range(2):
        start=time.monotonic()
        if start>=deadline:
            raise ModelTimeoutError("推理总时限已到")
        provider.request_budget=min(limit,deadline-start)
        status="error"
        try:
            result=provider.chat(*args,**kwargs)
            if time.monotonic()>deadline:
                raise ModelTimeoutError("忽略超时结果")
            status="ok"
            return result
        except (ModelTimeoutError,TimeoutError):
            status="timeout"
            if n:
                raise
        finally:
            attempts.append(dict(status=status,elapsed_ms=round(1000*(time.monotonic()-start))))
