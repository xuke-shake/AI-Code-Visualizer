"""End-to-end regression: real upload, index, analysis, snapshot and Markdown."""
import json
import pytest
from app.services.export_calls import valid_site
from test_final_index_contract import create, run_task


@pytest.mark.parametrize("files,expected", [
    ({"a.py":"def go(x): return x\ndef run(): return go(1)+(go)(2)+((go))(3)\n"},
     [('go(1)','go()'),('(go)(2)','go()'),('((go))(3)','go()')]),
    ({"lib.py":"def go(x): return x\n",
      "a.py":"from lib import go as first, go as 中文\ndef run(): return (((first)))(1)+(中文)(2)+(first)(1)+(first)(1)\n"},
     [('(((first)))(1)','first()'),('(中文)(2)','中文()'),('(first)(1)','first()'),('(first)(1)','first()')]),
    ({"a.py":"def 计算(x): return x\ndef run(): return (\n    (计算) # 注释\n)(\n    2\n)\n"},
     [('(\n    (计算) # 注释\n)(\n    2\n)','计算()')]),
])
def test_parenthesized_export(client, auth_header, files, expected):
    pid,_=create(client,auth_header,files)
    assert run_task(client,auth_header,pid)['status']=='success'
    start=client.post(f'/api/projects/{pid}/analysis',headers=auth_header,json=dict(prompt='函数调用图',diagram_type='flowchart',mode='sync')).json()['data']
    task=client.get(f"/api/tasks/{start['task_id']}",headers=auth_header).json()['data']
    url=f"/api/diagrams/{task['result_json']['diagram_id']}"
    d=client.get(url,headers=auth_header).json()['data']
    path=client.post(url+'/export',headers=auth_header,json={'format':'markdown','version':d['version']}).json()['data']['download_url']
    raw=client.get(path,headers=auth_header).raise_for_status().text.replace('\r\n','\n')
    proof=json.loads(raw.rsplit('```json\n',1)[1].split('\n```')[0])
    sites=proof['calls']
    assert proof['revision']==d['code_version']
    assert [(s['source'],s['evidence']) for s in sites]==expected
    (a,b),={(s['caller_node'],s['target_node']) for s in sites}
    assert d['mermaid_code'].count(a+' --> '+b)==1 and b+' --> '+a not in d['mermaid_code']
    assert len({(s['start_line'],s['start_col']) for s in sites})==len(expected)
    caller=d['node_mapping_json'][a]
    for site in sites:
        assert valid_site(caller,site)
        for change in [dict(evidence='forged()'),dict(start_col=site['start_col']+1),dict(version='stale'),dict(status='unknown')]:
            assert not valid_site(caller,{**site,**change})

