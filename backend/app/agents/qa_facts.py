"""Shared source facts. Only inspect syntax, never import uploaded modules."""
import ast
import re
import textwrap


# A refusal is a sequence of limited knowledge statements. Never extend a
# negative marker to the next sentence, conjunction or independent assertion.
_SCOPE = r"(?:(?:现有|当前|已有|提供的|给出的|给定的|所给的?|检索到的?)?(?:代码|源码|材料|项目|信息|数据|片段)?(?:证据|依据|信息|数据)?)"
_ABSENCE = re.compile(
    r"(?:(?:根据|基于|仅凭)?(?:当前|现有|该|提供的|给出的|已有|所给的?)?"
    r"(?:项目|仓库|材料|代码|源码|源代码|代码片段|文档|上下文|资料|文件)(?:中|里|内|当中)?"
    r"(?:没有|并无|缺少|缺乏|未见|未找到|没有提供|未提供|未包含|未给出|不包含|找不到)"
    r"(?:相关|相应|对应|足够|充分|可用|直接|明确)?的?(?:数据|信息|资料|记录|证据|依据|说明|实现))")
_LIMIT = re.compile(
    rf"(?:{_SCOPE}(?:不足|不充分|不够)(?:以?(?:回答|判断|确认|说明|证明|确定)(?:该|这个)?问题)?"
    rf"|(?:没有|缺少|缺乏|未找到|未提供)(?:足够的?|充分的?)?(?:代码|源码)?(?:证据|依据|数据|信息)(?:(?:支持|表明|证明|说明|确认|判断).+)?"
    rf"|(?:未找到|缺少)足以回答(?:该|这个)?问题的{_SCOPE}"
    rf"|{_SCOPE}(?:未显示|未给出|没有给出|未提供|未包含|不包含|未实现|没有提供|没有显示).+"
    rf"|(?:根据|基于|仅凭|从)?{_SCOPE}(?:无法|不能|难以|未能|不足以)(?:根据|基于|仅凭|从)?{_SCOPE}(?:直接|准确)?(?:判断|确认|确定|回答|推断|证明|得知|预测|说明|给出|推测|核实).*"
    r"|(?:there is |the |provided |available |current )*(?:insufficient (?:code )?(?:evidence|information|data)|(?:code |source )?evidence is insufficient|not enough (?:code )?evidence)(?: to (?:answer|determine|confirm|support|infer|verify).*)?"
    r"|(?:i |we )?(?:cannot|can't|am unable to|are unable to) (?:answer|determine|tell|confirm|verify|infer|predict).*"
    r"|no (?:additional implementation is shown|evidence (?:supports|for|of|that).*)"
    r"|模型判断现有代码证据不足)", re.I)


_INTRO = re.compile(
    rf"(?:(?:仅)?(?:根据|基于|凭|依据|从|结合|就){_SCOPE}(?:中|来看|而言)?"
    r"|(?:based on|from|given|according to|using) (?:the )?(?:provided |available |current )?"
    r"(?:source code|code|source|evidence|information|data))", re.I)
_STOP = re.compile(
    r"[()（）【】《》{}\[\]。.!！?？;；,，：:\n\r\t—–―…]+|--+|\s+-\s+|但是?|然而|不过|并且|而且|同时|"
    r"可是|只是|尽管如此|另外|事实上|实际上|而(?=目前|实际|现在|本|这)|"
    r"\b(?:but|however|and|yet|although|nevertheless|though|whereas|instead)\b", re.I)
_ASSERTION = re.compile(
    r"预计|大约|(?:并|也|还|又)(?:已|会|有|能|支持)|实际上|事实上|肯定|已经|均已|全部|"
    r"(?:仍|却|故|所以|因此|目前|实际|现在|总计|共计)(?:有|为|会|能|可以|\d)|"
    r"(?:共|合计|总共)(?:有|为)?\s*[0-9零〇一二两三四五六七八九十百千万]+|"
    r"(?:总数|数量|金额|人数|数目|笔数|状态|订单数)(?:就是|是|为|=)(?!多少|几|何|否|什么)|"
    r"\b(?:actually|estimated|definitely|in fact|currently|there (?:are|is|were|was)(?! (?:insufficient|not enough|no evidence)))\b", re.I)


def safe_refusal(text):
    if not isinstance(text, str):
        return False
    text = re.sub(r"(?:因此|所以|因而)(?=无法|不能|难以)", "", text)
    text = re.sub(r"(?<=第)\s*(\d+)\s*(?=[周月年季度天次])", r"\1", text)
    # A pause can be whitespace alone. Only absorb a source introduction
    # when it is followed by a complete limit predicate.
    clauses = [s.strip() for s in _STOP.split(text) if s.strip()]
    if clauses:
        opening = _INTRO.match(clauses[0])
        if opening:
            tail = clauses[0][opening.end():].lstrip()
            if tail and _LIMIT.fullmatch(tail):
                clauses[0] = tail
    if clauses and clauses[0] in ("很抱歉", "抱歉"):
        clauses.pop(0)
    if clauses and _INTRO.fullmatch(clauses[0]):
        clauses.pop(0)
    for c in clauses:
        # An introductory source phrase cannot stand alone. A knowledge
        # predicate cannot govern a second assertion separated by whitespace.
        if _ABSENCE.fullmatch(c):
            continue
        if not _LIMIT.fullmatch(c):
            return False
        if re.search(r"[\u3400-\u9fff]\s++(?!多少|是否|能否|何时|哪|第|\d+\s*年|无法|不能|难以|判断|确定|确认)",c):
            return False
        if re.search(r"\b(?:total|count|number|amount|quantity)\s+\d+(?:\s|$)",c,re.I):
            return False
        # A second finite clause is not part of the indirect question.
        finite = re.findall(r"\b(?:is|are|was|were|has|have|had|will|must|can|did|do|does)\b",c,re.I)
        if len(finite)>1 and re.search(r"\b(?:how|what|which|when|whether|where|why)\b",c,re.I):
            return False
        # Keep the indirect question, and audit any subsequent transition.
        scope, *question = re.split(r"是否|能否|有没有|\bwhether\b", c, maxsplit=1, flags=re.I)
        if question and re.search(
                r"实际上?|事实上|但|然而|另据|据统计|确定为|总计|已确认|实际值|结果为|"
                r"\b(?:actually|instead|indeed|in fact|in reality|confirmed|definitely)\b",
                question[0],re.I):
            return False
        if _ASSERTION.search(scope) or re.search(
                r"(?:\s|(?:数量|总数|金额|数目|笔数|订单数))(?:(?:现|今|本|这).{0,8})?(?:有|为|已|共|均|总计|一共|是)\s*[^多少几何]",
                scope):
            return False
        if re.search(r"\b(?:cannot|can't)\b",scope,re.I) and re.search(
                r"\b(?:is|are|were|was|has|have|had|will|must)\b",scope,re.I) and not re.search(
                r"\b(?:how|when|where|which|what|why|insufficient|no evidence|unable to|not enough)\b",scope,re.I):
            return False
    return bool(clauses)


def facts(sources):
    for source in sources:
        try:
            tree = ast.parse(textwrap.dedent(source))
        except (SyntaxError, ValueError, RecursionError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                call = node.exc
                if isinstance(call.func, ast.Name) and call.args and isinstance(call.args[0], ast.Constant):
                    yield "raise", (call.func.id, str(call.args[0].value))
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Constant):
                yield "return", (str(node.value.value),)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                yield "call", (node.func.id,)


RAISE = r"抛(?:出)?|引发|触发|产生.{0,12}异常|\b(?:rais(?:e[sd]?|ing)|throws?|thrown)\b"
RETURN = r"返回|\breturn(?:s|ed|ing)?\b"
CALL = r"调用|委托|\b(?:calls?|invokes?|delegates? to)\b"
CATCH = r"捕获|捕捉|吞掉|吞下|拦截|\b(?:catch(?:es)?|caught|swallows?|handles?)\b"
_VERBS = re.compile(f"(?P<raises>{RAISE})|(?P<returns>{RETURN})|(?P<calls>{CALL})|(?P<catches>{CATCH})",re.I)
_NEGATED = re.compile(r"(?:不(?:会|是|再|能)?|未(?:曾)?|没有|并非|无需|并不|\b(?:no|not|never|without|doesn't|won't|cannot))\s*(?:正常|直接|实际|主动|再|被|去|normally|actually|directly)*\s*$",re.I)


def actions(text):
    """Each event owns only the prefix after the previous event and its object."""
    for clause in re.split(r"[。；;，,！\n]+|!(?!=)|\.(?=\s|$)|而是|而非(?=不)|\b(?:but|instead)\b",text.replace(chr(96),""),flags=re.I):
        events=list(_VERBS.finditer(clause))
        for i,m in enumerate(events):
            left=clause[events[i-1].end() if i else 0:m.start()]
            right=clause[m.end():events[i+1].start() if i+1<len(events) else None]
            # A negative auxiliary can govern coordinated predicates sharing the subject.
            coordinated = re.search(
                r"(?:不会|不再|无需|没有)(?:继续|再)?(?:判断|检查|校验|验证|处理)\s*[\x60\w.]+?\s*(?:或|也不会|或者)\s*$"
                r"|\b(?:does not|will not|cannot)\s+(?:check|inspect|evaluate)\s+[\w.]+\s+or\s*$",
                left, re.I)
            yield m.lastgroup, bool(coordinated or _NEGATED.search(left) or re.search(r"而非\s*$",left)), right.strip(), clause


def action_conflict(text, sources, required=None):
    catalog=set(facts(sources))
    selected={(kind,ts) for kind,ts in catalog if not required or set(ts)==set(required)}
    exceptions={ts for kind,ts in selected if kind=="raise"}
    returns={ts[0] for kind,ts in selected if kind=="return"}
    calls={ts[0] for kind,ts in selected if kind=="call"}
    events=list(actions(text))
    for verb,negative,obj,clause in events:
        if exceptions and verb=="raises" and not negative and any(t in obj for t,_ in exceptions):
            message=re.search(r"""(?:消息|信息|message)\s*(?:为|是|is|:|：)?\s*['"]?([A-Za-z_][A-Za-z_0-9]*)""",text,re.I)
            if message and message[1] not in {msg for _,msg in exceptions}:
                return "异常消息错误"
        if exceptions:
            named=any(t in obj or msg in obj for t,msg in exceptions)
            if verb=="raises" and negative and (named or required or "异常" in obj):
                return "否定源码抛出的异常"
            if not negative and verb=="raises":
                pair=re.search(r"""([A-Za-z_]\w*)\s*\(\s*['"]([^'"]+)['"]\s*\)""",obj,re.ASCII)
                if pair and pair.groups() not in exceptions:
                    return "异常类型或消息与源码冲突"
                if named and re.search(r"(?:Error|Exception)\b",obj,re.ASCII) and not any(t in obj for t,_ in exceptions):
                    return "异常类型错误"
            if not negative and verb=="catches" and (named or required or "异常" in obj):
                return "将抛出解释为捕获或吞掉异常"
            if not negative and verb=="returns" and (named or required or
                    (re.search(r"字符串|正常|string",obj,re.I) and any(t in text for t,_ in exceptions))):
                return "将异常解释为返回值"
        if verb=="raises" and not negative and any(v and re.search(r"(?<!\w)"+re.escape(v)+r"(?!\w)",obj,re.ASCII) for v in returns):
            return "源码返回该值，没有抛出该异常"
        if required and calls:
            if verb=="calls" and negative:
                return "否定源码调用"
            if verb=="returns" and not negative and re.search(r"函数名|字符串|function name|string",obj,re.I):
                return "将调用结果说成函数名字符串"
    return None
