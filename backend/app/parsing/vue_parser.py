"""索引 Vue 单文件组件的内嵌脚本，所有位置均相对于原始 .vue 文件。"""
import re
from collections import Counter
from html import unescape
from html.parser import HTMLParser

from tree_sitter import Language, Parser

from app.parsing.source_lines import normalize_newlines
from app.parsing.tree_parser import SymbolInfo


def _parser(jsx=False):
    import tree_sitter_typescript as ts

    parser = Parser()
    parser.language = Language(ts.language_tsx() if jsx else ts.language_typescript())
    return parser


def _expression(node):
    while node is not None:
        if node.type in ("as_expression", "satisfies_expression", "non_null_expression"):
            node = node.named_children[0] if node.named_child_count else None
        elif node.type in ("parenthesized_expression", "expression_statement", "program"):
            parts = [child for child in node.named_children if child.type != "comment"]
            if len(parts) != 1:
                break
            node = parts[0]
        else:
            break
    return node


def empty_iteration(node, *, template=False):
    """Only prove empty literals. A zero-length array is still truthy in JS."""
    value = _expression(node)
    if not value:
        return False
    if value.type in ("array", "object"):
        return not any(c.type != "comment" and (c.is_named or c.type == ",") for c in value.children)
    if value.type in ("string", "template_string"):
        return len(value.text) == 2
    return bool(template and value.type == "number" and re.fullmatch(rb"0(?:\.0+)?", value.text))


def literal_state(node, depth=0):
    """Static JavaScript truthiness and nullishness. Unknown values stay unknown."""
    node = _expression(node)
    if node is None or depth > 48:
        return None, None
    if node.type in ("array", "object"):
        return True, False
    if node.type in ("true", "false", "null"):
        return node.type == "true", node.type == "null"
    if node.type == "string":
        return (bool(node.text[1:-1]) if b"\\" not in node.text else None), False
    if node.type == "number":
        try:
            return bool(float(node.text)), False
        except ValueError:
            return None, False
    if node.type == "unary_expression":
        op = node.child_by_field_name("operator")
        if op and op.type == "!":
            truth, _ = literal_state(node.child_by_field_name("argument"), depth + 1)
            return (None if truth is None else not truth), False
        if op and op.type == "void":
            return False, True
    if node.type == "binary_expression":
        op = node.child_by_field_name("operator")
        if op and op.type in ("===", "!==", "==", "!="):
            lhs = _expression(node.child_by_field_name("left"))
            rhs = _expression(node.child_by_field_name("right"))
            if lhs and rhs and lhs.type == rhs.type == "number":
                try:
                    equal = float(lhs.text) == float(rhs.text)
                except ValueError:
                    return None, False
                return equal == op.type.startswith("="), False
            if lhs and rhs and {lhs.type, rhs.type} <= {"true", "false"}:
                return (lhs.type == rhs.type) == op.type.startswith("="), False
        if op and op.type in ("&&", "||", "??"):
            left = literal_state(node.child_by_field_name("left"), depth + 1)
            use_right = {"&&": left[0], "||": None if left[0] is None else not left[0], "??": left[1]}[op.type]
            if use_right is False:
                return left
            right = literal_state(node.child_by_field_name("right"), depth + 1)
            if use_right is True:
                return right
            if op.type == "&&" and right[0] is False:
                return False, None
            if op.type == "||" and right[0] is True:
                return True, False
    return None, None


def _nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.named_children))


# tree-sitter-typescript 0.21 将逆变、协变修饰符读作参数名。只修正声明中
# 实际报错的泛型参数列表。掩去修饰符后必须重新通过语法解析，保留原字节坐标。
_VARIANCE = re.compile(rb"(?:in(?:\s+out)?|out)(?=\s+(?!extends\b|in\b|out\b)[A-Za-z_$\x80-\xff])")
def _type_imports(raw, parser):
    """Probe literal import calls in type context, preserving every byte offset.

    Use the call node's boundaries even when the outer generic is an error
    node. Comments inside the call are trivia, not the end of the type.
    """
    matches = {}
    for node in _nodes(parser.parse(raw).root_node):
        if node.type != "import" or not node.parent or node.parent.type != "call_expression":
            continue
        call = node.parent
        args = call.child_by_field_name("arguments")
        if call.has_error or not args:
            continue
        values = [arg for arg in args.named_children if arg.type != "comment"]
        if not values or len(values) > 2 or (len(values) == 2 and values[1].type != "object"):
            continue
        literal = values[0]
        if literal.type == "string" or (literal.type == "template_string" and not any(
            c.type == "template_substitution" for c in literal.named_children
        )):
            matches[call.start_byte] = call.end_byte
    if not matches:
        return raw
    probe = bytearray(raw)
    for start, end in matches.items():
        probe[start:end] = re.sub(rb"[^\r\n]", b" ", raw[start:end])
        probe[start] = ord("T")
    root = parser.parse(bytes(probe)).root_node
    masked = bytearray(raw)
    stack = [(root, False)]
    while stack:
        node, typed = stack.pop()
        typed = typed or node.type in ("type_annotation", "type_arguments", "type_parameters", "type_alias_declaration")
        if typed and node.type in ("type_identifier", "identifier") and node.start_byte in matches:
            start = node.start_byte
            end = matches[start]
            masked[start:end] = probe[start:end]
        stack.extend((child, typed) for child in node.named_children)
    return bytes(masked)


def _ts_root(raw, parser):
    if b"import" in raw and (b"<" in raw or b":" in raw or b"type " in raw):
        raw = _type_imports(raw, parser)
    root = parser.parse(raw).root_node
    if not root.has_error:
        return root
    masked = bytearray(raw)
    for owner in _nodes(root):
        if not owner.has_error or owner.type not in {
            "interface_declaration", "type_alias_declaration", "class_declaration", "abstract_class_declaration",
        }:
            continue
        params = owner.child_by_field_name("type_parameters")
        if not params or not params.has_error:
            continue
        # Comments between a variance modifier and the name count as whitespace.
        for child in _nodes(params):
            if child.type == "comment":
                masked[child.start_byte:child.end_byte] = re.sub(rb"[^\r\n]", b" ", raw[child.start_byte:child.end_byte])
        for param in params.named_children:
            if param.type != "type_parameter":
                continue
            m = _VARIANCE.match(masked, param.start_byte, params.end_byte)
            if m:
                for i in range(m.start(), m.end()):
                    if masked[i] not in (10, 13):
                        masked[i] = 32
    return parser.parse(bytes(masked)).root_node if masked != raw else root


def typescript_tree(raw: bytes, path: str):
    return _ts_root(raw, _parser(str(path).lower().endswith((".tsx", ".jsx"))))


_DECLARATIONS = frozenset({
    "type_alias_declaration", "interface_declaration", "ambient_declaration", "function_signature",
    "abstract_method_signature", "method_signature", "property_signature", "index_signature",
})


def type_only(node):
    if node.type in _DECLARATIONS:
        return True
    if node.type == "export_statement":
        return any(c.type == "type" or c.type in _DECLARATIONS for c in node.children) or any(
            c.type == "export_clause" and all(type_only(s) for s in c.named_children if s.type != "comment")
            for c in node.named_children
        )
    return node.type == "export_specifier" and any(c.type == "type" for c in node.children)


def _ts_syntax(root):
    # JavaScript 可以使用私有字段、get/set 等语法，但不能出现 TS 专用的声明或标注。
    return next((n for n in _nodes(root) if n.type in _DECLARATIONS or n.type in {
        "type_annotation", "type_parameters", "as_expression", "satisfies_expression",
        "non_null_expression", "optional_parameter", "type_assertion", "accessibility_modifier",
        "enum_declaration", "abstract_class_declaration",
    } or (n.type == "call_expression" and n.child_by_field_name("type_arguments") is not None
          and n.child_by_field_name("arguments") is not None
          and not n.child_by_field_name("arguments").named_children)
       or (n.type in {"import_statement", "import_specifier", "export_statement", "export_specifier"}
          and any(c.type == "type" for c in n.children))), None)


class _ScriptBlocks(HTMLParser):
    """跟踪单文件组件块和模板标签。插值及 v-pre 中没有可执行的事件绑定。"""

    _VOID = frozenset(
        "area base br col embed hr img input link meta param source track wbr".split()
    )

    _NATIVE = _VOID | frozenset(
        "html body head title style main header footer nav aside article section address div span p a form "
        "button select option optgroup textarea label output fieldset legend table tbody thead tfoot tr th td "
        "caption colgroup details summary dialog ol ul li h1 h2 h3 h4 h5 h6 figure figcaption pre code strong "
        "em b i u small s iframe video audio picture canvas svg path math blockquote progress meter".split()
    )

    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.starts = [0] + [match.end() for match in re.finditer("\n", source)]
        self.models = []
        self._locals = {}
        self._no_children = set()
        self._loop_templates = set()
        self.blocks = []
        self.events = []
        self.conditions = []
        self.setup = False
        self._seen = set()
        self._tags = []
        self._conditions = {}
        self._inactive = set()
        self._lang = None
        self._interpolation = False
        self.block_line = None
        self.invalid_line = None
        self.invalid_event = None
        self.typescript = False
        self.script_lang = None
        self.mixed_languages = False

    def parse_starttag(self, i):
        # “{{ a<b }}” 中的 <b 并不是标签。只跳过 <，让文本处理器继续找 }}，
        # 否则 HTMLParser 会一路吞掉后面的真实闭合标签。
        return i + 1 if self._interpolation else super().parse_starttag(i)

    def parse_endtag(self, i):
        # A regex such as /</g inside an interpolation contains the bytes "</".
        return i + 1 if self._interpolation else super().parse_endtag(i)

    def handle_startendtag(self, tag, attrs):
        self._open(tag, attrs, True)

    def handle_starttag(self, tag, attrs):
        self._open(tag, attrs, False)

    def _scope(self, line, depth, variables, *, loop=False):
        # Validate bindings as parameters. Vue allows skipping the object key
        # in (value, , index), without changing the enclosing source offsets.
        params = variables.strip()
        if loop and params.startswith("(") and params.endswith(")"):
            params = params[1:-1].strip()
        if loop:
            params = re.sub(r"(^|,)\s*(?=,)", r"\1__omitted", params)
        tree = _parser().parse(("(" + params + ") => {}").encode()).root_node
        if tree.has_error or not params or (not self.typescript and _ts_syntax(tree)):
            self.invalid_line = self.invalid_line or line
            return
        arrow = next((n for n in _nodes(tree) if n.type == "arrow_function"), None)
        args = arrow.child_by_field_name("parameters") if arrow else None
        names = {n.text.decode() for n in _bound_names(args)}
        self._locals.setdefault(depth, set()).update(names)

    def _template_directives(self, tag, attrs, options, line):
        depth = len(self._tags)
        prev = self._conditions.pop(depth, None)
        following = "v-else" in options or "v-else-if" in options
        if following and prev is None:
            self.invalid_line = self.invalid_line or line
        condition = options.get("v-if", options.get("v-else-if")) or ""
        truth = None
        if "v-if" in options or "v-else-if" in options:
            root = _parser().parse(("(" + condition + ")").encode()).root_node
            truth, _ = literal_state(root)
            self._conditions[depth] = (following and prev is True) or truth is True
        native = tag in self._NATIVE and self.get_starttag_text().startswith("<" + tag)
        if depth in self._loop_templates and any(k in options for k in ("key", ":key", "v-bind:key")):
            self.invalid_line = self.invalid_line or line
        if "v-text" in options or "v-html" in options:
            self._no_children.add(depth + 1)
        empty_loop = False
        if "v-for" in options:
            loop = re.fullmatch(r"\s*(.+?)\s+(?:in|of)\s+(.+?)\s*", options["v-for"] or "", re.S)
            self.conditions.append((line, loop[2] if loop else ""))
            if loop:
                iterable = _parser().parse(("(" + loop[2] + ")").encode()).root_node
                empty_loop = empty_iteration(iterable, template=True)
                self._scope(line, depth + 1, loop[1], loop=True)
                if tag == "template":
                    self._loop_templates.add(depth + 1)
        for key, value in attrs:
            if key.startswith((":[", "v-bind:[", "@[", "v-on:[", "v-model:[", "v-slot:[", "#[")):
                match = re.fullmatch(r"[^\[]+\[(.+)\](?:\.[^.]+)*", key)
                self.conditions.append((line, match[1] if match else ""))
            if key.startswith(("v-slot", "#")):
                if native:
                    self.invalid_line = self.invalid_line or line
                if value:
                    self._scope(line, depth + 1, value)
            if key in ("v-if", "v-else-if", "v-show", "v-bind", "v-text", "v-html", "v-memo") or (
                    key.startswith((":", "v-bind:")) and value is not None):
                self.conditions.append((line, value or ""))
            elif key == "v-model" or key.startswith(("v-model.", "v-model:")):
                if native and (tag not in {"input", "select", "textarea"} or key.startswith("v-model:")
                               or (tag == "input" and options.get("type") == "file")):
                    self.invalid_line = self.invalid_line or line
                if any((value or "").strip() in names for names in self._locals.values()):
                    self.invalid_line = self.invalid_line or line
                self.models.append((line, value or ""))
        return empty_loop or (following and prev is True) or truth is False

    def _open(self, tag, attrs, empty):
        if self._interpolation:
            return
        line = self.getpos()[0]
        options = dict(attrs)
        if len(options) != len(attrs) and (not self._tags or self._tags[0][0] == "template"):
            # HTMLParser lowercases keys. Vue preserves case for SFC props and events.
            raw_keys = re.findall(r"""([^\s"'<>/=]+)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>]+))?""",
                                  self.get_starttag_text())[1:]
            if len(raw_keys) != len(attrs) or len(set(raw_keys)) != len(raw_keys):
                self.invalid_line = self.invalid_line or line
        if not self._tags:
            if tag in ("template", "script"):
                key = (tag, tag == "script" and "setup" in options)
                if key in self._seen or (key == ("script", True) and "src" in options):
                    self.invalid_line = self.invalid_line or line
                self._seen.add(key)
            if empty:
                return
            self.block_line = line
            if tag == "script" and "src" not in options:
                self.setup = "setup" in options
                self._lang = (options.get("lang") or "js").lower()
                if self.script_lang and self._lang != self.script_lang:
                    self.invalid_line = self.invalid_line or line
                    self.mixed_languages = True
                self.script_lang = self._lang
                self.typescript |= self._lang in ("ts", "tsx", "typescript")
        elif self._tags[0][0] != "template":
            return
        pre = "v-pre" in options or bool(self._tags and self._tags[-1][2])
        if len(self._tags) in self._no_children:
            self.invalid_line = self.invalid_line or line
        inactive = bool(self._inactive)
        if self._tags and pre:
            self._conditions.pop(len(self._tags), None)
        if self._tags and not pre:
            inactive = self._template_directives(tag, attrs, options, line) or inactive
            handlers = [(key, value) for key, value in attrs if key == "v-on" or key.startswith(("@", "v-on:"))]
            if handlers:
                # Static conditions suppress execution, not template syntax checks.
                self.events.append((*self.getpos(), self.get_starttag_text(), handlers, inactive))
        # HTMLParser 将标签名转为小写，Vue 的 <Input> 组件不能当作 <input>。
        is_void = tag in self._VOID and self.get_starttag_text()[1:1 + len(tag)] == tag
        if not empty and (not self._tags or not is_void):
            self._tags.append((tag, line, pre))
            if inactive:
                self._inactive.add(len(self._tags))
            if (self._tags[0][0] == "template" and tag in ("textarea", "title")
                    and self.get_starttag_text()[1:1 + len(tag)] == tag):
                self.set_cdata_mode(tag)
        else:
            self._close_scope(len(self._tags) + 1)

    def _close_scope(self, depth):
        self._locals.pop(depth, None)
        self._no_children.discard(depth)
        self._loop_templates.discard(depth)

    def handle_endtag(self, tag):
        if self._interpolation:
            return
        if not self._tags:
            if tag in ("template", "script", "style"):
                self.invalid_line = self.invalid_line or self.getpos()[0]
            return
        if self._tags[-1][0] != tag:
            if self._tags[0][0] == "template":
                self.invalid_line = self.invalid_line or self._tags[-1][1]
            return
        self._conditions.pop(len(self._tags), None)
        self._inactive.discard(len(self._tags))
        self._close_scope(len(self._tags))
        self._tags.pop()
        if not self._tags:
            self._lang = self.block_line = None

    def handle_data(self, data):
        if not self._tags:
            # 引号不完整的起始标签可能被 HTMLParser 当作文本。
            if data.lstrip().startswith("<"):
                self.invalid_line = self.invalid_line or self.getpos()[0]
        elif self._tags[0][0] == "template" and not self._tags[-1][2]:
            if data.strip():
                if len(self._tags) in self._no_children:
                    self.invalid_line = self.invalid_line or self.getpos()[0]
                self._conditions.pop(len(self._tags), None)
            pos = 0
            while (at := data.find("}}" if self._interpolation else "{{", pos)) >= 0:
                if not self._interpolation:
                    # HTMLParser may split an interpolation at '<' or an entity.
                    # Read it from the original component so columns stay intact.
                    line, col = self.getpos()
                    start = self.starts[line - 1] + col + at + 2
                    end = self.source.find("}}", start)
                    self.conditions.append((line + data.count("\n", 0, at),
                                            unescape(self.source[start:end]) if end >= 0 else ""))
                self._interpolation = not self._interpolation
                pos = at + 2
        elif self._lang in ("ts", "js", "tsx", "jsx", "typescript", "javascript"):
            self.blocks.append((self._lang, *self.getpos(), data, self.setup))


def _read_vue(code: str) -> _ScriptBlocks:
    reader = _ScriptBlocks(normalize_newlines(code))
    reader.feed(reader.source)
    reader.close()
    if reader.mixed_languages:
        reader.events.clear()
        reader.blocks.clear()
    if reader.events or reader.conditions or reader.models:
        parser = _parser()
        for line, value in reader.models:
            root = parser.parse(("(" + value + ")").encode()).root_node
            expr = root
            while expr.type in ("program", "expression_statement", "parenthesized_expression",
                                "as_expression", "non_null_expression") and expr.named_child_count:
                expr = expr.named_children[0]
            if (root.has_error or expr.type not in ("identifier", "member_expression", "subscript_expression")
                    or (not reader.typescript and _ts_syntax(root))
                    or any(n.type == "optional_chain" for n in _nodes(expr))):
                reader.invalid_line = reader.invalid_line or line
                break
        for line, value in reader.conditions:
            root = parser.parse(("(" + value + ")").encode()).root_node
            if not value.strip() or root.has_error or (not reader.typescript and _ts_syntax(root)):
                reader.invalid_line = reader.invalid_line or line
                break
        events = []
        for line, col, tag, handlers, inactive in reader.events:
            for key, value in handlers:
                if not value and "." in key:  # @click.stop 等可仅有修饰符
                    continue
                # Vue wraps single handlers as expressions, multiple statements as a body.
                value = value or ""
                expression = value if ";" in value else "(" + value + ")"
                root = parser.parse(expression.encode()).root_node
                if not value.strip() or not root.named_children or root.has_error or (not reader.typescript and _ts_syntax(root)):
                    offset = tag.lower().find(key)
                    reader.invalid_event = reader.invalid_event or line + tag[:max(0, offset)].count("\n")
                    break
            else:
                if not inactive:
                    events.append((line, col, tag))
        reader.events = events
    if reader.invalid_line or reader.invalid_event or reader.block_line is not None:
        reader.events.clear()
    return reader


# Consume every attribute in order, including non-event values whose contents
# can look like directives. Work in bytes to retain the indexed UTF-8 offsets.
_ATTRIBUTE = re.compile(rb"""([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>]+)))?""")


def event_attributes(tag):
    for attr in _ATTRIBUTE.finditer(tag):
        key = attr[1].lower()
        if key != b"v-on" and not key.startswith((b"@", b"v-on:")):
            continue
        value = attr.lastindex
        if value and value > 1:
            yield attr.start(), attr.start(value), attr.end(value)


def vue_runtime_ranges(code, starts):
    """Character intervals for executable SFC script blocks and event handlers."""
    scripts, events = vue_runtime(code)
    for line, col, script, _ in scripts:
        pos = starts[line - 1] + col
        yield pos, pos + len(script.decode())
    for line, col, tag in events:
        pos = starts[line - 1] + col
        raw = tag.encode()
        for attr, _, end in event_attributes(raw):
            yield pos + len(raw[:attr].decode()), pos + len(raw[:end].decode())


def vue_runtime(code: str):
    """Use the same component validity boundary for script and event evidence."""
    reader = _read_vue(code)
    if reader.invalid_line or reader.invalid_event or reader.block_line is not None:
        return (), ()
    try:
        scripts = list(_script_trees(reader, validate_js=True))
    except SyntaxError:
        return (), ()
    if any(root.has_error for _, _, _, root in scripts):
        return (), ()
    return scripts, reader.events


def iter_vue_scripts(code: str):
    """返回内嵌脚本的原文件起始行、字符列、UTF-8 字节串和语法树根节点。"""
    yield from vue_runtime(code)[0]


def vue_event_tags(code: str):
    """返回事件标签的起始行（从 1 起）、字符列（从 0 起）和标签原文。"""
    yield from vue_runtime(code)[1]


def _bound_names(node):
    """Only local bindings, never property keys, defaults or imported aliases."""
    if node is None:
        return
    if node.type in ("identifier", "type_identifier", "shorthand_property_identifier_pattern"):
        yield node
    elif node.type == "pair_pattern":
        yield from _bound_names(node.child_by_field_name("value"))
    elif node.type in ("assignment_pattern", "object_assignment_pattern"):
        yield from _bound_names(node.child_by_field_name("left"))
    elif node.type == "import_specifier":
        if not any(c.type == "type" for c in node.children):
            yield from _bound_names(node.child_by_field_name("alias") or node.child_by_field_name("name"))
    elif node.type in ("required_parameter", "optional_parameter"):
        yield from _bound_names(node.child_by_field_name("pattern"))
    elif node.type in ("object_pattern", "array_pattern", "rest_pattern", "import_clause", "formal_parameters",
                       "named_imports", "namespace_import"):
        for child in node.named_children:
            yield from _bound_names(child)


def _invalid_declaration(root, setup):
    bindings = {}
    if root.type == "statement_block" and root.parent:
        owner = root.parent
        params = owner.child_by_field_name("parameters") or owner.child_by_field_name("parameter")
        if params and owner.child_by_field_name("body") == root:
            for name in _bound_names(params):
                if name.text in bindings:
                    return name
                bindings[name.text] = "variable_declaration"  # var may redeclare a parameter
    macros = set()
    default_export = False
    for statement in root.named_children:
        if statement.type == "export_statement":
            if type_only(statement):
                continue
            if setup:
                return statement
            if any(child.type == "default" for child in statement.children):
                if default_export:
                    return statement
                default_export = True
            statement = statement.child_by_field_name("declaration")
            if statement is None:
                continue
        values = []
        if statement.type in ("lexical_declaration", "variable_declaration"):
            variables = [n for n in statement.named_children if n.type == "variable_declarator"]
            if statement.children[0].type == "const":
                for variable in variables:
                    if variable.child_by_field_name("value") is None:
                        return variable
            names = [n.child_by_field_name("name") for n in variables]
            values = [n.child_by_field_name("value") for n in variables]
        elif statement.type in ("function_declaration", "class_declaration", "generator_function_declaration"):
            names = [statement.child_by_field_name("name")]
        elif statement.type == "import_statement" and not any(c.type == "type" for c in statement.children):
            names = [c for c in statement.named_children if c.type == "import_clause"]
        elif statement.type == "expression_statement":
            values = statement.named_children
            names = []
        else:
            continue
        for pattern in names:
            for name in _bound_names(pattern):
                old = bindings.get(name.text)
                if old and not old == statement.type == "variable_declaration":
                    return name
                bindings[name.text] = statement.type
        if setup:
            for value in values:
                while value and value.type in ("parenthesized_expression", "as_expression",
                                                "satisfies_expression", "non_null_expression"):
                    value = next((c for c in value.named_children if c.type != "comment"), None)
                if not value or value.type != "call_expression":
                    continue
                fn = value.child_by_field_name("function")
                if fn and fn.text == b"withDefaults":
                    args = value.child_by_field_name("arguments")
                    first = next((c for c in args.named_children if c.type != "comment"), None) if args else None
                    while first and first.type in ("parenthesized_expression", "as_expression"):
                        first = next((c for c in first.named_children if c.type != "comment"), None)
                    value = first
                    fn = first.child_by_field_name("function") if first else None
                    if not fn or fn.text != b"defineProps" or not first.child_by_field_name("type_arguments"):
                        return statement
                if fn and fn.text in (b"defineProps", b"defineEmits", b"defineExpose", b"defineOptions",
                                      b"defineSlots", b"defineModel"):
                    args = value.child_by_field_name("arguments")
                    actual = [c for c in args.named_children if c.type != "comment"] if args else []
                    if (fn.text in (b"defineProps", b"defineEmits") and actual
                            and value.child_by_field_name("type_arguments")):
                        return fn
                    key = fn.text
                    if key == b"defineSlots" and actual:
                        return fn
                    if key == b"defineOptions" and actual and actual[0].type == "object":
                        for item in actual[0].named_children:
                            prop = item.child_by_field_name("key") or item
                            if prop.text.strip(b"'\"") in (b"props", b"emits", b"expose", b"slots"):
                                return prop
                    if key == b"defineModel":
                        literal = actual[0] if actual else None
                        static = literal and (literal.type == "string" or (
                            literal.type == "template_string" and not any(
                                c.type == "template_substitution" for c in literal.named_children)))
                        name = literal.text[1:-1] if static else b"modelValue"
                        key = key, name
                    if key in macros:
                        return fn
                    macros.add(key)


def _prop_names(call):
    types = call.child_by_field_name("type_arguments")
    args = types or call.child_by_field_name("arguments")
    obj = next((n for n in args.named_children if n.type != "comment"), None) if args else None
    if obj and obj.type in ("object", "object_type", "array"):
        for item in obj.named_children:
            key = item.child_by_field_name("key") or item.child_by_field_name("name") or item
            if key.type in ("string", "property_identifier", "shorthand_property_identifier"):
                yield key.text.strip(b"'\"")


def _setup_error(root, models):
    """Check direct prop assignments and local variables captured by hoisted options."""
    local, runtime, props = set(), set(), set()
    options = []
    for statement in root.named_children:
        if statement.type in ("function_declaration", "class_declaration", "generator_function_declaration"):
            name = statement.child_by_field_name("name")
            if name:
                local.add(name.text)
                runtime.add(name.text)
            continue
        if statement.type not in ("lexical_declaration", "variable_declaration", "expression_statement"):
            continue
        for child in statement.named_children:
            value = _expression(child.child_by_field_name("value") if child.type == "variable_declarator" else child)
            names = {n.text for n in _bound_names(child.child_by_field_name("name"))}
            local.update(names)
            if statement.children[0].type != "const" or not value or value.type in (
                "call_expression", "new_expression", "await_expression", "arrow_function", "function_expression",
                "object", "array", "member_expression", "subscript_expression",
            ):
                runtime.update(names)
            if not value or value.type != "call_expression":
                continue
            fn = value.child_by_field_name("function")
            args = value.child_by_field_name("arguments")
            if fn and fn.text == b"withDefaults" and args:
                actual = [n for n in args.named_children if n.type != "comment"]
                options.extend(actual[1:])
                value = _expression(actual[0]) if actual else None
                fn = value.child_by_field_name("function") if value else None
                args = value.child_by_field_name("arguments") if value else None
            if fn and fn.text == b"defineProps":
                props.update(_prop_names(value))
                if args:
                    options.append(args)
                pattern = child.child_by_field_name("name")
                if pattern and pattern.type == "object_pattern":
                    props.update(names)
                    local.difference_update(names)
    for line, model in models:
        if model.strip().encode() in props - local:
            return line, "v-model 不能直接绑定只读 prop"
    if runtime:
        for option in options:
            for ref in _nodes(option):
                if ref.type not in ("identifier", "shorthand_property_identifier") or ref.text not in runtime:
                    continue
                # A parameter of a local default factory can shadow a setup binding.
                parent = ref.parent
                while parent and parent != option:
                    params = parent.child_by_field_name("parameters") or parent.child_by_field_name("parameter")
                    if params and any(n.text == ref.text for n in _bound_names(params)):
                        break
                    parent = parent.parent
                else:
                    return None, ref
    return None


def _script_trees(reader, *, validate_js=False):
    imports = {}
    scripts = []
    for lang, line, column, script, setup in reader.blocks:
        raw = script.encode("utf-8")
        parser = _parser(lang in ("tsx", "jsx"))
        if lang in ("js", "javascript", "jsx"):
            root = parser.parse(raw).root_node
            extra = _ts_syntax(root)
            if extra:
                # 旧快照可能来自宽松的解析器。读取证据时跳过无效块，索引新代码时报告错误。
                if not validate_js:
                    continue
                number = line + extra.start_point[0]
                raise SyntaxError("JavaScript 脚本含 TypeScript 语法，请检查 lang",
                                  ("<vue>", number, None, None))
        else:
            root = _ts_root(raw, parser)
        bad = _invalid_declaration(root, setup)
        if not bad:
            for block in _nodes(root):
                if block.type == "return_statement":
                    parent = block.parent
                    while parent and parent.type not in ("arrow_function", "function_declaration",
                            "function_expression", "method_definition", "generator_function", "generator_function_declaration"):
                        parent = parent.parent
                    if not parent:
                        bad = block
                        break
                if block.type == "statement_block":
                    bad = _invalid_declaration(block, False)
                    if bad:
                        break
        if bad:
            if not validate_js:
                continue
            raise SyntaxError("Vue 脚本含无效导出或重复声明", ("<vue>", line + bad.start_point[0], None, None))
        for statement in root.named_children:
            if statement.type != "import_statement":
                continue
            source = statement.child_by_field_name("source")
            if not source:
                continue
            for clause in statement.named_children:
                if clause.type != "import_clause":
                    continue
                for local in _bound_names(clause):
                    parent = local.parent
                    original = parent.child_by_field_name("name")
                    name = original.text if original else b"*" if parent.type == "namespace_import" else b"default"
                    identity = source.text[1:-1], name
                    if imports.setdefault(local.text, identity) != identity:
                        if not validate_js:
                            return
                        raise SyntaxError("两个脚本的导入名称冲突", ("<vue>", line + local.start_point[0], None, None))
        if setup:
            error = _setup_error(root, reader.models)
            if error:
                if not validate_js:
                    return
                number, reason = error
                if number is None:
                    number = line + reason.start_point[0]
                    reason = "defineProps 默认值不能引用 setup 运行时变量"
                raise SyntaxError(reason, ("<vue>", number, None, None))
        scripts.append((line, column, raw, root))
    yield from scripts


def typescript_context_ranges(code: str, path: str):
    """按物理行号提供独立 TS 或 TSX 文件的顶层运行逻辑。"""
    root = typescript_tree(normalize_newlines(code).encode(), path)
    for node in root.named_children:
        if node.type not in ("comment", "import_statement", "empty_statement") and not node.has_error and not type_only(node):
            yield "statement", 1 + node.start_point[0], 1 + node.end_point[0]


def vue_context_ranges(code: str):
    """按原文件行号保留多行事件绑定及完整顶层语句，不把模板误当作脚本。"""
    reader = _read_vue(code)
    for start, _, tag in reader.events:
        yield "event", start, start + tag.count("\n")
    for line, _, _, root in _script_trees(reader):
        for node in root.named_children:
            if node.type != "comment" and not node.has_error and not type_only(node):
                yield "statement", line + node.start_point[0], line + node.end_point[0]


def _functions(trees, language):
    """Use the physical definition as the tie breaker for block-local names."""
    rows = list(_walk_functions(trees, language))
    counts = Counter((s.qualified_name, s.start_line, s.end_line) for s, *_ in rows)
    for symbol, raw, column, first, last in rows:
        if counts[symbol.qualified_name, symbol.start_line, symbol.end_line] > 1:
            row, byte = last.start_point
            col = (0 if row else column) + len(raw[last.start_byte - byte:last.start_byte].decode())
            prefix = f"[L{symbol.start_line}C{col + 1}]."
            symbol.qualified_name = prefix + symbol.qualified_name[:255 - len(prefix)]
        yield symbol, raw, column, first, last


def _walk_functions(trees, language):
    """以语法树节点为边界遍历具名函数，包括外层函数里的局部函数。"""
    for line, column, raw, root in trees:
        if root.has_error:
            node = root
            while not (node.is_error or node.is_missing):
                child = next((n for n in node.children if n.has_error), None)
                if child is None:
                    break
                node = child
            number = line + node.start_point[0]
            raise SyntaxError(f"{language} 脚本第 {number} 行语法错误",
                              (f"<{language.lower()}>", number, None, None))
        stack = [(root, "", None)]
        while stack:
            node, parent_name, prefix = stack.pop()
            target = node
            name = None
            if node.type in ("function_declaration", "generator_function_declaration", "method_definition"):
                name = node.child_by_field_name("name")
            elif node.type in ("variable_declarator", "pair", "public_field_definition"):
                value = node.child_by_field_name("value")
                while value and value.type in ("parenthesized_expression", "as_expression",
                                               "satisfies_expression", "non_null_expression"):
                    value = next((c for c in value.named_children if c.type != "comment"), None)
                if value and value.type in ("arrow_function", "function_expression", "generator_function"):
                    target = value
                    name = node.child_by_field_name("key" if node.type == "pair" else "name")
                elif value and value.type in ("object", "class", "new_expression", "call_expression", "array"):
                    # 有变量名的对象为其成员提供作用域。Vue 默认导出的匿名
                    # { methods: { save() {} } } 则仍使用组件方法名 save。
                    owner = node.child_by_field_name("key" if node.type == "pair" else "name")
                    if owner and owner.type in ("identifier", "property_identifier", "private_property_identifier", "string"):
                        label = raw[owner.start_byte:owner.end_byte].decode()
                        if owner.type == "string":
                            label = label[1:-1] if label[1:-1].isidentifier() else label
                        if parent_name or node.type != "pair" or label not in {"methods", "computed", "watch"}:
                            parent_name = f"{parent_name}.{label}" if parent_name else label
            body = target.child_by_field_name("body") if name else None
            if name and body and name.type in ("identifier", "property_identifier", "private_property_identifier", "string"):
                label = raw[name.start_byte:name.end_byte].decode()
                if name.type == "string" and label[1:-1].isidentifier():
                    label = label[1:-1]
                qualified = f"{parent_name}.{label}" if parent_name else label
                if node.type in ("method_definition", "public_field_definition") and any(
                    c.type == "static" for c in node.children
                ):
                    qualified += ".static"
                if node.type == "method_definition":
                    accessor = next((c.type for c in node.children if c.type in ("get", "set")), None)
                    if accessor:
                        qualified += "." + accessor
                if len(qualified) <= 255:
                    symbol = SymbolInfo(
                        name=label, qualified_name=qualified,
                        kind="method" if node.type in ("method_definition", "pair", "public_field_definition")
                        else "function",
                        start_line=line + node.start_point[0], end_line=line + node.end_point[0],
                        signature=raw[node.start_byte:body.start_byte].decode().strip(),
                    )
                    first = prefix if prefix and prefix.start_point[0] == node.start_point[0] else node
                    yield symbol, raw, column, first, node
                    parent_name = qualified
            elif node.type in ("class_declaration", "abstract_class_declaration"):
                cls = node.child_by_field_name("name")
                if cls:
                    parent_name = ".".join(filter(None, (parent_name, raw[cls.start_byte:cls.end_byte].decode())))
            # 只允许声明本身携带相同行的 export/const 前缀，不带入其他声明。
            children = node.named_children
            if node.type == "array":
                # Anonymous comma tokens include holes. After a spread, use a
                # source position rather than claiming a runtime array index.
                index = 0
                dynamic = False
                entries = []
                for child in node.children:
                    if child.type == ",":
                        index += 1
                    elif child.is_named and child.type != "comment":
                        dynamic |= child.type == "spread_element"
                        slot = f"item{index}" if dynamic else str(index)
                        entries.append((child, f"{parent_name}[{slot}]", None))
                stack.extend(reversed(entries))
                continue
            if node.type == "arguments":
                args = [child for child in children if child.type != "comment"]
                if sum(c.type in ("object", "class", "array") for c in args) > 1:
                    for i, child in reversed(list(enumerate(args))):
                        stack.append((child, f"{parent_name}[arg{i}]", None))
                    continue
            if node.type in ("export_statement", "lexical_declaration", "variable_declaration"):
                children = [c for c in children if c.type != "comment"]
                if len(children) == 1:
                    stack.append((children[0], parent_name, prefix or node))
                    continue
            stack.extend((child, parent_name, None) for child in reversed(children))


def _vue_functions(code):
    reader = _read_vue(code)
    if reader.invalid_event is not None:
        raise SyntaxError("Vue 事件处理表达式无效", ("<vue>", reader.invalid_event, None, None))
    if reader.invalid_line is not None:
        raise SyntaxError("Vue 组件标签不完整或重复", ("<vue>", reader.invalid_line, None, None))
    if reader.block_line is not None:
        raise SyntaxError(f"Vue 组件缺少 </{reader._tags[0][0]}>", ("<vue>", reader.block_line, None, None))
    return _functions(_script_trees(reader, validate_js=True), "Vue")


def _ts_functions(code, path):
    raw = normalize_newlines(code).encode()
    return _functions([(1, 0, raw, typescript_tree(raw, path))], "TypeScript")


def parse_typescript(code: str, path: str) -> list[SymbolInfo]:
    """提取独立脚本的函数，行号相对于原文件。"""
    return [symbol for symbol, *_ in _ts_functions(code, path)]


def function_column_map(code: str, path: str, *, include_short_names: bool = False):
    """一次解析得到每个函数在首尾行的字符列。右端不含，歧义位置标为 None。"""
    def char_col(raw, byte_offset, point, column):
        return (column if point[0] == 0 else 0) + len(raw[byte_offset - point[1]:byte_offset].decode())

    result = {}
    try:
        functions = _vue_functions(code) if str(path).lower().endswith(".vue") else _ts_functions(code, path)
        for symbol, raw, column, first, last in functions:
            bounds = (char_col(raw, first.start_byte, first.start_point, column),
                      char_col(raw, last.end_byte, last.end_point, column))
            names = {symbol.qualified_name}
            if include_short_names:
                names.add(symbol.name)
            for name in names:
                key = name, symbol.start_line, symbol.end_line
                result[key] = None if key in result else bounds
    except SyntaxError:
        return {}
    return result


def function_columns(code: str, path: str, name: str, start_line: int, end_line: int):
    """支持限定名及可唯一识别的短名。"""
    columns = function_column_map(code, path, include_short_names=True)
    return columns.get((name, start_line, end_line))


def parse_vue(code: str) -> list[SymbolInfo]:
    """提取具名函数、箭头函数和对象方法，不执行用户脚本或解析外部引用。"""
    return [symbol for symbol, *_ in _vue_functions(code)]
