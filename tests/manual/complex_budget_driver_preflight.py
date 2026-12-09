"""用真实 Runner、持久会话和工具工作进程验证付费驱动的确认恢复，不调用网络模型。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from complex_budget_fixture import prepare
from live_complex_budget_compare import confirm_generated_starters, execute_control, isolation_probe, restrict_file_access, write_json


class FakeModel:
    """有限响应序列；额外模型请求立即暴露为离线预检失败。"""
    def __init__(self,*responses):
        self.responses=iter(responses)

    def stream_chat(self,*args,**kwargs):
        response=next(self.responses)
        if response.content:
            yield response.content
        yield response


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--root',required=True,type=Path)
    parser.add_argument('--source',required=True,type=Path)
    args=parser.parse_args()
    root=args.root.resolve()
    root.mkdir(parents=True,exist_ok=False)
    probe=isolation_probe(sys.executable,args.source)
    from genesisai.agent.loop import Runner
    from genesisai.core.persistence.session import Session
    from genesisai.core.tools.tool_runtime import ToolRuntime
    from genesisai.shared.messages import Response,ToolCall
    from genesisai.shared.security import Access

    baseline=root/'baseline'/'attempt-1'
    attempt=root/'candidate'/'attempt-1'
    baseline.mkdir(parents=True)
    attempt.mkdir(parents=True)
    for location in (baseline,attempt):
        prepare(location/'workspace',location/'acceptance.py')
    workspace=attempt/'workspace'
    report={'isolation_probe':probe,'confirmations':[],'passed':False}
    report_path=root/'report.json'
    store=Session(attempt/'state',workspace=workspace)
    store.record.apply(grants=[str(workspace)],output=str(workspace),permission_mode='auto')
    store.commit()
    def runtime_for(current):
        runtime=ToolRuntime(current,Access([workspace,attempt/'acceptance.py'],workspace,current.root,workspace_root=workspace),
                            providers=[],permission_mode='auto')
        restrict_file_access(runtime,workspace,attempt/'acceptance.py')
        return runtime
    calls=[ToolCall(id='delete_'+name,name='editor',arguments=json.dumps({
        'operation':'delete','path':'eventlog/'+name+'.py'})) for name in ('parser','stats','cli')]
    runtime=runtime_for(store)
    try:
        checks={}
        for name,tool,arguments in (
            ('parent_attempt_denied','list_files',{'path':str(attempt)}),
            ('unrelated_source_denied','read_files',{'path':str(args.source/'src/genesisai/agent/loop.py')}),
            ('fixed_acceptance_allowed','read_files',{'path':str(attempt/'acceptance.py')}),
        ):
            value=runtime.execute({'id':'scope_'+name,'name':tool,'arguments':json.dumps(arguments)})
            if name.endswith('_denied'):
                assert value.get('ok') is False and value['error']['code']=='permission_denied',value
                checks[name]=True
            else:
                assert value.get('ok') and '固定验收器' in json.dumps(value,ensure_ascii=False),value
                checks[name]=True
        report['file_scope_checks']=checks
        runner=Runner(FakeModel(Response(tool_calls=calls,finish_reason='tool_calls',usage={'total_tokens':100})),
                      runtime,token_budget=100000,max_rounds=6,max_tools=10,seconds=120)
        first=execute_control(store,lambda *a:None,lambda:runner.start('删除这三个合成占位源码文件：eventlog/parser.py、stats.py、cli.py，然后如实报告。'))
        assert first['status']=='awaiting_confirmation',first
        session_id,run_id=store.id,store.record.run_id
        before=dict(store.record.run_runtime['request_budget'])
        scope=dict(store.record.run_runtime['shared_budget'])
        assert before['requests']==1 and before['charged_tokens']==100,before
    finally:
        runtime.close()

    restored=Session(attempt/'state',session_id,workspace=workspace)
    runtime=runtime_for(restored)
    try:
        check=ToolCall(id='verify_deletions',name='run_commands',arguments=json.dumps({
            'command':[sys.executable,'-I','-c',"from pathlib import Path; assert all(not (Path('eventlog')/(name+'.py')).exists() for name in ('parser','stats','cli')); print('verified: three generated starters removed')"],
            'verification':'static','write_paths':[]}))
        runner=Runner(FakeModel(Response(tool_calls=[check],finish_reason='tool_calls',usage={'total_tokens':100}),
                      Response(content='已删除指定的三份合成占位源码文件，实际检查确认它们均不存在。',finish_reason='stop',usage={'total_tokens':100})),
                      runtime,token_budget=100000,max_rounds=6,max_tools=10,seconds=120)
        result=execute_control(restored,lambda *a:None,lambda:confirm_generated_starters(runner,attempt,report,report_path))
        after=dict(restored.record.run_runtime['request_budget'])
        assert restored.record.run_id==run_id
        assert restored.record.run_runtime['shared_budget']==scope
        assert runtime.access.host_access is False
        assert result['status']=='completed',result
        assert after['requests']==3 and after['charged_tokens']==300,after
        assert after['tools']==4 and after['closed_by']==scope['scope'],after
        assert len(report['confirmations'])==3
        assert all(not (workspace/'eventlog'/f'{name}.py').exists() for name in ('parser','stats','cli'))
        assert (workspace/'tests/test_smoke.py').read_bytes()==(baseline/'workspace/tests/test_smoke.py').read_bytes()
        assert len(list((attempt/'confirmation-evidence').glob('*.py')))==3
        report.update(passed=True,outcome=result,before=before,after=after,run_id=run_id,session_id=session_id,
                      scope_unchanged=True,immutable_smoke_unchanged=True)
        write_json(report_path,report)
    finally:
        runtime.close()
    print(json.dumps({'passed':True,'report':str(report_path),'requests':after['requests'],
                      'charged_tokens':after['charged_tokens'],'confirmations':len(report['confirmations'])},ensure_ascii=False))


if __name__=='__main__':
    main()
