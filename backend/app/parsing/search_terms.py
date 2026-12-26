"""Shared tokenization for lexical search and bilingual code features."""

import ast
from collections import defaultdict
from dataclasses import dataclass, field
import io
import keyword
import re
import textwrap
import tokenize


# Map concepts rather than expanding query synonyms into unrelated business areas.
CONCEPTS = {
    "account": "account 账号 帐号 账户 帐户",
    "admin": "admin administrator 管理员",
    "analysis": "analyze analysis analyse 分析",
    "api": "api endpoint route interface 接口",
    "auth": "auth authenticate authentication 认证 鉴权 验证身份 身份识别",
    "check": "check verify validate validation verification 检查 核验 校验 验证 验明",
    "chunk": "chunk segment block 分块 切片 代码块 片段",
    "clone": "clone cloned 克隆",
    "compensate": "compensate compensation 补偿",
    "count": "count number 数量 多少",
    "create": "create creation created 新建 创建",
    "credential": "credential credentials 凭据 凭证",
    "current": "current latest lastindexversion 现有 当前 最新",
    "database": "database db 数据库",
    "decode": "decode decoding 解码",
    "declaration": "declaration declared 声明",
    "delivery": "delivery shipping shipment 配送 运送 发货",
    "weight": "weight mass 重量 重量值 重量限制",
    "borrow": "borrow borrowing loan 借用 借阅 借出",
    "member": "member membership 会员 成员",
    "available": "available availability 可用 可借 可用量",
    "reservation": "reserve reservation booking 预约 预订",
    "fine": "fine penalty 罚款 罚金",
    "lost": "lost missing 丢失 遗失",
    "late": "late overdue 逾期 超期",
    "day": "day days 天数",
    "parcel": "parcel package 包裹 包件",
    "sms": "sms 短信",
    "notification": "notification notify remind reminder 通知 提醒",
    "email": "email mail 邮件 邮箱",
    "send": "send deliver publish 发送 推送 发布",
    "detect": "detect detection identify determine 判断 识别 检测 辨别",
    "diagnostic": "diagnostic diagnostics 诊断",
    "diagram": "diagram graph chart 图表 流程图",
    "directory": "dir directory directories folder ignoredparts 目录 文件夹",
    "download": "download 下载",
    "enable": "enable enabled activate activated turnon 启用 打开 开启 激活",
    "encoding": "encoding charset 编码 字符集",
    "evidence": "evidence citation reference sourcemap 证据 引用 引文",
    "expire": "expiry expire expiration expired 到期 过期 失效 有效期",
    "export": "export 导出",
    "fail": "fail failed failure error exception 失败 出错 报错 异常",
    "fee": "fee freight charge 费 运费 费用",
    "file": "file 文件",
    "foreignkey": "foreignkey foreignkeys 外键",
    "format": "format fmt 格式",
    "forecast": "forecast predict prediction 下周 明天 未来 预测",
    "generate": "generate generation 生成",
    "git": "git",
    "hash": "hash digest 哈希 散列",
    "ignore": "ignore ignored skip skipped exclude 忽略 跳过 排除",
    "import": "import ingest 导入",
    "index": "index 索引",
    "installment": "installment instalment 分期 分期付款",
    "inventory": "inventory inventorylevel stock 库存",
    "line": "line 行号 行段",
    "llm": "llm 大模型 大语言模型 模型调用",
    "login": "login logon signin 登录 登陆 登入 登进 登陆账户 登入账号",
    "logout": "logout signout 注销 退出登录",
    "model": "model 模型",
    "order": "order purchase 订单",
    "owner": "owner ownership 所有者 所属 其他人 别人",
    "parse": "parse parser parsing parsed 解析 重新解析 重解析 读取代码 读取源码",
    "password": "password passwd pwd 密码 口令",
    "path": "path 路径",
    "payment": "payment pay 支付 付款",
    "permission": "permit permission authorize access 权限 授权 访问",
    "production": "production prod 生产环境 生产",
    "prior": "prior previous old 旧 先前 原有",
    "project": "project 项目",
    "read": "read readline load 读取 加载",
    "refund": "refund reimbursement 退款 退费",
    "register": "register registration signup 注册",
    "remove": "remove delete cleanup clean 清理 移除 删除 删掉 清除",
    "repo": "repo repository 仓库",
    "request": "request chat 请求 调用",
    "retain": "retain retained preserve keep 保留 留存",
    "revision": "revision version 版本",
    "rollback": "rollback 回滚 撤回",
    "save": "save persist persisted record 保存 写入 持久化 记录",
    "scan": "scan scanner 扫描",
    "signature": "signature sign 签名",
    "source": "source codebase 源文件 源码 代码",
    "snapshot": "snapshot 快照",
    "sqlite": "sqlite sqlite3",
    "status": "status state 状态",
    "symbol": "symbol function method 函数 方法 符号",
    "sync": "sync synchronize synchronise synchronization 同步 更新",
    "task": "task job 任务",
    "time": "time datetime 时间",
    "timeout": "timeout 超时",
    "token": "token jwt 令牌",
    "traversal": "traversal traversalattack 路径穿越 目录穿越 穿越 越界 逃逸 非法相对路径 绝对路径 盘符路径",
    "upload": "upload 上传",
    "user": "user 用户",
    "zip": "zip archive 压缩包",
    "amount": "amount 金额",
    "calculate": "calculate compute calculation 计算",
    "change": "change changed modify modified diff different added deleted 变化 变更",
    "boundary": "boundary bound limit 边界",
    "constraint": "constraint enforce 约束",
    "split": "split splitline splitlines partition 拆分 切分",
    "python": "python py",
}
ALIASES = {alias: concept for concept, aliases in CONCEPTS.items() for alias in aliases.split()}
STOP_WORDS = set(keyword.kwlist) | set(
    "the a an and are can by does do for how in is it of on or that to what when where which will with "
    "about be after before this then they you your self true false none return def "
    "后 前 会 是否 若 当 用 按 里 从 到 没 有 不 能 了 的 该 在 对 与 和 要 把 时 先 再 地 "
    "怎么 怎样 如何 哪些 什么 什么时候 哪里 系统 现在 其中 能否 可以 支持 是否会 怎样做 "
    "如何判断 怎么判断 有没有 哪个 方式 实现 进行 一次 自动 一般 起止 实际 "
    "避免 开始 处理 已经 知道 之前 之后 后端 如果 过程 过程中 或 被 吗".split()
)
# Common actions and objects contribute context but require a more specific anchor.
GENERAL_TERMS = set(
    "account boundary check current file read request save source status task time user project "
    "change constraint declaration detect enable calculate count directory format remove python".split()
)
TABLE_NAMES = {"alias", "thesaurus", "glossary", "lexicon", "synonym", "term", "translation", "vocabulary"}
WORDS = re.compile(r"[A-Za-z_][A-Za-z_0-9]*|[\u3400-\u9fff]+")
CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
CJK = re.compile(r"[\u3400-\u9fff]")
CHINESE_TERMS = re.compile("(" + "|".join(
    sorted((word for word in ALIASES.keys() | STOP_WORDS if CJK.fullmatch(word[0])), key=lambda word: (-len(word), word))
) + ")")
ENGLISH_COMPOUNDS = re.compile(r"\b(?:foreign[ _-]+keys?|(?:sign|log|turn)[ _-]+(?:in|on|out))\b", re.I)
RUNTIME_COUNTS = re.compile(
    r"(?:本|下|上|这)(?:周|月|季度|年)[^？?。]{0,24}(?:多少|几条|几笔|几次)"
    r"|(?:现在|目前|此刻|实时|截至今天|当前线上)[^？?。]{0,24}(?:有多少|有几条|有几笔|总共有)"
    r"|\bhow many\b[^?]{0,80}\b(?:right now|today|currently|at the moment)\b",
    re.I,
)


def _singular(word):
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and len(word) > 3 and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def keyword_terms(text: str) -> set[str]:
    """Extract complete words, including snake_case, camelCase and compound names."""
    words = set()
    for token in WORDS.findall(text):
        if CJK.match(token):
            for part in CHINESE_TERMS.split(token):
                if part and part not in STOP_WORDS:
                    if part in ALIASES:
                        words.add(part)
                    else:
                        words.update(part[i:i + 2] for i in range(len(part) - 1))
        elif token.lower() in ALIASES:
            words.add(token.lower())
        else:
            parts = CAMEL_BOUNDARY.sub("_", token).lower().split("_")
            words.update(_singular(part) for part in parts if len(part) > 1)
            compound = "".join(parts)
            if compound in ALIASES:
                words.add(compound)
    words.update(re.sub(r"[ _-]+", "", item.lower()) for item in ENGLISH_COMPOUNDS.findall(text))
    return words - STOP_WORDS


def concepts(words: set[str]) -> set[str]:
    result = {ALIASES.get(word, word) for word in words}
    if "foreignkey" in result:
        result.difference_update({"foreign", "key"})
    if "password" in result:
        result.add("credential")
    return result


@dataclass
class SourceTerms:
    code: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    hints: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    calls: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    reads: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))
    writes: dict[int, set[str]] = field(default_factory=lambda: defaultdict(set))


def _script_text(source: str, path: str) -> str:
    """Index an SFC script/handler slice or TS code without comment tokens."""
    from app.parsing.vue_parser import typescript_tree

    # Vue event slices start at the attribute and end before its closing quote.
    if path.lower().endswith(".vue"):
        source = re.sub(r"""^\s*(?:@|v-on\b)[^\s=]*\s*=\s*["']?""",
                        lambda m: re.sub(r"[^\n]", " ", m[0]), source)
    if "//" not in source and "/*" not in source:
        return source
    raw = bytearray(source.encode())
    stack = [typescript_tree(bytes(raw), path)]
    while stack:
        node = stack.pop()
        if node.type == "comment":
            raw[node.start_byte:node.end_byte] = re.sub(rb"[^\n]", b" ", node.text)
        else:
            stack.extend(node.named_children)
    return raw.decode()


def source_terms(source: str, *, script_path: str = "") -> SourceTerms:
    """Find executable terms and relationships on physical source lines."""
    if script_path:
        source = _script_text(source, script_path)
    source = textwrap.dedent(source)
    runtime_strings, table_lines = [], set()
    terms = SourceTerms()
    try:
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Load):
                    terms.reads[node.lineno].add(node.id)
                elif isinstance(node.ctx, ast.Store):
                    terms.writes[node.lineno].add(node.id)
            if isinstance(node, ast.Call):
                values = [*node.args, *(arg.value for arg in node.keywords)]
                if isinstance(node.func, ast.Name):
                    terms.calls[node.lineno].add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    terms.calls[node.lineno].add(node.func.attr)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                names = [target.id for target in targets if isinstance(target, ast.Name)]
                if (isinstance(node.value, ast.Dict) and len(names) == len(targets)) or any(
                    TABLE_NAMES & keyword_terms(name) for name in names
                ):
                    table_lines.add(node.lineno)
                values = [node.value] if any(
                    isinstance(target, (ast.Attribute, ast.Subscript)) for target in targets
                ) else []
            elif isinstance(node, (ast.Compare, ast.Return, ast.Raise)):
                values = ast.iter_child_nodes(node)
            else:
                continue
            for value in values:
                if isinstance(value, ast.Dict):
                    # Structured results emitted by a call or return contain runtime
                    # messages. Standalone glossary literals still contribute only hints.
                    runtime_strings.extend(
                        (item.lineno, item.value)
                        for key, item in zip(value.keys, value.values)
                        if isinstance(key, ast.Constant)
                        and key.value in ("status", "message", "reason", "detail")
                        and isinstance(item, ast.Constant) and isinstance(item.value, str)
                    )
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    runtime_strings.append((value.lineno, value.value))
                elif isinstance(value, ast.JoinedStr):
                    runtime_strings.extend(
                        (value.lineno, part.value) for part in value.values
                        if isinstance(part, ast.Constant) and isinstance(part.value, str)
                    )
    except (SyntaxError, ValueError, RecursionError):
        # For an incomplete symbol slice, keep identifiers and treat text as hints.
        pass

    code, hints = terms.code, terms.hints
    for line, value in runtime_strings:
        code[line].update(keyword_terms(value[:2000]))
    imports = {
        line_no for line_no, line in enumerate(source.split("\n"), 1)
        if line.lstrip().startswith(("import ", "from "))
    }
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            line = token.start[0]
            if token.type == tokenize.NAME and not keyword.iskeyword(token.string):
                target = hints if line in imports or line in table_lines else code
                target[line].update(keyword_terms(token.string))
            elif token.type == tokenize.COMMENT:
                hints[line].update(keyword_terms(token.string))
            elif token.type == tokenize.STRING and token.line.lstrip().startswith(('"""', "'''")):
                hints[line].update(keyword_terms(token.string[:2000]))
    except (tokenize.TokenError, IndentationError):
        pass
    return terms
