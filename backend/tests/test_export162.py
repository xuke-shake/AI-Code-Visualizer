import json
import pytest
from app.services.export_calls import verified_mapping
from test_final_index_contract import create, run_task


@pytest.mark.parametrize("fault",["rename","delete","reverse","column","hash","revision","status","alias","source","duplicate"])
def test_invalid_call(fault):
    code='flowchart TD\na["function: run"]\nb["function: go"]\na --> b'
    site=dict(start_line=1,end_line=1,start_col=11,end_col=19,source='first(1)',evidence='first()',version='file',status='resolved',caller='run')
    nodes={k:dict(file_path='a.py',file_hash='file',node_id=k,object_label='function: '+name,code_version='r',
                  start_line=1,end_line=1,code='def run(): first(1)') for k,name in [('a','run'),('b','go')]}
    nodes['b']['calls_from']={'a':[site]}
    assert verified_mapping(code,nodes,'r')['b']['calls_from']['a']==[site]
    if fault=='rename':code=code.replace('go','other')
    if fault=='delete':code=code.split('\na -->')[0]
    if fault=='reverse':code=code.replace('a --> b','b --> a')
    if fault=='duplicate':code+='\na --> b'
    if fault=='column':site['end_col']=18
    if fault=='hash':site['version']='wrong'
    if fault=='revision':nodes['b']['code_version']='old'
    if fault=='status':site['status']='unknown'
    if fault=='alias':site['evidence']='second()'
    if fault=='source':site['source']='other(1)'
    assert not verified_mapping(code,nodes,'r')['b'].get('calls_from')


def test_history_and_pending_download(client,auth_header):
    pid,_=create(client,auth_header,{'a.py':'def go(x): return x\ndef run(): return go(1)+go(1)\n'})
    assert run_task(client,auth_header,pid)['status']=='success'
    start=client.post(f'/api/projects/{pid}/analysis',headers=auth_header,json=dict(prompt='函数调用图',diagram_type='flowchart',mode='sync')).json()['data']
    task=client.get(f"/api/tasks/{start['task_id']}",headers=auth_header).json()['data']
    url=f"/api/diagrams/{task['result_json']['diagram_id']}"
    def export(v):
        return client.post(url+'/export',headers=auth_header,json=dict(format='markdown',filename='same',version=v))
    def proof(path):
        raw=client.get(path,headers=auth_header).raise_for_status().text.replace('\r\n','\n')
        return json.loads(raw.rsplit('```json\n',1)[1].split('\n```')[0])
    one=export(1).json()['data']['download_url']
    client.patch(url,headers=auth_header,json=dict(base_version=1,mermaid_code='flowchart TD\nA[New] --> B[End]')).raise_for_status()
    two=export(2).json()['data']['download_url']
    assert one!=two and proof(two)['calls']==[] and proof(two)['version']==2
    original=proof(one)
    assert original['version']==1 and len(original['calls'])==2
    assert proof(export(1).json()['data']['download_url'])==original
    assert export(9).status_code==404
