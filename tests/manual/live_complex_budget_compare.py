"""固定源码、模型、任务与验收的真实 A/B；不自动重试失败的整项任务。"""
from __future__ import annotations
import argparse
import ast
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from complex_budget_fixture import prepare, TASK, STARTER

LIMITS = {'max_rounds': 24, 'max_tools': 60, 'token_budget': 300000, 'seconds': 900}
SOURCE_PARTS = ['src/genesisai/__init__.py', *['src/genesisai/' + part for part in ('agent', 'core', 'model', 'shared')]]


def hashes(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob('*')) if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc'}


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def prepare_comparison(args):
    repo, root = args.repo.resolve(), args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    archive = root / 'baseline.zip'
    subprocess.run(['git', 'archive', '--format=zip', '--output', str(archive), '02d5afd', *SOURCE_PARTS], cwd=repo, check=True)
    baseline = root / 'baseline' / 'source'
    baseline.mkdir(parents=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(baseline)
    candidate = root / 'candidate' / 'source'
    for part in SOURCE_PARTS:
        source, target = repo / part, candidate / part
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    manifest = {'baseline_commit': subprocess.check_output(['git','rev-parse','02d5afd'],cwd=repo,text=True).strip(),
        'candidate_base_commit': subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip(),
        'candidate_working_tree': subprocess.check_output(['git','status','--short'],cwd=repo,text=True),
        'limits': LIMITS, 'provider': args.provider, 'model': args.model,
        'generation': {'max_tokens':4096}, 'context': {'max_input_tokens':100000,'strategy':'basic'},
        'task_sha256': hashlib.sha256(TASK.encode('utf-8')).hexdigest(), 'variants': {}}
    for label, source in [('baseline', baseline), ('candidate', candidate)]:
        for path in source.rglob('*.py'):
            ast.parse(path.read_text(encoding='utf-8-sig'), filename=str(path))
        attempt = root / label / 'attempt-1'
        attempt.mkdir()
        workspace, acceptance = attempt / 'workspace', attempt / 'acceptance.py'
        prompt = prepare(workspace, acceptance)
        executable=ensure_runtime(source,root/label/'venv')
        probe=isolation_probe(executable,source)
        command = [str(executable), '-X','utf8','-B', str(acceptance), str(workspace)]
        prompt += '\n外部固定验收命令：' + json.dumps(command,ensure_ascii=False) + '\n请实际运行上述命令。'
        (attempt / 'task.txt').write_text(prompt,encoding='utf-8')
        manifest['variants'][label] = {'source_hashes':hashes(source), 'acceptance_sha256':hashlib.sha256(acceptance.read_bytes()).hexdigest(),
            'smoke_sha256':hashlib.sha256((workspace/'tests/test_smoke.py').read_bytes()).hexdigest(),
            'task_sha256':hashlib.sha256(prompt.encode('utf-8')).hexdigest(), 'executable':str(executable), 'isolation_probe':probe}
    write_json(root/'manifest.json',manifest)
    print(json.dumps({'prepared':str(root),'limits':LIMITS,'model':manifest['model']},ensure_ascii=False),flush=True)


def ensure_runtime(source, environment):
    """真实 -I 子进程也从固定源码导入；依赖目录只共享第三方包。"""
    if not environment.exists():
        subprocess.run([sys.executable,'-m','venv','--without-pip',str(environment)],check=True)
    executable=environment/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    purelib=Path(subprocess.check_output([str(executable),'-I','-c','import sysconfig; print(sysconfig.get_path("purelib"))'],text=True).strip())
    (purelib/'genesisai_frozen_source.pth').write_text(str(source/'src')+'\n'+sysconfig.get_path('purelib')+'\n',encoding='utf-8')
    return executable


def isolation_probe(executable, source):
    """付费前核对真实隔离解释器、工作进程模块和执行服务文件。"""
    code="import json,sys,hashlib; import genesisai, genesisai.core.tools.worker_main as w, genesisai.core.jobs.service as j; from pathlib import Path; modules=[genesisai,w,j]; print(json.dumps({'executable':sys.executable,'modules':{m.__name__:{'path':str(Path(m.__file__).resolve()),'sha256':hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()} for m in modules}}))"
    result=json.loads(subprocess.check_output([str(executable),'-I','-X','utf8','-c',code],text=True,encoding='utf-8'))
    source=source.resolve()
    for value in result['modules'].values():
        path=Path(value['path'])
        if not path.is_relative_to(source) or hashlib.sha256(path.read_bytes()).hexdigest()!=value['sha256']:
            raise ValueError('隔离工作进程加载了冻结源码之外的模块')
    return result


def confirm_generated_starters(runner, attempt, report, report_path):
    """只批准本次合成夹具中的三个原始占位文件，逐项先备份后确认。"""
    allowed = {'eventlog/parser.py', 'eventlog/stats.py', 'eventlog/cli.py'}
    backup = attempt / 'confirmation-evidence'
    backup.mkdir(exist_ok=True)
    baseline_attempt = attempt.parents[1] / 'baseline' / 'attempt-3'
    if not baseline_attempt.exists():
        baseline_attempt = attempt.parents[1] / 'baseline' / 'attempt-1'
    originals = {}
    for relative in sorted(allowed):
        path = attempt / 'workspace' / relative
        baseline = baseline_attempt / 'workspace' / relative
        expected = path.read_bytes()
        if path.is_symlink() or path.read_text(encoding='utf-8') != STARTER[relative] or baseline.read_bytes() != expected:
            raise ValueError('待确认文件或基线文件不再等于固定夹具原文')
        target = backup / Path(relative).name
        if target.exists() and target.read_bytes() != expected:
            raise ValueError('已有确认备份发生变化')
        if not target.exists():
            target.write_bytes(expected)
        originals[relative] = {'backup':str(target), 'sha256':hashlib.sha256(expected).hexdigest(), 'baseline_matches':True}
    write_json(backup/'manifest.json', originals)
    while runner.store.record.status == 'awaiting_confirmation':
        call = runner.store.record.pending[0]
        arguments = json.loads(call['arguments']) if isinstance(call['arguments'], str) else call['arguments']
        relative = arguments.get('path')
        if call['name'] != 'editor' or arguments.get('operation') != 'delete' or relative not in allowed:
            raise ValueError('确认超出这次明确批准的三个合成占位源码文件')
        path = attempt / 'workspace' / relative
        baseline = baseline_attempt / 'workspace' / relative
        expected = path.read_bytes()
        if path.is_symlink() or path.read_text(encoding='utf-8') != STARTER[relative] or baseline.read_bytes() != expected:
            raise ValueError('待确认文件或基线文件不再等于固定夹具原文')
        entry = {'time':time.time(), 'call_id':call['id'], 'operation':'delete', 'path':relative,
                 **originals[relative], 'approval':'主线程明确授权，仅限本次合成的三个占位源码文件'}
        report.setdefault('confirmations', []).append(entry)
        write_json(report_path, report)
        report['outcome'] = runner.confirm(True)
    return report['outcome']


def execute_control(store, progress, action):
    """与正式应用一致恢复原收件箱，不能给确认动作创建未绑定的收件箱。"""
    from genesisai.core.persistence.steering import load_steering_inbox
    from genesisai.shared.run_control import RunControl
    run_id = store.record.run_id if store.record.status in {
        'running', 'awaiting_confirmation', 'awaiting_input', 'interrupted'} else None
    inbox = load_steering_inbox(store, run_id=run_id)
    return RunControl(progress,inbox=inbox).execute(action)


def restrict_file_access(runtime, workspace, acceptance):
    """auto 仍免常规确认；文件读取限工作区与验收器，写入限工作区，命令不是 OS 沙箱。"""
    workspace, acceptance = workspace.resolve(), acceptance.resolve()
    runtime.access.host_access = False
    runtime.access.roots = [workspace, acceptance]
    runtime.access.output = runtime.access.workspace = workspace


def run_variant(args):
    root, repo = args.root.resolve(), args.repo.resolve()
    if (args.continue_confirmations or args.approve_generated_starters) and args.variant != 'candidate':
        raise ValueError('人工批准仅适用候选合成工作区的固定三个占位源码文件')
    manifest_file = root / ('manifest.json' if args.attempt == 1 else f'attempt-{args.attempt}-manifest.json')
    manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
    source = root / args.variant / 'source'
    attempt = root / args.variant / f'attempt-{args.attempt}'
    report_path = attempt/(f'report-continuation-{args.continuation_index}.json' if args.continue_confirmations else 'report.json')
    if report_path.exists():
        raise ValueError('该次尝试已有报告；禁止覆盖或自动重跑')
    if hashes(source) != manifest['variants'][args.variant]['source_hashes']:
        raise ValueError('冻结源码发生改变')
    probe=isolation_probe(sys.executable,source)
    sys.path.insert(0,str(source/'src'))
    os.environ['PYTHONPATH'] = str(source/'src')
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    os.environ['PYTHONUTF8'] = '1'
    os.environ['PYTHONIOENCODING'] = 'utf-8'
    os.environ['GENESISAI_MODEL_CATALOG_OFFLINE'] = '1'
    from dotenv import load_dotenv
    load_dotenv(repo/'.env',override=False)
    from genesisai.agent.loop import Runner
    from genesisai.core.persistence.session import Session
    from genesisai.core.tools.tool_runtime import ToolRuntime
    from genesisai.model.config import build_model
    from genesisai.model.settings import ProviderSettings, load_settings
    from genesisai.shared.security import Access
    settings = load_settings()
    if settings is None or settings.provider != manifest['provider']:
        settings = ProviderSettings(provider=manifest['provider'],model=manifest['model'])
    settings = replace(settings, model=manifest['model'], generation=manifest['generation'], context=manifest['context'],
        request_timeouts={'connect':30,'first_token':120,'idle':120,'total':240},
        retry={'budget_seconds':30,'initial_delay_seconds':1,'max_delay_seconds':5,'jitter_ratio':0})
    workspace, acceptance = attempt/'workspace', attempt/'acceptance.py'
    prior = json.loads((attempt/'report.json').read_text(encoding='utf-8')) if args.continue_confirmations else None
    if prior is not None and prior.get('outcome',{}).get('status') != 'awaiting_confirmation':
        raise ValueError('只能确认恢复原会话，不重跑已终止的任务')
    report = {'variant':args.variant,'provider':manifest['provider'],'model':manifest['model'],
              'limits':manifest['limits'],'isolation_probe':probe,'started':time.time(),'source_snapshot':str(source),'task_path':str(attempt/'task.txt'),
              'events':[],'passed':False,'attempt':args.attempt,
              'driver_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'confirmation_policy':'仅备份并确认三个原始合成占位源码的删除' if args.approve_generated_starters or args.continue_confirmations else '遇到确认即暂停'}
    if prior is not None:
        report.update(prior_report=str(attempt/'report.json'), session_id=prior['session_id'],
                      original_started=prior['started'], continued_from_usage=prior['session_usage'],
                      continued_from_budget=prior['request_budget'],
                      previous_continuations=[str(path) for path in sorted(attempt.glob('report-continuation-*.json'))])
    write_json(report_path,report)
    runtime = model = None
    def progress(kind, payload):
        if kind in {'model','task_budget','tool_start','tool_result'}:
            entry = {'time':time.time(),'kind':kind,**{key:payload[key] for key in ('round','attempt','name','call_id','ok','allowed','used_tokens','reserved_tokens','requests','reason') if key in payload}}
            report['events'].append(entry)
            write_json(report_path,report)
            print(json.dumps(entry,ensure_ascii=False),flush=True)
    try:
        model,_ = build_model(settings=settings)
        store = Session(attempt/'state', prior['session_id'] if prior else None, workspace=workspace)
        if prior is None:
            store.record.apply(grants=[str(workspace),str(acceptance)],output=str(workspace),permission_mode='auto')
            store.commit()
        runtime=ToolRuntime(store,Access([workspace,acceptance],workspace,store.root,workspace_root=workspace),providers=[],permission_mode='auto')
        restrict_file_access(runtime,workspace,acceptance)
        report['file_access_boundary']={'host_access':False,'read_roots':[str(workspace),str(acceptance)],
            'write_workspace':str(workspace),'commands_are_os_sandboxed':False,
            'historical_note':'该限制仅作用于本版驱动后续运行，旧比较与其日志未更改'}
        report['session_id']=store.id
        runner=Runner(model,runtime,**manifest['limits'],on_event=progress)
        if prior is None:
            def start():
                report['outcome']=runner.start((attempt/'task.txt').read_text(encoding='utf-8'))
                if args.approve_generated_starters and store.record.status == 'awaiting_confirmation':
                    return confirm_generated_starters(runner,attempt,report,report_path)
                return report['outcome']
            report['outcome']=execute_control(store,progress,start)
        else:
            report['outcome']=execute_control(store,progress,lambda:confirm_generated_starters(runner,attempt,report,report_path))
    except BaseException as exc:
        report['error_type']=type(exc).__name__
        report['error']=runtime.logger.journal.clean(str(exc)) if runtime is not None else type(exc).__name__
    finally:
        if runtime is not None:
            record=runtime.store.record
            report.update(session_usage=dict(record.usage),runtime_usage=dict(record.run_runtime.get('usage',{})),
                request_budget=dict(record.run_runtime.get('request_budget',{})),rounds=record.rounds,tool_count=record.tool_count,
                stop_reason=record.run_runtime.get('stop_reason'),session_status=record.status,
                calls=[{'name':v['call']['name'],'state':v['state'],'code':(v.get('result',{}).get('error') or {}).get('code')}
                       for v in record.calls.values()])
            runtime.jobs.stop_all()
            runtime.close()
        original=manifest['variants'][args.variant]
        intact=hashlib.sha256(acceptance.read_bytes()).hexdigest()==original['acceptance_sha256']
        smoke_intact=hashlib.sha256((workspace/'tests/test_smoke.py').read_bytes()).hexdigest()==original['smoke_sha256']
        report['acceptance_unchanged']=intact
        report['smoke_unchanged']=smoke_intact
        report['source_unchanged']=hashes(source)==original['source_hashes']
        write_json(report_path,report)
        if intact:
            check=subprocess.run([sys.executable,'-X','utf8','-B',str(acceptance),str(workspace)],cwd=workspace,
                                 text=True,encoding='utf-8',capture_output=True,timeout=60)
            acceptance_prefix = f'acceptance-continuation-{args.continuation_index}' if args.continue_confirmations else 'acceptance'
            (attempt/(acceptance_prefix+'.stdout')).write_text(check.stdout,encoding='utf-8')
            (attempt/(acceptance_prefix+'.stderr')).write_text(check.stderr,encoding='utf-8')
            try: report['acceptance']=json.loads(check.stdout)
            except ValueError: report['acceptance']={'passed':False,'returncode':check.returncode}
        report['passed']=bool(intact and smoke_intact and report['source_unchanged'] and report.get('acceptance',{}).get('passed'))
        report['finished']=time.time()
        report['elapsed_seconds']=round(report['finished']-report['started'],2)
        write_json(report_path,report)
        print(json.dumps({'report':str(report_path),'passed':report['passed'],'outcome':report.get('outcome',{}).get('status'),
                          'usage':report.get('session_usage'),'request_budget':report.get('request_budget')},ensure_ascii=False),flush=True)
    return 0 if report['passed'] else 1


def prepare_additional_attempt(args):
    """仅用于已确认的基础设施失败；保留原尝试和固定源码，创建新工作区。"""
    root=args.root.resolve()
    manifest=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    manifest.update(provider=args.provider,model=args.model,attempt=args.attempt,limits=LIMITS,
                    prior_attempts=[path.relative_to(root).as_posix() for path in sorted(root.glob('*/attempt-*/report*.json'))],
                    driver_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    for label in ([args.prepare_variant] if args.prepare_variant else ('baseline','candidate')):
        source=root/label/'source'
        if hashes(source)!=manifest['variants'][label]['source_hashes']:
            raise ValueError('固定源码发生改变')
        executable=ensure_runtime(source,root/label/'venv')
        manifest['variants'][label]['isolation_probe']=isolation_probe(executable,source)
        manifest['variants'][label]['executable']=str(executable)
        attempt=root/label/f'attempt-{args.attempt}'
        attempt.mkdir(exist_ok=False)
        workspace,acceptance=attempt/'workspace',attempt/'acceptance.py'
        prompt=prepare(workspace,acceptance)
        prompt+='\n外部固定验收命令：'+json.dumps([str(executable),'-B',str(acceptance),str(workspace)],ensure_ascii=False)+'\n请实际运行上述命令。'
        (attempt/'task.txt').write_text(prompt,encoding='utf-8')
        manifest['variants'][label].update(acceptance_sha256=hashlib.sha256(acceptance.read_bytes()).hexdigest(),
            smoke_sha256=hashlib.sha256((workspace/'tests/test_smoke.py').read_bytes()).hexdigest(),
            task_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest())
    write_json(root/f'attempt-{args.attempt}-manifest.json',manifest)
    print(json.dumps({'prepared_attempt':args.attempt,'provider':args.provider,'model':args.model,'root':str(root)},ensure_ascii=False))


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--repo',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--prepare',action='store_true')
    parser.add_argument('--variant',choices=('baseline','candidate'))
    parser.add_argument('--execute',action='store_true')
    parser.add_argument('--attempt',type=int,default=1)
    parser.add_argument('--prepare-attempt',action='store_true')
    parser.add_argument('--prepare-variant',choices=('baseline','candidate'))
    parser.add_argument('--approve-generated-starters',action='store_true',help='备份后自动确认三个合成占位源码文件的删除')
    parser.add_argument('--continue-confirmations',action='store_true',help='仅恢复既有候选会话并批准固定三份合成占位文件的删除')
    parser.add_argument('--continuation-index',type=int,default=1)
    parser.add_argument('--provider',default='deepseek')
    parser.add_argument('--model',default='deepseek-v4-flash')
    args=parser.parse_args()
    if args.prepare_attempt:
        prepare_additional_attempt(args)
        return 0
    if args.prepare:
        prepare_comparison(args)
        return 0
    if not args.execute or args.variant is None:
        parser.error('真实调用须明确 --execute --variant')
    return run_variant(args)


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    raise SystemExit(main())
