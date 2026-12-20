"""Index, API, Markdown and graph capacity regressions from the 142646 review."""
import ast
import hashlib
import json
import re
from dataclasses import replace

import pytest
from app.agents.orchestrator import (AgentOrchestrator, AnalysisContextSnapshot, CodeChunkContext,
                                    SourceFileContext, SymbolContext)
from app.models.dependency import Dependency
from app.tools.diagram_evidence import read_graph
from app.tools.mermaid_validator import validate_mermaid
from test_final_index_contract import create, overwrite, run_task


def test_site_evidence_versions_and_legacy(client, auth_header, test_database):
    files = {'entry.py': 'from lib import go as first, go as second\ndef run():\n    return first(1) + second(2)\n',
             'lib.py': 'def go(x): return x\n'}
    pid, uid = create(client, auth_header, files)
    base = f'/api/projects/{pid}'
    assert run_task(client, auth_header, pid)['status'] == 'success'

    def relations():
        return client.get(base+'/relationships', headers=auth_header).json()['data']

    def export():
        start = client.post(base+'/analysis', headers=auth_header, json={
            'prompt': '函数调用图', 'diagram_type': 'flowchart', 'mode': 'sync'}).json()['data']
        task = client.get(f"/api/tasks/{start['task_id']}", headers=auth_header).json()['data']
        url = f"/api/diagrams/{task['result_json']['diagram_id']}/export"
        download = client.post(url, headers=auth_header, json={'format': 'markdown'}).json()['data']
        return download['download_url']

    def proof(url):
        content = client.get(url, headers=auth_header).raise_for_status().text.replace('\r\n','\n')
        return json.loads(content.split('```json\n')[-1].split('\n```')[0])

    rel = relations()
    rows = rel['calls']
    assert len(rows) == 2 and rows[0]['id'] == rows[1]['id']
    assert [(s['caller'],s['callee'],s['line_number'],s['start_col'],s['code_snippet'],s['evidence'])
            for s in rows] == [('run','go',3,11,'first(1)','first()'), ('run','go',3,22,'second(2)','second()')]
    url = export()
    evidence = proof(url)
    assert [s['evidence'] for s in evidence['calls']] == ['first()', 'second()']
    assert evidence['revision'] == rel['code_version']
    with test_database['session_factory']() as db:
        dep = db.query(Dependency).filter_by(project_id=pid, relation_type='calls').one()
        assert [s['evidence'] for s in dep.call_sites] == ['first()', 'second()']
        dep.call_sites = [{k:v for k,v in site.items() if k!='evidence'} for site in dep.call_sites]
        db.commit()
        assert [s['evidence'] for s in relations()['calls']] == ['first(1)', 'second(2)']
        dep.call_sites = [{**site,'source':''} for site in dep.call_sites]
        db.commit()
        assert [s['evidence'] for s in relations()['unknown_calls']] == ['未知','未知']
    files['entry.py'] = ('from lib import go as 计算\ndef run(cb):\n'
                         '    return 计算("借阅") + 计算(\n        2\n    ) + cb()\n')
    overwrite(test_database, uid, files)
    assert run_task(client,auth_header,pid,'sync')['status']=='success'
    current = relations()
    first, second = current['calls']
    assert first['id']==second['id'] and first['version']!=rows[0]['version']
    assert first['evidence']==second['evidence']=='计算()'
    assert second['start_col']==len('    return 计算("借阅") + '.encode())
    assert second['end_line']==5 and second['code_snippet']=='计算(\n        2\n    )'
    assert current['unknown_calls'][0]['evidence']=='cb()'
    assert proof(url)==evidence
    assert [s['source'] for s in proof(export())['calls']]==['计算("借阅")','计算(\n        2\n    )']


def snapshot(files):
    fs, ss, cs = [], [], []
    for i, (name, text) in enumerate(files.items(),1):
        lines = text.splitlines()
        fs.append(SourceFileContext(i,name,'python',len(lines),hashlib.sha256(text.encode()).hexdigest()))
        cs.append(CodeChunkContext(i,i,'file',None,1,len(lines),text))
        for f in ast.parse(text).body:
            if isinstance(f,ast.FunctionDef):
                ss.append(SymbolContext(len(ss)+1,i,f.name,'function',f.name,f.lineno,f.end_lineno,None))
    return AnalysisContextSnapshot(tuple(fs),tuple(ss),tuple(cs),'fixture')


def chart(snap):
    obj=AgentOrchestrator()
    obj.llm_enabled=False
    r=obj.run_analysis('容量回归','函数调用图',snapshot=snap)
    graph=read_graph(r.mermaid_code)
    assert graph and validate_mermaid(r.mermaid_code).valid
    assert len(graph.links)<=450 and len(r.mermaid_code)<=44000
    assert set(graph.objects)==set(r.node_mapping)
    assert all(a in graph.objects and b in graph.objects for a,b,_,_ in graph.links)
    calls=[(a,b) for a,b,_,_ in graph.links if a.startswith('Sym_') and b.startswith('Sym_')]
    assert len(calls)==len(set(calls))
    assert set(calls)=={(a,b) for b,v in r.node_mapping.items() for a in v.get('calls_from',{})}
    return r,[(graph.objects[a][0].split(': ')[1],graph.objects[b][0].split(': ')[1]) for a,b in calls]


@pytest.mark.parametrize('n',[10,448,449,450])
def test_exact_and_over_budget(n):
    text=''.join(f'def f{i}(): pass\n' for i in range(n-2))+'def go(): return 1\ndef start(): return go()\n'
    r,calls=chart(snapshot({'a.py':text}))
    assert calls==[('start','go')]
    assert r.mermaid_code.count('-->')==min(n+2,450)
    assert f'容量省略调用 0 条、包含节点 {max(0,n-448)} 个' in r.reason


def test_many_real_calls_stable_cycles():
    text='def a(): return b()+a()\ndef b(): return a()\n'+''.join(f'def f{i}(): return a()+a()\n' for i in range(510))
    snap=snapshot({'a.py':text})
    r,calls=chart(snap)
    assert {('a','a'),('a','b'),('b','a')} <= set(calls)
    assert len(calls)==225 and '容量省略调用 288 条' in r.reason
    assert r.mermaid_code==chart(replace(snap,symbols=snap.symbols[::-1]))[0].mermaid_code
    assert any(len(sites)==2 for v in r.node_mapping.values() for sites in v.get('calls_from',{}).values())


def test_character_budget_cross_file():
    files={('very_long_package_name_'*5)+f'/{i}.py': 'def extremely_long_function_identifier_for_budget(): pass\n' for i in range(210)}
    files.update({'z.py':'from zz import go\ndef call(): return go()\n','zz.py':'def go(): pass\n'})
    r,calls=chart(snapshot(files))
    assert calls==[('call','go')] and len(r.mermaid_code)>43000 and r.mermaid_code.count('-->')<450
    assert re.search(r'包含节点 [1-9]\d* 个，请缩小',r.reason)

