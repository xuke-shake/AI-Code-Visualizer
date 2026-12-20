"""直接复用项目隔离库和静态上传分析，未执行上传代码。"""
import pytest
from test_issue12_review import project_for,generate,rows,save
PREFIX='''def maintenance(cls):
    def closed():
        return "CLOSED"
    cls.submit = staticmethod(closed)
    return cls

'''
BODY='''class Service:
    @staticmethod
    def submit():
        return "OK"
'''
@pytest.mark.parametrize("wrapped",[False,True])
def test_service(client,auth_header,wrapped):
    code=PREFIX+("@maintenance\n" if wrapped else "")+BODY
    url,fns=project_for(client,auth_header,code)
    fn=next(f for f in fns if f["qualified_name"]=="Service.submit")
    res=generate(client,auth_header,url,fn)
    if wrapped and res.status_code==400:return
    assert res.status_code==200
    item,=rows(client,auth_header,url,fn)
    r=save(client,auth_header,url,item,expected="维护时应停止提交" if wrapped else "接受提交",rule="TEST-MAINT-02")
    row,=rows(client,auth_header,url,fn)
    print("wrapped",wrapped,"HTTP",r.status_code,"confirmed",row["confirmed"],"warning",row["warning"],row["source"])
    if wrapped:
        assert not (row["confirmed"] and row["source"]["behavior"]=="return 'OK'")
    else:
        assert row["confirmed"]
