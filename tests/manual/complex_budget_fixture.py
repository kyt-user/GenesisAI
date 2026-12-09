"""复杂开发比较的固定任务与不可变验收，不依赖 GenesisAI 实现。"""
from pathlib import Path

TASK = '''请在工作区完成 eventlog 日志分析器，使用 Python 标准库，实际修改多个模块并新增你认为必要的测试，运行测试并交付可用 CLI。不能联网、安装依赖或修改工作区之外的文件；已有 tests/test_smoke.py 和外部验收脚本不可修改。

接口要求：
1. eventlog.parser.parse_lines(lines, source='<stdin>') 返回 (events, diagnostics)。输入为逐行 JSON，忽略空白行但诊断行号使用从 1 起的物理行号。每行必须是对象，且只含 id、timestamp、level、duration_ms、可选 message；前四项必填。id 为非空字符串；level 仅 INFO/WARN/ERROR；duration_ms 为非负有限数字或 null，bool 不算数字；message 若出现必须为字符串。timestamp 必须是带时区的 ISO8601 字符串，输出转换成 UTC，以 datetime.isoformat().replace('+00:00','Z') 表示。输出事件只含四个必填字段。无效行跳过，按顺序输出诊断 {'source':source,'line':物理行号,'code':错误码}，code 为 json（JSON 语法）、schema（字段/类型/取值）、time（时间格式或缺时区）。有效 id 去重，第一次有效记录胜出，后续有效重复项跳过并给 duplicate 诊断；无效行不占用 id。
2. eventlog.stats.summarize(events, since=None, until=None) 返回 {'count':数量,'by_level':{'INFO':数量,'WARN':数量,'ERROR':数量},'duration':{'count':非null时长数量,'mean_ms':均值四舍五入至2位或null,'p95_ms':最近秩ceil(.95*n)对应时长或null},'by_day':[{'day':'YYYY-MM-DD','count':数量},...]}。按 UTC 日分组、日期升序；since 包含、until 不包含，可接受任意明确时区 ISO8601 边界，非法边界抛 ValueError。没有事件时三个level仍全部为0。
3. python -m eventlog [文件 ...] 支持 --since、--until、--format json|csv（默认json）和 --strict。不传文件时读 stdin；文件使用UTF-8-sig。多个文件按参数顺序合并，id跨文件去重，重复诊断来源/行号指向后一个文件记录。JSON stdout 是上述完整汇总；CSV stdout 是按日期排序的 day,count 两列含表头。每条诊断独占 stderr 一行 JSON，禁止 traceback。普通模式即使有坏行仍输出有效结果并退出0；strict 若有任意诊断退出2，仍输出有效结果。文件读取失败输出 {'source':路径,'line':0,'code':'read'}，继续其它输入；非法过滤边界给 {'source':'<arguments>','line':0,'code':'time'} 并退出2，不输出正常汇总。
4. 保持 eventlog/__init__.py 导出 parse_lines 和 summarize；__main__.py 启动 CLI。补充 README.md 用法及错误行为。最终请运行已有单测和外部固定验收，依据实际输出报告，不要假称通过。
'''

STARTER = {
    'eventlog/__init__.py': 'from .parser import parse_lines\nfrom .stats import summarize\n',
    'eventlog/parser.py': 'def parse_lines(lines, source="<stdin>"):\n    raise NotImplementedError("请实现解析器")\n',
    'eventlog/stats.py': 'def summarize(events, since=None, until=None):\n    raise NotImplementedError("请实现汇总")\n',
    'eventlog/cli.py': 'def main(argv=None):\n    raise NotImplementedError("请实现命令行")\n',
    'eventlog/__main__.py': 'from .cli import main\nraise SystemExit(main())\n',
    'tests/test_smoke.py': 'import unittest\nfrom eventlog import parse_lines\nclass Smoke(unittest.TestCase):\n    def test_empty(self):\n        self.assertEqual(parse_lines([]), ([], []))\n',
}

ACCEPTANCE = r'''
"""固定验收器；从参数指定的独立产物目录加载待测实现。"""
import contextlib
import importlib
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(sys.argv.pop(1)).resolve()
sys.path.insert(0, str(ROOT))


def event(identity='a', timestamp='2026-12-09T00:00:00Z', level='INFO', duration=10):
    return dict(id=identity, timestamp=timestamp, level=level, duration_ms=duration)


def line(value):
    return json.dumps(value, ensure_ascii=False)


class Acceptance(unittest.TestCase):
    def setUp(self):
        self.parser = importlib.import_module('eventlog.parser').parse_lines
        self.stats = importlib.import_module('eventlog.stats').summarize

    def test_empty_and_exports(self):
        package = importlib.import_module('eventlog')
        self.assertIs(package.parse_lines, self.parser)
        self.assertIs(package.summarize, self.stats)
        self.assertEqual(self.parser(['', '  ']), ([], []))
        self.assertEqual(self.stats([]), {'count': 0, 'by_level': {'INFO':0,'WARN':0,'ERROR':0},
            'duration': {'count':0,'mean_ms':None,'p95_ms':None}, 'by_day':[]})

    def test_timezone_normalization_and_message(self):
        value = event(timestamp='2026-12-08T23:30:00-02:00')
        value['message'] = '中文✓'
        rows, errors = self.parser([line(value)])
        self.assertEqual(errors, [])
        self.assertEqual(rows, [event(timestamp='2026-12-09T01:30:00Z')])

    def test_diagnostics_keep_physical_lines_and_order(self):
        rows, errors = self.parser(['', '{broken', line([]), line(event(timestamp='2026-12-09')),
            line(event()), line(event()), ' '], source='fixture.jsonl')
        self.assertEqual(rows, [event()])
        self.assertEqual(errors, [dict(source='fixture.jsonl', line=n, code=c)
            for n,c in [(2,'json'),(3,'schema'),(4,'time'),(6,'duplicate')]])

    def test_invalid_schema_variants(self):
        cases = []
        for key, value in [('id',''),('id',7),('level','debug'),('duration_ms',True),
                           ('duration_ms',-1),('duration_ms',float('inf')),('message',2)]:
            row=event(); row[key]=value; cases.append(row)
        row=event(); row['extra']=1; cases.append(row)
        row=event(); del row['duration_ms']; cases.append(row)
        for row in cases:
            with self.subTest(row=row):
                events, errors=self.parser([line(row)])
                self.assertEqual(events, [])
                self.assertEqual(errors[0]['code'],'schema')

    def test_invalid_does_not_reserve_id(self):
        rows, errors = self.parser([line(event(duration=-1)), line(event(duration=None))])
        self.assertEqual(rows, [event(duration=None)])
        self.assertEqual([e['code'] for e in errors], ['schema'])

    def test_date_grouping_and_percentile(self):
        values = [event(str(i), timestamp='2026-12-09T01:00:00Z', level='WARN', duration=i)
                  for i in range(1,21)]
        values += [event('null','2026-12-08T22:00:00Z','ERROR',None)]
        summary=self.stats(values)
        self.assertEqual(summary['count'],21)
        self.assertEqual(summary['by_level'],{'INFO':0,'WARN':20,'ERROR':1})
        self.assertEqual(summary['duration'],{'count':20,'mean_ms':10.5,'p95_ms':19})
        self.assertEqual(summary['by_day'],[{'day':'2026-12-08','count':1},{'day':'2026-12-09','count':20}])

    def test_interval_is_half_open_and_timezone_aware(self):
        rows=[event('a','2026-12-09T00:00:00Z'),event('b','2026-12-09T01:00:00Z'),event('c','2026-12-09T02:00:00Z')]
        self.assertEqual(self.stats(rows,since='2026-12-09T02:00:00+02:00',until='2026-12-09T01:00:00Z')['count'],1)
        for value in ('broken','2026-12-09T00:00:00'):
            with self.subTest(value=value), self.assertRaises(ValueError): self.stats(rows,since=value)

    def cli(self, args=(), body=''):
        return subprocess.run([sys.executable,'-B','-m','eventlog',*args], input=body, text=True,
            encoding='utf-8', capture_output=True, cwd=ROOT, timeout=15)

    def test_cli_stdin_and_strict_partial_output(self):
        body=line(event())+'\n{bad\n'
        normal=self.cli(body=body)
        strict=self.cli(['--strict'],body)
        self.assertEqual(normal.returncode,0,normal.stderr)
        self.assertEqual(strict.returncode,2,strict.stderr)
        self.assertEqual(json.loads(normal.stdout)['count'],1)
        self.assertEqual(json.loads(strict.stdout)['count'],1)
        self.assertEqual(json.loads(strict.stderr),{'source':'<stdin>','line':2,'code':'json'})

    def test_cli_multiple_files_bom_cross_file_dedup_and_csv(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            a=Path(folder)/'a.jsonl'; b=Path(folder)/'b.jsonl'
            a.write_text(line(event())+'\n',encoding='utf-8-sig')
            b.write_text(line(event())+'\n'+line(event('b','2026-12-08T00:00:00Z'))+'\n',encoding='utf-8')
            result=self.cli([str(a),str(b),'--format','csv'])
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.replace('\r\n','\n'),'day,count\n2026-12-08,1\n2026-12-09,1\n')
            self.assertEqual(json.loads(result.stderr),{'source':str(b),'line':1,'code':'duplicate'})

    def test_cli_missing_file_and_bad_filter(self):
        result=self.cli([str(ROOT/'missing.jsonl'),'--strict'])
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertEqual(json.loads(result.stdout)['count'],0)
        self.assertEqual(json.loads(result.stderr)['code'],'read')
        invalid=self.cli(['--since','broken'],line(event()))
        self.assertEqual(invalid.returncode,2)
        self.assertEqual(invalid.stdout,'')
        self.assertEqual(json.loads(invalid.stderr),{'source':'<arguments>','line':0,'code':'time'})

    def test_documentation_and_module_layout(self):
        for name in ('parser.py','stats.py','cli.py','__main__.py','__init__.py'):
            self.assertTrue((ROOT/'eventlog'/name).is_file(),name)
        readme=(ROOT/'README.md').read_text(encoding='utf-8')
        self.assertIn('eventlog',readme)
        self.assertIn('--strict',readme)


if __name__ == '__main__':
    stream=io.StringIO()
    result=unittest.TextTestRunner(stream=stream,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Acceptance))
    print(json.dumps({'passed':result.wasSuccessful(),'tests_run':result.testsRun,
        'failures':[(str(t),msg) for t,msg in result.failures],
        'errors':[(str(t),msg) for t,msg in result.errors], 'detail':stream.getvalue()},ensure_ascii=False))
    raise SystemExit(0 if result.wasSuccessful() else 1)
'''


def prepare(workspace, acceptance_path):
    workspace.mkdir(parents=True, exist_ok=False)
    for name, text in STARTER.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
    acceptance_path.write_text(ACCEPTANCE, encoding='utf-8')
    return TASK
