"""Interpret explicit result comparisons, independently of the source of truth."""
import re
import unicodedata
from typing import NamedTuple


class Verdict(NamedTuple):
    state: str
    reason: str


ALTERNATIVE = re.compile(
    r"其他(?:路径|情况|分支)|另一(?:条|个)?(?:路径|分支)|否则|若非|不同分支|"
    r"\b(?:else|otherwise|another branch|other branches|in other cases)\b", re.I)
_MAYBE = re.compile(r"(?<!不)可能|不确定|无法判断|也许|或许|是否|\b(?:might|maybe|possibly|could|whether|perhaps)\b", re.I)
_INPUT = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*(==|=|!=|≠|<>|不等于|等于)\s*(true|false)(?!\w)", re.I | re.ASCII)
_NEG = r"!=|≠|<>|不等于|不为|并非|并不|不是|而非|而不是|没有|不会|不可能|非|未|不|\b(?:not|never|isn't|doesn't|won't|cannot|rather than|instead of)\b"
_PRED = r"返回(?:的)?(?:值|结果)?|结果|答案|状态|输出|得到|应(?:该|当)?(?=为|是)|取值|结论|给出|产生|\b(?:returns?|returned|result|output|status|yields?|produces?|answer|gives?)\b"
# Only grammatical links and type modifiers can intervene between verb and object.
_BRIDGE = re.compile(
    rf"(?P<negative>{_NEG})|(?:==|=|:|就是|等于|应该|应当|应|为|是|的|了|会|将|一[个种]|"
    r"字符串|字串|文本|常量|字面量|字符|枚举|代码|标识符|类型|状态码|错误代码|错误码|状态|值|结果|名称|名为|名叫|称为|标记|标志|形式|相当于|具体|对应|一个|"
    r"\b(?:is(?!n')|equals?|to|of|a|an|the|as|will|be|value|string|literal|constant|text|"
    r"response|status|code|enum|identifier|token|label|symbol|named|equal|result|type|does|do|actually|directly)\b)", re.I)
_VERB = re.compile(_PRED, re.I)
_BEFORE = re.compile(rf"(?:{_NEG})\s*(?:直接|实际|会|正常|actually|directly)?\s*$", re.I)
_ID = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_CONTEXT = re.compile(r"(?:当|且|时|如果|则|在|该函数|函数|此时|也会|并|实际|最终|将|会|直接|应该|"
                      r"\b(?:it|the|function|does|will|if|when|then|and|actually|directly)\b|[\s()、])*", re.I)


def normalize(text):
    return unicodedata.normalize("NFKC", text).replace("’", "'").replace(chr(96), "")


def inputs(text):
    for m in _INPUT.finditer(normalize(text)):
        yield m[1], (m[3].lower()=="true") != (m[2] in ("!=","≠","<>","不等于"))


_QUOTED = re.compile(r"""(?<![A-Za-z])(?P<q>["'\x60])(?P<body>[^\n]*?)(?P=q)|“([^”\n]*)”|‘([^’\n]*)’""")
_NATIVE = re.compile(r"(?:True|False|None|[+-]?\d+(?:\.\d+)?)(?![\w.])", re.ASCII)


def _preserve(text, values):
    """Keep the source spelling of payloads out of prose normalization."""
    prefix = "LITERAL_"
    while prefix in text:
        prefix += "_"
    literals = {}
    def protect(m):
        value = next(x for x in (m["body"],m[3],m[4]) if x is not None)
        if m["q"] == chr(96):
            # Keep inline calls opaque, including all commas in their arguments.
            if value not in values and re.fullmatch(r"[a-zA-Z_]\w*\([^()]*\)",value):
                return " 调用表达式 "
            if _INPUT.fullmatch(value) or re.fullmatch(r"[!=<>≠]+",value):
                return value
            if len(value)>=2 and value[0] in ("'",'"') and value[-1]==value[0]:
                value = value[1:-1]
        key = prefix + str(len(literals))
        literals[key] = value
        return " "+key+" "
    return _QUOTED.sub(protect,text), literals


def outcome(text, target, values):
    """Only a path-specific, exact value may establish a return."""
    text,literals = _preserve(text, values)
    text = re.sub(r"\[\d+\]", "", normalize(text))
    text = _INPUT.sub(" ", text)
    text = re.sub(r"[()]|\*{1,2}", " ", text)
    aliases = {v.casefold() for v in values if isinstance(v,str)}
    affirmed = False
    unresolved = False
    segments = re.split(r"[。;,\n?]+|!(?!=)|\.(?=\s|$)|而是|(?=而非|而不是)|\bbut\b", text, flags=re.I)
    for segment in segments:
        part = segment.strip()
        if not part or _CONTEXT.fullmatch(part):
            continue
        if _MAYBE.search(part) or ALTERNATIVE.match(part):
            unresolved = True
            continue
        alt = ALTERNATIVE.search(part)
        if alt:
            part = part[:alt.start()].strip()
            unresolved = True
        while part:
            match = _VERB.search(part)
            lead = part[:match.start()] if match else ""
            negative = _BEFORE.search(lead)
            if not negative:
                negative = re.search(
                    r"(?:不|未|非|没有|\bnever|\bnot)(?:会|能|应|该|再|真的|直接|实际|正常|被|"
                    r"actually|really|directly|normally|be|going|to|\s){1,24}$", lead, re.I)
            if not _CONTEXT.fullmatch(lead[:negative.start()] if negative else lead):
                unresolved = True
            rest = part[match.end():].lstrip() if match else part
            signs = int(bool(negative))
            while rest:
                token = _ID.match(rest)
                if token and (token[0] in values or token[0] in literals):
                    break
                link = _BRIDGE.match(rest)
                if not link:
                    break
                signs += int(bool(link["negative"]))
                rest = rest[link.end():].lstrip()
            obj = _NATIVE.match(rest) or _ID.match(rest)
            if signs > 1:
                unresolved = True
                break
            word = obj[0] if obj else ""
            # A description can contain extra words. Locate a unique symbolic
            # complement, never jump over a conditional, contrast or another action.
            if match and not (_NATIVE.fullmatch(word) or word.isupper() or word.casefold() in aliases):
                candidates = [m for m in _ID.finditer(rest)
                              if m[0].isupper() or m[0].casefold() in aliases]
                if len(candidates)==1:
                    prefix = rest[:candidates[0].start()]
                    if not (_VERB.search(prefix) or _BEFORE.search(prefix) or re.search(
                            r"不|非|无|未|如果|若|当|没有|以外|排除|除了|!=|≠|<>|\b(?:if|when|unless|not|never|except|without)\b",
                            prefix, re.I)):
                        obj = candidates[0]
                        word = obj[0]
                        unresolved = True
            # Case folding recognizes possible symbols but never substitutes a value.
            value = literals.get(word,word)
            if word not in literals and _NATIVE.fullmatch(word):
                import ast
                try:
                    value = ast.literal_eval(word)
                except (ValueError, SyntaxError):
                    unresolved = True
                    break
            elif word not in literals and word not in values and word.casefold() not in aliases and not word.isupper():
                unresolved = True
                break
            if obj is None:
                unresolved = True
                break
            # A number introducing a comparison, or an identifier introducing a
            # condition, is an operand rather than a bare return value.
            if not match and not signs and re.match(
                    r"\s*(?:[<>]=?|==|大于|小于|高于|低于|为(?:真|假)|成立|不成立|时|is (?:true|false))",
                    rest[obj.end():],re.I):
                unresolved = True
                break
            equal = type(value) is type(target) and value == target
            if signs and equal:
                return Verdict("contradicted", "分支结论否定了实际返回值 "+repr(target))
            if not signs and not equal:
                return Verdict("contradicted", f"分支主张返回 {value!r}，实际返回 {target!r}")
            if not signs:
                affirmed = True
            part = rest[obj.end():].strip(" .")
            if part:
                part = re.sub(r"^(?:而|并且|并|且|\band\b)\s*", "", part, flags=re.I)
                if not (_VERB.search(part) or _BEFORE.match(part) or _BRIDGE.match(part)):
                    unresolved = True
                    break
    if affirmed and not unresolved:
        return Verdict("verified", "结果比较关系和返回值一致")
    return Verdict("unverified", "未唯一证明当前路径的肯定结论")

