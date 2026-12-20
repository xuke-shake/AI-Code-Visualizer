"""第三轮复查。复制至本版 backend/tests/，仅用临时库、静态测试源码与固定模型回放。"""
import json
from unittest.mock import patch

import pytest
from app.core.config import get_settings
from app.models import Scenario
from test_issue12_review import initial, project_for, generate, rows, save


@pytest.mark.parametrize('note', ['（待确认）', '**待确认**', '---', '待人工复核'])
def test_empty_rule_variants_cannot_be_confirmed(client, auth_header, note):
    url, fn, (case,) = initial(client, auth_header, 'def pay(): return "PAID"')
    result = save(client, auth_header, url, case, expected=note)
    saved, = rows(client, auth_header, url, fn)
    assert not saved['confirmed'], (result.status_code, saved['fields']['expected'])


def test_title_only_save_preserves_unfinished_note(client, auth_header, test_database):
    url, fn, (case,) = initial(client, auth_header, 'def pay(): return "PAID"')
    note = '缺少业务规则，请人工补充。'
    save(client, auth_header, url, case, confirm=False, expected=note).raise_for_status()
    draft, = rows(client, auth_header, url, fn)
    assert not draft['confirmed']
    save(client, auth_header, url, draft, confirm=False, title='支付成功（待核对）').raise_for_status()
    after, = rows(client, auth_header, url, fn)
    with test_database["session_factory"]() as db:
        stored = db.get(Scenario, case['id'])
        values = (stored.fields.get('expected'), stored.source.get('previous_expected'))
    assert note in (after['fields']['expected'], after['source'].get('previous_expected')), (
        draft['source'].get('previous_expected'), values, after['fields']['expected']
    )


def test_reserve_exact_stock_is_not_an_ordinary_input(client, auth_header, monkeypatch):
    code = '''def reserve(quantity: int, stock: int):
    if quantity <= 0:
        return "INVALID_QUANTITY"
    if quantity > stock:
        return "OUT_OF_STOCK"
    return "RESERVED"
'''
    url, (fn,) = project_for(client, auth_header, code)
    monkeypatch.setattr(get_settings(), 'llm_enabled', 'model')
    monkeypatch.setattr(get_settings(), 'llm_api_key', 'local-test')
    cases = [dict(path=2, title='预留库存', condition='库存足够',
                  inputs=json.dumps(dict(quantity=n, stock=20)),
                  suggestion='预留成功', boundary='') for n in (10, 12, 20)]
    with patch('app.agents.scenario_generator.LLMProvider') as provider:
        provider.return_value.chat.return_value.content = json.dumps({'scenarios': cases})
        result = generate(client, auth_header, url, fn, 'ai')
    result.raise_for_status()
    saved = rows(client, auth_header, url, fn)
    quantities = [json.loads(item['fields']['inputs'])['quantity'] for item in saved]
    assert 20 in quantities and any(x in quantities for x in (10, 12)), (result.json()['data'], quantities)


@pytest.mark.parametrize('expr', ['18 > age', 'age < 18 or age > 60', 'age < 18'])
def test_simple_range_has_an_example_for_eligible_age(client, auth_header, expr):
    code = f'def allow(age: int):\n    if {expr}: return False\n    return True'
    url, fn, items = initial(client, auth_header, code)
    yes = next(i for i in items if i['source']['behavior'] == 'return True')
    proof = save(client, auth_header, url, yes, expected='允许进入', inputs='{"age":18}')
    assert proof.status_code == 200, proof.text
    assert yes['fields']['inputs'] != '待补充', (expr, yes['fields']['inputs'], yes['warning'])


def test_generator_early_return_is_not_normal_call_result(client, auth_header):
    code = '''def events(empty: bool):
    if empty:
        return "EMPTY"
    yield "EVENT"
'''
    url, fn, items = initial(client, auth_header, code)
    for case in items:
        if case['source']['behavior'] == "return 'EMPTY'":
            result = save(client, auth_header, url, case, inputs='{"empty":true}', expected='返回空列表')
            stored = next(i for i in rows(client, auth_header, url, fn) if i['id'] == case['id'])
            assert not stored['confirmed'], (result.status_code, stored['source']['behavior'], stored['warning'])
