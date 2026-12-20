import pytest
from app.agents.qa_answer import InvalidAnswer
from app.agents.qa_branches import validate_branches
from app.agents.qa_proof import complete_call, timed_answer
from app.agents.llm_provider import ModelTimeoutError
from types import SimpleNamespace


def hit(i,name,body,src):
    code='def '+name+'(limit: int):\n    '+body
    end=len(code.splitlines())
    return dict(id=i,kind='function',symbol=name,file=str(i)+'.py',content=code,
                start_line=1,symbol_start_line=1,end_line=end,symbol_end_line=end,
                revision='v',sources=[src])


def test_proof():
    x=hit(1,'route','return pick(limit)','definition')
    y=hit(2,'pick','return 3','call')
    a,b=complete_call('route 调用了哪个函数？','调用 pick [1]。',[x],[x,y],'v',{})
    assert '[2]' in a and b==[x,y]
    for items in ([x],[x,y,dict(y,id=3,file='other.py')],[x,dict(y,revision='old')],[x,dict(y,end_line=8)]):
        with pytest.raises(InvalidAnswer):
            complete_call('route 调用了哪个函数？','调用 pick [1]。',[x],items,'v',{})


def test_number():
    x=hit(1,'gate','if limit > 3:\n        return "large"\n    return "other"','definition')
    assert validate_branches('limit=3','返回 "other" [1]',[x])=='verified'
    with pytest.raises(InvalidAnswer):
        validate_branches('limit=3','返回 "large" [1]',[x])


@pytest.mark.parametrize('seq', [['ok'],['timeout','ok'],['timeout','timeout'],['cancel']])
def test_requests(seq):
    class Transport:
        settings=SimpleNamespace(llm_timeout_seconds=5)
        def chat(self,*args,**kw):
            if seq[len(info['attempts'])]=='timeout':
                raise ModelTimeoutError()
            if seq[0]=='cancel':
                raise RuntimeError()
            return 'ok'
    info={}
    if seq[-1]=='ok':
        assert timed_answer(Transport(),info,'a','b',temperature=0.1)=='ok'
    else:
        with pytest.raises(RuntimeError):
            timed_answer(Transport(),info,'a','b',temperature=0.1)
    assert len(info['attempts'])==len(seq)
