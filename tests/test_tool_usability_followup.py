"""通过真实工具执行和独立作业验证可用性审计中的恢复链路。"""

import json
import sys
import threading

import pytest

from genesisai.core.extensions.tools.filesystem import staged_edit
from genesisai.core.jobs import input_channel
from genesisai.core.jobs.stream_output import StreamOutput
from genesisai.core.state.io_journal import IOJournal
from genesisai.shared.security import ToolError
from test_acceptance import call, env


@pytest.fixture(autouse=True)
def close_runtime(env):
    yield
    env[3].close()


def test_missing_batch_reports_exact_request_before_reading(env):
    _, _, store, runtime = env
    before = dict(store.record.sources)
    result = runtime.execute(call('read_files', {'paths': ['note.md', 'missing.txt']}))
    assert not result['ok'], result
    assert result['error']['code'] == 'file_not_found'
    assert '2/2' in result['error']['message']
    assert result['data']['failed_index'] == 1
    assert result['data']['failed_request']['path'] == 'missing.txt'
    assert result['data']['files'] == []
    assert result['data']['unattempted'] == [{'path': 'note.md'}, {'path': 'missing.txt'}]
    assert store.record.sources == before


def test_create_scope_and_preview_are_explicit(env):
    inputs, output, _, runtime = env
    for scope, name, expected in [(None, 'artifact.txt', output), ('workspace', 'source.txt', inputs)]:
        args = {'operation': 'create', 'path': name, 'content': '中文产物'}
        if scope:
            args['scope'] = scope
        result = runtime.execute(call('editor', args, name))
        assert result['ok'], result
        assert result['data']['path'] == str(expected / name)
        assert (expected / name).read_text(encoding='utf-8') == '中文产物'
    result = runtime.execute(call('editor', {'operation': 'replace', 'path': 'source.txt',
        'scope': 'workspace', 'old_text': '中文', 'new_text': '测试'}, 'invalid_scope'))
    assert not result['ok'] and result['error']['code'] == 'validation_error'
    assert (inputs / 'source.txt').read_text(encoding='utf-8') == '中文产物'


@pytest.mark.parametrize('text,count', [('其他正文', 0), ('needle and needle', 2), ('needle' * 6, 6)])
def test_replace_conflict_counts_matches_across_chunks(tmp_path, monkeypatch, text, count):
    target = tmp_path / 'target.txt'
    target.write_text(text, encoding='utf-8')
    monkeypatch.setattr(staged_edit, 'CHUNK', 7)
    with pytest.raises(ToolError) as caught:
        staged_edit.stage(target, operation='replace', old_text='needle', new_text='new')
    assert f'匹配 {count} 次' in str(caught.value)
    assert target.read_text(encoding='utf-8') == text


def test_patch_format_hint_then_successful_retry(env):
    inputs, _, _, runtime = env
    (inputs / 'patch.txt').write_text('旧行\n', encoding='utf-8')
    bad = runtime.execute(call('editor', {'operation': 'patch', 'path': 'patch.txt',
        'patch': '@@\n-旧行\n+新行\n'}, 'bad_patch'))
    assert not bad['ok'] and bad['error']['code'] == 'invalid_patch', bad
    assert '第 1 行' in bad['error']['message'] and '@@ -1,1 +1,1 @@' in bad['error']['message']
    good = runtime.execute(call('editor', {'operation': 'patch', 'path': 'patch.txt',
        'patch': '@@ -1,1 +1,1 @@\n-旧行\n+新行\n'}, 'good_patch'))
    assert good['ok'], good
    assert (inputs / 'patch.txt').read_text(encoding='utf-8') == '新行\n'


def test_large_read_preserves_direct_continuation_and_archive(env):
    inputs, _, _, runtime = env
    body = '分页中文正文' * 8000
    (inputs / 'large.txt').write_text(body, encoding='utf-8')
    request = call('read_files', {'path': 'large.txt', 'limit': 30000, 'max_output_chars': 30000})
    result = runtime.execute(request)
    assert result['ok'], result
    projection = json.loads(runtime.model_content(request, result))
    assert projection['truncated']
    assert projection['data']['remaining_requests'] == result['data']['remaining_requests']
    assert projection['continuation']['tool'] == 'memory_read'
    following = runtime.execute(call('read_files', {'files': projection['data']['remaining_requests']}, 'next_page'))
    assert following['ok'], following
    assert following['data']['files'][0]['offset'] == 30000
    assert result['data']['files'][0]['text'] + following['data']['files'][0]['text'] == body
    archived = runtime.execute(call('memory_read', projection['continuation']['arguments'], 'archive'))
    assert archived['ok'], archived


@pytest.mark.parametrize('encoding', ['utf-8', 'gbk'])
def test_command_chinese_output_is_retrievable_without_reexecution(env, encoding):
    inputs, _, _, runtime = env
    runtime.recover_tools(['run_commands'])
    program = "import sys;sys.stdout.buffer.write('中文输出\\n'.encode(%r));sys.exit(3)" % encoding
    result = runtime.execute(call('run_commands', {'command': [sys.executable, '-c', program],
        'cwd': str(inputs), 'write_paths': [], 'output_encoding': encoding}))
    assert result['ok'], result
    assert result['data']['status'] == 'failed' and result['data']['passed'] is False
    assert '中文输出' in result['data']['stdout']
    read = runtime.execute(call('read_job', {'job_id': result['data']['job_id'], 'limit': 100}, 'read_output'))
    assert read['ok'] and '中文输出' in read['data']['text']
    assert read['data']['output_encoding'] == encoding
    assert not read['data'].get('decoding_warnings')


def test_python_default_stdout_is_utf8(env):
    inputs, _, _, runtime = env
    runtime.recover_tools(['run_commands'])
    result = runtime.execute(call('run_commands', {'command': [sys.executable, '-c',
        "import sys;print(sys.stdout.encoding);print('默认中文')"], 'cwd': str(inputs), 'write_paths': []}))
    assert result['ok'], result
    assert result['data']['status'] == 'succeeded'
    assert 'utf-8' in result['data']['stdout'].lower() and '默认中文' in result['data']['stdout']


def test_explicit_python_encoding_mapping_takes_precedence(env, monkeypatch):
    inputs, _, _, runtime = env
    monkeypatch.setenv('GENESIS_FIXTURE_OUTPUT_CODEC', 'gbk')
    runtime.recover_tools(['run_commands'])
    result = runtime.execute(call('run_commands', {'command': [sys.executable, '-c', "print('显式中文')"],
        'cwd': str(inputs), 'write_paths': [], 'output_encoding': 'gbk',
        'env_from': {'PYTHONIOENCODING': 'GENESIS_FIXTURE_OUTPUT_CODEC'}}))
    assert result['ok'], result
    assert '显式中文' in result['data']['stdout']
    assert not result['data'].get('decoding_warnings')


def test_result_and_read_job_never_split_utf8_at_page_end(env):
    inputs, _, _, runtime = env
    job = runtime.jobs.start([sys.executable, '-c', "print('中文中文',end='')"], str(inputs), write_paths=[])
    runtime.jobs.wait(job['job_id'], 15)
    result = runtime.jobs.result(job['job_id'], limit=4)
    assert result['stdout'] == '中文' and result['truncated']
    first = runtime.jobs.output(job['job_id'], limit=4)
    assert first['text'] == '中文' and first['next_offset'] == 6
    second = runtime.jobs.output(job['job_id'], offset=first['next_offset'], limit=4)
    assert second['text'] == '中文' and not second['more']


def test_invalid_bytes_are_preserved_with_visible_diagnostic(env):
    inputs, _, _, runtime = env
    runtime.recover_tools(['run_commands'])
    result = runtime.execute(call('run_commands', {'command': [sys.executable, '-c',
        "import sys;sys.stdout.buffer.write(b'prefix\\x80suffix')"], 'cwd': str(inputs), 'write_paths': []}))
    assert result['ok'], result
    assert result['data']['stdout'] == 'prefix\\x80suffix'
    assert result['data']['decoding_warnings'][0]['first_invalid_bytes_hex'] == '80'
    read = runtime.execute(call('read_job', {'job_id': result['data']['job_id']}, 'read_invalid'))
    assert read['data']['text'] == 'prefix\\x80suffix'
    assert read['data']['decoding_warnings'] == result['data']['decoding_warnings']


def test_incremental_gbk_and_utf8_errors_keep_chunk_boundaries():
    stream = StreamOutput(lambda text: text, encoding='gbk')
    raw = '中文'.encode('gbk')
    assert stream.feed(raw[:1]) == ''
    assert stream.feed(raw[1:3]) == '中'
    assert stream.feed(raw[3:], final=True) == '文'
    damaged = StreamOutput(lambda text: text)
    assert damaged.feed(b'\xe4') == ''
    assert damaged.feed(b'\x80x') == '\\xe4\\x80x'
    assert damaged.decode_errors == 1


@pytest.mark.parametrize('encoding,interaction', [('not-a-codec', None), ('base64_codec', None), ('gbk', {'mode': 'pty'})])
def test_invalid_output_encoding_is_rejected_before_submission(env, encoding, interaction):
    inputs, _, _, runtime = env
    runtime.recover_tools(['run_commands'])
    args = {'command': [sys.executable, '-c', 'print(1)'], 'cwd': str(inputs), 'output_encoding': encoding}
    if interaction:
        args['interaction'] = interaction
    result = runtime.execute(call('run_commands', args))
    assert not result['ok'] and result['error']['code'] == 'validation_error', result
    assert not list(runtime.jobs.root.glob('job_*'))


def test_input_connect_failure_does_not_offer_nonexistent_receipt(monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError('连接不可用')
    monkeypatch.setattr(input_channel, 'Client', unavailable)
    state = {'lock': threading.Lock(), 'abandoned': False, 'committed': False, 'connection': None}
    with pytest.raises(ToolError) as caught:
        input_channel._submit({'address': 'fixture', 'family': 'AF_UNIX', 'key': '00' * 32},
                              {'input_id': 'input_not_created'}, state)
    assert caught.value.executed is False
    assert 'input_not_created' not in str(caught.value)
    assert '未创建输入回执' in str(caught.value) and 'control_ready' in str(caught.value)


def test_status_only_job_read_rejects_ineffective_page_parameters(env):
    result = env[3].execute(call('read_job', {'job_id': 'job_fixture', 'output': False, 'limit': 100}))
    assert not result['ok'] and result['error']['code'] == 'validation_error'
    assert 'offset/limit' in result['error']['message']


def test_batch_patch_failure_identifies_item_and_leaves_first_file_unchanged(env):
    inputs, _, _, runtime = env
    target = inputs / 'first.txt'
    target.write_text('旧行\n', encoding='utf-8')
    patch = '@@ -1,1 +1,1 @@\n-旧行\n+新行\n'
    result = runtime.execute(call('editor', {'operation': 'patch', 'patches': [
        {'path': 'first.txt', 'patch': patch}, {'path': 'missing.txt', 'patch': patch}]}))
    assert not result['ok'], result
    assert '第 2/2 项' in result['error']['message'] and 'missing.txt' in result['error']['message']
    assert '整批尚未写入' in result['error']['message']
    assert target.read_text(encoding='utf-8') == '旧行\n'


def test_wrong_encoding_hides_known_secret_and_following_chunks():
    secret = 'FIXTURE-中文-SECRET-837'
    redactor = object.__new__(IOJournal)
    redactor._secrets = {secret}
    stream = StreamOutput(redactor.clean)
    assert stream.feed(b'FIXTURE-') == ''
    assert '隐藏' in stream.feed('中文'.encode('gbk'))
    assert stream.feed(b'-SECRET-837\nlater-output', final=True) == ''
    assert stream.suppressed and stream.first_invalid_bytes is None


def test_command_wrong_encoding_never_publishes_reversible_secret(env, monkeypatch):
    inputs, _, _, runtime = env
    secret = 'FIXTURE-中文-SECRET-837'
    monkeypatch.setenv('GENESIS_FIXTURE_SECRET_VALUE', secret)
    runtime.recover_tools(['run_commands'])
    command = [sys.executable, '-c', "import os,sys;sys.stdout.buffer.write(os.environ['SAMPLE_VALUE'].encode('gbk'))"]
    result = runtime.execute(call('run_commands', {'command': command, 'cwd': str(inputs), 'write_paths': [],
        'env_from': {'SAMPLE_VALUE': 'GENESIS_FIXTURE_SECRET_VALUE'}, 'output_encoding': 'utf-8'}))
    assert result['ok'], result
    assert '隐藏' in result['data']['stdout']
    warning = result['data']['decoding_warnings'][0]
    assert warning['sensitive_output_hidden'] and 'first_invalid_bytes_hex' not in warning
    serialized = json.dumps(result, ensure_ascii=False)
    assert secret not in serialized
    assert secret.encode('gbk').decode('utf-8', errors='backslashreplace') not in serialized
    assert secret.encode('gbk').hex() not in serialized
    read = runtime.execute(call('read_job', {'job_id': result['data']['job_id']}, 'read_hidden'))
    assert read['data']['text'] == result['data']['stdout']
