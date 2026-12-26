"""Vue SFC 经真实 ZIP、索引和版本化源码读取后的行号约定。"""
import pytest

from app.agents.context_builder import build_code_context
from app.models.code_chunk import CodeChunk
from app.models.project import Project
from app.models.source_file import SourceFile
from app.models.symbol import Symbol
from app.models.upload import Upload
from app.parsing.vue_parser import parse_vue
from test_final_index_contract import create, inventory_snapshot, overwrite, run_task


def test_vue_script_blocks_preserve_positions_and_skip_non_code():
    code = """<!-- <script>function commented() {}</script> -->
<template><template #default><script>function nested() {}</script></template></template>
<script lang="ts">
export default { methods: { save() { return 1 }, cancel: () => false } }
</script>
<script setup
        lang="ts">
const text = "function notReal() {}"
// function commentedOut() {}
async function submit(user: string) {
  return user
}
const reset = (id: number) => id + 1
</script>
<style>/* function css() {} */</style>"""
    assert [(s.name, s.kind, s.start_line, s.end_line) for s in parse_vue(code)] == [
        ("save", "method", 4, 4), ("cancel", "method", 4, 4),
        ("submit", "function", 10, 12), ("reset", "function", 13, 13),
    ]
    assert not parse_vue('<script src="./main.js">function external() {}</script>')
    assert not parse_vue('<template><button @click="save()">保存</button></template>')
    assert not parse_vue('<script lang="coffee">function nope() {}</script>')


def test_vue_only_upload_parse_sync_and_source(client, auth_header, test_database):
    path = "src/Order.vue"
    code = (
        '<template><p>金额</p></template>\r\n<script setup lang="ts">\r\n'
        'async function price(qty: number) {\r\n  return qty * 12\r\n}\r\n</script>\r\n'
    )
    project, upload = create(client, auth_header, {path: code})
    result = run_task(client, auth_header, project)
    assert result["status"] == "success", result
    assert result["result_json"]["python_files"] == 0
    assert result["result_json"]["vue_files"] == 1
    assert result["result_json"]["symbols"] == 1
    assert result["result_json"]["dependencies"] == 0
    with test_database["session_factory"]() as db:
        assert db.get(Upload, upload).accepted_source_files == 1
        source = db.query(SourceFile).filter_by(project_id=project).one()
        assert (source.relative_path, source.language, source.parse_status) == (path, "vue", "parsed")
        module = db.query(CodeChunk).filter_by(file_id=source.id, chunk_type="module").one()
        assert module.content == "\n".join(code.splitlines())

    base = f"/api/projects/{project}"
    def functions():
        return client.get(f"{base}/functions", headers=auth_header).json()["data"]

    [function] = functions()
    assert (function["file_path"], function["name"], function["start_line"], function["end_line"]) == (
        path, "price", 3, 5,
    )
    params = {"file_path": path, "index_version": function["source_revision"], "start_line": 3, "end_line": 5}
    fragment = client.get(f"{base}/source", params=params, headers=auth_header).json()["data"]
    assert fragment["code"] == "\n".join(code.splitlines()[2:5])
    assert run_task(client, auth_header, project)["result_json"]["unchanged"] is True
    assert run_task(client, auth_header, project, "sync")["result_json"]["unchanged"] == 1
    assert functions() == [function]

    overwrite(test_database, upload, {path: "\n" + code.replace("price", "total")})
    synced = run_task(client, auth_header, project, "sync")
    assert synced["status"] == "success" and synced["result_json"]["modified"] == [path]
    [updated] = functions()
    assert (updated["name"], updated["start_line"], updated["end_line"]) == ("total", 4, 6)
    assert updated["source_revision"] != function["source_revision"]
    assert client.get(f"{base}/source", params=params, headers=auth_header).json()["data"] == fragment


@pytest.mark.parametrize("operation", ["parse", "sync"])
@pytest.mark.parametrize("valid,broken,line", [
    ("pay()", "pay(", 4),
    ('lang="ts"', 'lang="ts', 2),
    ("</template>", "", 1),
])
def test_vue_script_syntax_error_preserves_index(client, auth_header, test_database, operation, valid, broken, line):
    path = "src/Payment.vue"
    code = '<template><b>付款</b></template>\n<script setup\n lang="ts">\nfunction pay() { return true }\n</script>'
    project, upload = create(client, auth_header, {path: code})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        before = inventory_snapshot(db, project)
        version = db.get(Project, project).last_index_version
    overwrite(test_database, upload, {path: code.replace(valid, broken)})
    result = run_task(client, auth_header, project, operation)
    assert result["status"] == "failed"
    assert result["result_json"]["retained_old_index"] is True
    [failure] = result["result_json"]["diagnostics"]
    assert (failure["relative_path"], failure["stage"], failure["line"]) == (path, "syntax", line)
    with test_database["session_factory"]() as db:
        assert inventory_snapshot(db, project) == before
        assert db.get(Project, project).last_index_version == version


def test_vue_script_missing_tag_and_missing_token_are_syntax_errors():
    with pytest.raises(SyntaxError):
        parse_vue("<script setup>function pay() {}")
    with pytest.raises(SyntaxError):
        parse_vue("<script>function pay() { return true </script>")


def test_vue_context_includes_template_and_top_level_code(client, auth_header, test_database):
    code = """<template>
  <!-- <button @click="fake">不应引用</button> -->
  <button
    @click.prevent="pay">付款</button>
  <form v-on:submit="pay" />
</template>
<script setup lang="ts">
function pay() { return true }
onMounted(() => {
  pay()
})
watch(active, pay)
</script>
<style>.button { color: red }</style>"""
    project, _ = create(client, auth_header, {"Payment.vue": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        refs = {}
        text = build_code_context(
            db.query(SourceFile).filter_by(project_id=project).all(),
            db.query(Symbol).filter_by(project_id=project).all(),
            db.query(CodeChunk).filter_by(project_id=project).all(),
            "pay", 1000, references=refs,
        )
        assert len(text) <= 1000 and "fake" not in text and "color: red" not in text
        seen = []
        for ref, part in refs.items():
            assert f"[{ref}]" in text
            end = part.start + len(part.lines) - 1
            assert part.lines == tuple(code.splitlines()[part.start - 1:end])
            seen.extend(range(part.start, end + 1))
        assert sorted(seen) == [3, 4, 5, 8, 9, 10, 11, 12]


def test_vue_outer_tags_accept_valid_templates_and_reject_truncated_blocks():
    assert not parse_vue('<template><input disabled><template #item><MyItem /></template></template>')
    assert not parse_vue('<template><Input>{{a<b ? a : b}}</Input></template>')
    assert not parse_vue('<template src="./part.html" /><script src="./main.ts" /><style scoped />')
    with pytest.raises(SyntaxError):
        parse_vue('<script lang="ts>function pay() {}')
    with pytest.raises(SyntaxError):
        parse_vue('<template></template></template>')


@pytest.mark.parametrize("broken", [
    '<script setup>function fake() {}</script>\n<script setup>function next() {}</script>',
    '<template>\n  <div><span></div>\n</template>\n<script setup>function fake() {}</script>',
    '<template></template>\n<template></template>',
])
def test_invalid_vue_blocks_retain_last_good_index(client, auth_header, test_database, broken):
    path = "src/Pay.vue"
    project, upload = create(client, auth_header, {path: "<script setup>function pay() {}</script>"})
    assert run_task(client, auth_header, project)["status"] == "success"
    with test_database["session_factory"]() as db:
        before = inventory_snapshot(db, project)
        version = db.get(Project, project).last_index_version
    overwrite(test_database, upload, {path: broken})
    result = run_task(client, auth_header, project, "sync")
    assert result["status"] == "failed"
    assert result["result_json"]["retained_old_index"] is True
    [failure] = result["result_json"]["diagnostics"]
    assert (failure["relative_path"], failure["stage"], failure["line"]) == (path, "syntax", 2)
    with test_database["session_factory"]() as db:
        assert inventory_snapshot(db, project) == before
        assert db.get(Project, project).last_index_version == version


def test_vue_interpolation_and_pre_are_not_template_events():
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.parsing.vue_parser import vue_context_ranges, vue_event_tags
    from types import SimpleNamespace

    code = """<template>
  {{ a < b ? "<template>" : "ok" }}
  {{ `<button @click="cancelOrder()">` }}
  {{ "<script>" }}
  <div v-pre><button @click="cancelOrder()">Demo</button></div>
  <button v-pre @click="cancelOrder()">Demo</button>
  <input v-model="form.name" @change="saveOrder()">
</template>
<script setup>function saveOrder() {}</script>"""
    assert [(s.name, s.start_line) for s in parse_vue(code)] == [("saveOrder", 9)]
    assert [line for line, _, _ in vue_event_tags(code)] == [7]
    assert [(a, b) for kind, a, b in vue_context_ranges(code) if kind == "event"] == [(7, 7)]
    fragment = SimpleNamespace(start=1, lines=code.splitlines())
    visible = executable_lines("vue", code)
    assert matching_offsets(fragment, "cancelOrder()", visible) == []
    assert matching_offsets(fragment, '@change="saveOrder()"', visible) == [6]


@pytest.mark.parametrize("path", ["src/Pay.vue", "src/Pay.ts"])
def test_local_function_scopes_and_unicode_columns(path):
    from app.parsing.vue_parser import function_columns, parse_typescript

    code = ('const txt = "订单"; function outer() { const run = (async () => submit()); run() }\r\n'
            'function next() { function run() {\r\n  submit("你好")\r\n} run() }')
    if path.endswith(".vue"):
        code = '<script setup lang="ts">' + code + '</script>'
        symbols = parse_vue(code)
    else:
        symbols = parse_typescript(code, path)
    assert [(s.qualified_name, s.start_line, s.end_line) for s in symbols] == [
        ("outer", 1, 1), ("outer.run", 1, 1), ("next", 2, 4), ("next.run", 2, 4),
    ]
    first, last = function_columns(code, path, "outer.run", 1, 1)
    assert code.splitlines()[0][first:last] == "const run = (async () => submit())"
    first, last = function_columns(code, path, "run", 2, 4)
    assert code.splitlines()[1][first:] == "function run() {"
    assert code.splitlines()[3][:last] == "}"
    assert function_columns(code, path, "missing", 1, 1) is None


def test_typescript_named_methods_and_ambiguous_ranges():
    from app.parsing.vue_parser import function_columns, parse_typescript

    code = 'class Pay { send() {} } class Refund { send() {} }'
    assert [s.qualified_name for s in parse_typescript(code, "api.ts")] == ["Pay.send", "Refund.send"]
    assert function_columns(code, "api.ts", "send", 1, 1) is None
    first, last = function_columns(code, "api.ts", "Refund.send", 1, 1)
    assert code[first:last] == "send() {}" and first == code.rindex("send")
    with pytest.raises(SyntaxError):
        parse_typescript("export function broken(", "api.ts")
    assert function_columns("export function broken(", "api.ts", "broken", 1, 1) is None


@pytest.mark.parametrize("path", ["src/Pay.vue", "src/Pay.ts"])
def test_same_line_object_methods_have_distinct_function_ids(client, auth_header, path):
    from app.parsing.vue_parser import function_columns

    code = "const buyer={send(){return charge()}}; const seller={send(){return cancel()}};"
    if path.endswith(".vue"):
        code = "<script>" + code + "export default {methods: {save(){}}}</script>"
    project, _ = create(client, auth_header, {path: code})
    assert run_task(client, auth_header, project)["status"] == "success"
    functions = client.get(f"/api/projects/{project}/functions", headers=auth_header).json()["data"]
    methods = {f["qualified_name"]: f["id"] for f in functions if f["name"] == "send"}
    assert set(methods) == {"buyer.send", "seller.send"}
    assert len(set(methods.values())) == 2
    if path.endswith(".vue"):
        assert any(f["qualified_name"] == "save" for f in functions)
    assert function_columns(code, path, "send", 1, 1) is None
    for owner, operation in [("buyer", "charge"), ("seller", "cancel")]:
        first, last = function_columns(code, path, f"{owner}.send", 1, 1)
        assert code[first:last] == f"send(){{return {operation}()}}"


@pytest.mark.parametrize("path", ["Pay.vue", "Pay.ts", "Pay.tsx"])
def test_script_variance_preserves_runtime_positions_and_type_erasure(path):
    from types import SimpleNamespace
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.parsing.vue_parser import parse_typescript

    source = """export interface Reader<out T> { readOrder(): T }
type Save<in T> = (value: T) => void
export type { Save }
declare function reserveOrder(): void
class Wallet<in out T> {
  submit(item: T) { return sendOrder(item) }
}
"""
    vue = path.endswith(".vue")
    if vue:
        source = '<script setup lang="ts">' + source + "</script>"
    parse = parse_vue if vue else lambda text: parse_typescript(text, path)
    [method] = parse(source)
    assert (method.qualified_name, method.start_line) == ("Wallet.submit", 6)
    body = SimpleNamespace(start=1, lines=source.splitlines())
    visible = executable_lines("vue" if vue else "typescript", source, path)
    for text in ["export interface Reader", "readOrder()", "type Save", "export type", "reserveOrder()"]:
        assert matching_offsets(body, text, visible) == []
    assert matching_offsets(body, "sendOrder(item)", visible) == [5]
    with pytest.raises(SyntaxError):
        parse(source.replace("sendOrder(item)", "sendOrder("))
    with pytest.raises(SyntaxError):
        parse(source.replace("in out T", "out in T"))


def test_typescript_module_context_retains_generic_import_call_not_type_declarations():
    from app.parsing.vue_parser import typescript_context_ranges, parse_typescript

    code = """import type { User } from './types'
interface Pay { submit():void }
type Funds = number
declare function claim(): void
// 业务调用
const result = await original<typeof import('./mod')>()
finish(result)"""
    assert list(typescript_context_ranges(code, "entry.ts")) == [("statement", 6, 6), ("statement", 7, 7)]
    with pytest.raises(SyntaxError):
        parse_typescript(code.replace("finish(result)", "finish("), "entry.ts")


@pytest.mark.parametrize("path", ["src/Order.ts", "src/Order.vue"])
def test_private_methods_and_same_line_accessors_keep_distinct_columns(client, auth_header, path):
    from app.parsing.vue_parser import function_column_map, function_columns

    code = "class Order { #check(){pay()} #save=()=>submit(); get price(){return 4} set price(v){write(v)} }"
    if path.endswith(".vue"):
        code = "<script>/*金额*/" + code + "</script>"
    project, _ = create(client, auth_header, {path: code})
    result = run_task(client, auth_header, project)
    assert result["status"] == "success"
    items = client.get(f"/api/projects/{project}/functions", headers=auth_header).json()["data"]
    assert len(items) == len({item["id"] for item in items}) == 4
    expected = {
        "Order.#check": "#check(){pay()}", "Order.#save": "#save=()=>submit()",
        "Order.price.get": "get price(){return 4}", "Order.price.set": "set price(v){write(v)}",
    }
    columns = function_column_map(code, path)
    for item in items:
        name = item["qualified_name"]
        first, last = columns[name, 1, 1]
        assert code[first:last] == expected[name]
        assert function_columns(code, path, name, 1, 1) == (first, last)
    assert function_columns(code, path, "price", 1, 1) is None


def test_vue_computed_owners_distinguish_same_line_getters():
    code = "<script>export default {computed:{a:{get(){return 1}},b:{get(){return 2}}}}</script>"
    assert [s.qualified_name for s in parse_vue(code)] == ["a.get", "b.get"]


def test_invalid_vue_handlers_are_neither_accepted_nor_cited():
    from types import SimpleNamespace
    from app.agents.source_matches import executable_lines, matching_offsets

    code = '<template>\n<button\n  @click="submit(">提交</button>\n</template>'
    with pytest.raises(SyntaxError) as err:
        parse_vue(code)
    assert err.value.lineno == 3
    visible = executable_lines("vue", code)
    assert matching_offsets(SimpleNamespace(start=1, lines=code.splitlines()), '@click="submit("', visible) == []
    assert not parse_vue('<template><button @click.stop /><button @click="ok &amp;&amp; submit()" /></template>')
    bad = '<script setup>const value: number = 1; submit()</script>'
    with pytest.raises(SyntaxError):
        parse_vue(bad)
    assert matching_offsets(SimpleNamespace(start=1, lines=[bad]), "submit()", executable_lines("vue", bad)) == []
    assert not parse_vue('<script setup lang="ts">const value: number = 1</script>')


@pytest.mark.parametrize("code", [
    '<template><button @click="if (ready) save()" /></template>',
    '<script setup>import type { Store } from "./store"; const x=1</script>',
    '<script lang="ts">export default {}</script><script setup>const x=1</script>',
])
def test_vue_incompatible_languages_and_malformed_expressions(code):
    with pytest.raises(SyntaxError):
        parse_vue(code)


def test_textarea_and_escaped_attribute_literals_cannot_certify_calls():
    from app.agents.context_builder import Fragment
    from app.agents.source_matches import executable_lines, matching_offsets

    code = """<template>
<textarea><Input><button @click="fakeAction()">hi</button></textarea>
<button @click="save(&quot;fakeAction()&quot;)"/>
<button @click="ready &amp;&amp; submit()"/>
<button @click="if (ready) save();"/>
</template>"""
    assert parse_vue(code) == []
    visible = executable_lines("vue", code)
    fragment = Fragment("order.vue", "", 1, tuple(code.splitlines()), ())
    assert matching_offsets(fragment, "fakeAction()", visible) == []
    assert matching_offsets(fragment, "submit()", visible) == [3]
    assert matching_offsets(fragment, "save(", visible) == [2, 4]


@pytest.mark.parametrize("suffix", ["ts", "tsx", "vue"])
def test_generic_member_imports_are_not_runtime_calls(suffix):
    from app.agents.context_builder import Fragment
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.parsing import script_symbols
    code = """interface Param<in /*v*/ T> { get(t: T): void }
const x = loader<typeof import("./x").foo>()
const arg = fetch<import("./a").Foo>()
const val = load<typeof import("./a")>("a")
const z = fetch<import("./a").Foo>("a")
function run() { return import("./a") }"""
    if suffix == "vue":
        code = '<script setup lang="ts">' + code + "</script>"
    path = f"demo.{suffix}"
    language = "vue" if suffix == "vue" else "typescript"
    assert [s.name for s in script_symbols(language, path, code)] == ["run"]
    visible = executable_lines(language, code, path)
    fragment = Fragment(path, "", 1, tuple(code.splitlines()), ())
    assert matching_offsets(fragment, 'import("./a")', visible) == [5]
    assert matching_offsets(fragment, "loader", visible) == [1]


def test_class_expression_and_static_owners_survive_persistence(client, auth_header):
    code = ("class A { static foo() { return 1 } foo() { return 2 } } "
            "const B=class {foo(){ return 3 }}; const C=class {foo(){ return 4 }}")
    project, _ = create(client, auth_header, {"a.ts": code})
    assert run_task(client, auth_header, project)["status"] == "success"
    functions = client.get(f"/api/projects/{project}/functions", headers=auth_header).json()["data"]
    assert {f["qualified_name"] for f in functions} == {"A.foo.static", "A.foo", "B.foo", "C.foo"}
    assert len({f["hash"] for f in functions if f["hash"]}) == 4


@pytest.mark.parametrize("body", [
    'load<typeof import("./a")["user"]>()',
    'load<typeof import("./a")["user"]>(arg)',
    'load<import("./a").Foo<string>>()',
    'load<import("./a").Foo | undefined>()',
    'load<typeof import("./a") /* note */>()',
    'load<typeof import("./a"), string>()',
    'load<import("./a").Foo[]>(arg)',
    'load<import("./a").Foo & {o:1}>(arg)',
    'load<import("./a").Foo | null>(arg)',
    'load<typeof import("./a").X > /* note */ (arg)',
])
def test_import_types_preserve_offsets_and_real_dynamic_calls(body):
    from app.agents.context_builder import Fragment
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.parsing.vue_parser import parse_typescript

    code = 'const 名称 = ' + body + '; load(import("./a")); saveNow()'
    parse_typescript(code, "index.ts")
    parse_vue('<script setup lang="ts">' + code + '</script>')
    frag = Fragment("index.ts", "code", 1, (code,), ())
    mask = executable_lines("typescript", code, "index.ts")
    assert matching_offsets(frag, 'import("./a")', mask, with_columns=True) == [(0, code.rindex("import"))]
    assert matching_offsets(frag, "saveNow()", mask) == [0]


@pytest.mark.parametrize("code", [
    '<template><button @click="save()" @click="later()"/></template>',
    '<template><section v-if="a &&"><button @click="save()"/></section></template>',
    '<script setup>export default {}</script>',
    '<script setup>const x=1; const x=2</script>',
    '<script setup>const x = get<string>()</script>',
])
def test_invalid_vue_bindings_and_script_declarations(code):
    from app.parsing.vue_parser import vue_event_tags
    with pytest.raises(SyntaxError):
        parse_vue(code)
    assert not list(vue_event_tags(code))


@pytest.mark.parametrize("inner", [
    'import(/* comment */ "./a")', 'import /* 注释 */ ("./a")', 'import("./a" /* note */)',
    'import("./a", {with: {"resolution-mode":"import"}})', 'import(`./a`)',
])
@pytest.mark.parametrize("args", ["", '"item"'])
def test_import_tokens_inside_type_arguments(inner, args):
    from app.agents.context_builder import Fragment
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.parsing.vue_parser import parse_typescript

    body = f'const 数据 = load<typeof {inner}["user"]>({args}); {inner}; payNow()'
    parse_typescript(body, "demo.ts")
    parse_vue('<script setup lang="ts">' + body + '</script>')
    mask = executable_lines("typescript", body, "demo.ts")
    frag = Fragment("demo.ts", "", 1, (body,), ())
    assert matching_offsets(frag, inner, mask, with_columns=True) == [(0, body.rindex(inner))]
    assert matching_offsets(frag, "payNow()", mask) == [0]


@pytest.mark.parametrize("source", [
    '<template><button v-else @click="save()"/></template>',
    '<template><button :disabled="a +" @click="save()"/></template>',
    '<template><button v-for="row in" @click="save()"/></template>',
    '<template><button v-model="x" @click="save()"/></template>',
    '<script setup>import { submit as save } from "x";const save=()=>pay()</script>',
    '<script setup>const { name: save } = x;const save=()=>pay()</script>',
    '<script setup>const [save] = x;const save=()=>pay()</script>',
    '<script setup lang="ts">const x=defineProps(["x"]);defineProps(["y"]);pay()</script>',
])
def test_invalid_template_or_setup_cannot_supply_evidence(source):
    from app.agents.source_matches import executable_lines

    if source.startswith("<script"):
        source += '<template><button @click="save()"/></template>'
    with pytest.raises(SyntaxError):
        parse_vue(source)
    assert not any(executable_lines("vue", source)[0])


def test_vue_attribute_case_and_conditional_siblings():
    from app.agents.source_matches import executable_lines, matching_offsets
    from app.agents.context_builder import Fragment

    code = """<template>
<Card @save="save()" @Save="pay()" :userId="user" :userid="second" />
<div v-if="false"><button @click="hidden()"/></div>
<!-- separator -->
<button v-else-if="ok" @click="show()"/>
<button v-else @click="showOther()"/>
</template>"""
    assert parse_vue(code) == []
    masked = executable_lines("vue", code)
    frag = Fragment("A.vue", "", 1, tuple(code.splitlines()), ())
    for call, expected in [("save()", [1]), ("pay()", [1]), ("hidden()", []), ("show()", [4]), ("showOther()", [5])]:
        assert matching_offsets(frag, call, masked) == expected


def test_array_owner_counts_holes_and_does_not_invent_positions_after_spread():
    from app.parsing.vue_parser import parse_typescript

    code = "const stores = [,,/* first */{save(){}},,...rest,{save(){}}]"
    names = [s.qualified_name for s in parse_typescript(code, "stores.ts")]
    assert names[0] == "stores[2].save"
    assert names[1].endswith(".save") and not names[1].split("[")[1].split("]")[0].isdigit()


@pytest.mark.parametrize("source", [
    "<template><input v-model=\"getTitle()\"/><button @click=\"pay()\"/></template>",
    "<template><input v-model=\"42\"/><button @click=\"pay()\"/></template>",
    "<template><Chip v-model:title=\"a + b\" @click=\"pay()\"/></template>",
    "<template><button :[name=\"v\" @click=\"pay()\"/></template>",
    "<template><div>{{ total + }}</div><button @click=\"pay()\"/></template>",
    "<template><button v-bind=\"user +\" @click=\"pay()\"/></template>",
    "<template><div v-for=\"item + in products\"><button @click=\"pay()\"/></div></template>",
    "<template><div v-if=\"visible\"/><i v-pre/><button v-else @click=\"pay()\"/></template>",
    "<template><button v-if=\"false\" @click=\"pay(\"/><button @click=\"pay()\"/></template>",
    "<template><input type=\"file\" v-model=\"v\"/><button @click=\"pay()\"/></template>",
    "<script setup>const a=defineModel();const b=defineModel();function submit(){ pay() }</script>",
    "<script setup lang=\"ts\">const a=defineProps<{a:number}>({a:Number});function submit(){ pay() }</script>",
    "<script setup>const a=(defineProps({}));const b=defineProps({});function submit(){pay()}</script>",
    "<script>export default {};export default {methods:{submit(){pay()}}}</script>",
    "<script setup>function f(){ const a=1; const a=2; pay() }</script>",
    "<template><div v-slot:default><button @click=\"pay()\"/></div></template>",
])
def test_invalid_sfc_cannot_provide_runtime_locations(source):
    from app.parsing.vue_parser import vue_runtime
    with pytest.raises(SyntaxError):
        parse_vue(source)
    assert not any(vue_runtime(source))


def test_valid_vue_nested_scopes_and_directives():
    parse_vue("""<template><section v-for="({ id }, i) in rows" :key="i">
    <input v-model="values[i]"/><Card v-model:title="title">{{ id }} {{ i + 1 }}</Card>
    <div v-pre>{{ a + }}</div></section></template>
    <script setup lang="ts">
    const name = defineModel<string>('name')
    const label = defineModel<string>('label')
    function run(){const x = 1; if (x) {const x = 2; log(x)}}
    </script>""")


@pytest.mark.parametrize("source", [
    "<template><button :value=\"\"/></template>",
    "<template><div v-if=\"ok\" v-else /></template>",
    "<template><button :[key+]=\"x\" /></template>",
    "<template><input v-model:title=\"title\"/></template>",
    "<template><div v-for=\"item in items\"><input v-model=\"item\"/></div></template>",
    "<template><template v-for=\"x in xs\"><button :key=\"x\" /></template></template>",
    "<template><button @click=\"pay()\" @click=\"refund()\"/></template>",
    "<template><button @click=\"if (x) pay()\"/></template>",
    "<template><article v-slot:default=\"x\"/></template>",
    "<template><input v-model=\"form?.title\" /></template>",
    "<template><input v-model/></template>",
    "<template><div v-html=\"html\"><span>test</span></div></template>",
    "<template><div v-text=\"msg\">hi</div></template>",
    "<template><template v-else>hi</template></template>",
    "<template><textarea>{{ total + }}</textarea></template>",
    "<template><Card #default=\"{ bad + }\">{{bad}}</Card></template>",
    "<template><button v-on:[x+]=\"pay()\"/></template>",
    "<script setup>const a = withDefaults(defineProps({title: String}), {title:\"\"})</script>",
    "<script setup>const a=withDefaults(foo(), {})</script>",
    "<script setup>defineOptions({props:[\"foo\"]})</script>",
    "<script setup>const slots=defineSlots({foo:String})</script>",
    "<script setup>const x=defineModel(\"modelValue\");const y=defineModel()</script>",
    "<script setup>const a=defineModel(\"x\");const b=defineModel(`x`)</script>",
    "<script setup>const a=defineProps({}); const b=withDefaults((defineProps({})), {})</script>",
    "<script setup>function submit(x){ const x = 1;pay() }</script>",
    "<script setup>let a;function a(){pay()}</script>",
    "<script setup>const a;</script>",
    "<script setup>export default function go(){}</script>",
    "<script setup>return 1;pay()</script>",
    "<script setup>function submit(x,x){pay()}</script>",
    "<script setup>function outer(){const a=1;function a(){}}</script>",
])
def test_bad_sfc_does_not_leave_executable_anchors(source):
    from app.parsing.vue_parser import vue_runtime
    with pytest.raises(SyntaxError):
        parse_vue(source)
    assert not any(vue_runtime(source))


@pytest.mark.parametrize("source", [
    '<template><div v-for="(x,,i) in items">{{ x }}</div></template>',
    '<template><div v-for="item in items"><input v-model="item.name"/></div><input v-model="item"/></template>',
    '<template><Card #default="{ user }"><input v-model="user.name"/></Card></template>',
    '<template><Card v-model:title="title" /><input v-model="get().name" /></template>',
    '<script setup lang="ts">const a=withDefaults(defineProps<{n?:number}>(), {n:1})</script>',
    '<script setup>function run(x){{const x=1;pay()}};const f=(y)=>{var y; return y}</script>',
    '<script setup>const a=defineModel("x");const b=defineModel(`y`)</script>',
])
def test_valid_directive_and_declaration_scopes(source):
    parse_vue(source)
