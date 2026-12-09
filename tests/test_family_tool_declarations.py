"""文档、媒体和小说声明通过真实工具工作进程完成正负链路。"""
import importlib
from pathlib import Path
import shutil

import pytest

from genesisai.core.extensions.tools.media import helpers as media
from genesisai.shared.security import ToolError
from test_upgrade_p2_p6 import execute, runtime_for


FAMILIES = {
    'office': ('docx_create', 'docx_read', 'docx_edit', 'xlsx_create', 'xlsx_read', 'xlsx_edit',
               'pptx_create', 'pptx_read', 'pdf_create', 'pdf_read', 'pdf_ocr'),
    'media': ('media_probe', 'media_audio', 'video_frames', 'audio_transcribe'),
    'novel': ('chapter_list', 'chapter_read', 'chapter_outline', 'consistency_check'),
}


def definition(name):
    family = next(family for family, names in FAMILIES.items() if name in names)
    return importlib.import_module(f'genesisai.core.extensions.tools.{family}.{name}.tool').TOOL


@pytest.fixture
def family_runtime(tmp_path):
    workspace, output, store, runtime = runtime_for(tmp_path)
    try:
        yield workspace, output, store, runtime
    finally:
        runtime.close()


def completed(runtime, name, arguments, ident):
    """读取同一持久作业直至结束，断言工作进程未把错误当成成功。"""
    result = execute(runtime, name, arguments, ident)
    assert result['ok'], result
    payload = result['data']
    if 'job_id' not in payload:
        return payload
    for attempt in range(4):
        result = execute(runtime, 'read_job', {'job_id': payload['job_id'], 'wait_seconds': 30}, f'{ident}_collect_{attempt}')
        assert result['ok'], result
        data = result['data']
        if data.get('status') == 'completed':
            assert not data.get('error'), data
            return data['result']
        assert data.get('status') not in {'failed', 'cancelled', 'interrupted'}, data
    pytest.fail(f'{name} 未在测试期限内完成')


def test_all_family_tools_have_one_declaration_and_no_old_contract():
    for names in FAMILIES.values():
        for name in names:
            declared = definition(name)
            folder = Path(importlib.import_module(declared.handler.__module__).__file__).parent
            assert declared.name == name
            assert not any((folder / old).exists() for old in ('tool.yaml', 'spec.py', 'implementation.py'))
            assert declared.parameters['additionalProperties'] is False
            assert declared.result_schema['additionalProperties'] is False
    assert definition('docx_read').bind({'path': 'x.docx'})['limit'] == 100
    assert definition('audio_transcribe').bind({'path': 'x.wav'})['duration_seconds'] == 60
    assert definition('chapter_list').bind({}) == {'path': '.', 'glob': '**/*'}


@pytest.mark.parametrize(('name', 'arguments'), [
    ('pptx_create', {'path': 'a.pptx', 'slides': [{'bullets': ['缺少标题']}]}),
    ('pptx_create', {'path': 'a.pptx', 'slides': [{'title': '甲', 'layout': '未声明'}]}),
    ('xlsx_create', {'path': 'a.xlsx', 'sheets': {'数据': [['甲', {'非法': '对象'}]]}}),
    ('xlsx_edit', {'source': 'a.xlsx', 'path': 'b.xlsx', 'cells': {'数据!A1': []}}),
    ('docx_create', {'path': 'a.docx', 'paragraphs': [False]}),
    ('docx_read', {'path': 'a.docx', 'offset': True}),
    ('media_audio', {'path': 'a.wav', 'output': 'b.wav', 'duration_seconds': 0}),
    ('video_frames', {'path': 'a.mp4', 'output_prefix': 'frame', 'count': 17}),
    ('chapter_read', {'path': 'a.md', 'offset': -1}),
    ('consistency_check', {'path': 'a.md', 'fact_limit': 1001}),
])
def test_typed_invalid_arguments_are_rejected_before_worker(family_runtime, name, arguments):
    _, output, store, runtime = family_runtime
    result = execute(runtime, name, arguments, 'invalid_family_input')
    assert not result['ok'] and result['error']['code'] == 'validation_error', result
    assert result['error']['execution_state'] == 'not_started'
    assert store.record.calls['invalid_family_input']['executed'] is False
    assert not output.exists() or not list(output.iterdir())


@pytest.mark.parametrize(('kind', 'create_args', 'read_args', 'text'), [
    ('docx', {'title': '迁移验证', 'paragraphs': ['正文甲乙丙丁']}, {'section': 'paragraphs'}, '正文甲乙丙丁'),
    ('xlsx', {'sheets': {'数据': [['正文甲乙丙丁', 7, None], ['公式', '=1+2', True]]}}, {'sheet': '数据'}, '正文甲乙丙丁'),
    ('pptx', {'slides': [{'title': '迁移验证'}, {'title': '第二页', 'bullets': ['正文甲乙丙丁']}]}, {}, '正文甲乙丙丁'),
    ('pdf', {'lines': ['正文甲乙丙丁', '中文分页与哈希验证']}, {}, '正文甲乙丙丁'),
])
def test_office_create_read_and_resume_through_worker(family_runtime, kind, create_args, read_args, text):
    _, output, store, runtime = family_runtime
    created = completed(runtime, kind + '_create', {'path': 'created.' + kind, **create_args}, 'make')
    assert created['verified'] and created['before_sha256'] is None
    assert Path(created['path']) == output / ('created.' + kind)
    assert created['artifact_refs'][0] in store.record.artifacts
    page = completed(runtime, kind + '_read', {'path': created['path'], 'max_chars': 3, **read_args}, 'first')
    pages = [page]
    while page['next']:
        page = completed(runtime, kind + '_read', page['next'], f'page_{len(pages)}')
        pages.append(page)
    joined = ''.join(item['text'] for page in pages for item in page['items'])
    assert text in joined and len(pages) > 1
    assert all(page['sha256'] == created['sha256'] for page in pages)
    assert all(page['source_ref'] in store.record.sources for page in pages)
    assert pages[-1]['coverage']['end_reached']
    denied = execute(runtime, kind + '_create', {'path': 'created.' + kind, **create_args}, 'overwrite_denied')
    assert not denied['ok'] and denied['error']['code'] == 'target_exists', denied


@pytest.mark.parametrize('kind', ['docx', 'xlsx'])
def test_office_edit_copies_original_and_validates_result(family_runtime, kind):
    _, _, _, runtime = family_runtime
    content = {'paragraphs': ['原文']} if kind == 'docx' else {'sheets': {'数据': [['原文', '应清空']]}}
    original = completed(runtime, kind + '_create', {'path': 'original.' + kind, **content}, 'original')
    original_bytes = Path(original['path']).read_bytes()
    changes = {'find': '原文', 'replace': '更新'} if kind == 'docx' else {'cells': {'数据!A1': '更新', '数据!B1': None}}
    changed = completed(runtime, kind + '_edit', {'source': original['path'], 'path': 'edited.' + kind, **changes}, 'edit')
    read_options = {} if kind == 'docx' else {'sheet': '数据'}
    page = completed(runtime, kind + '_read', {'path': changed['path'], **read_options}, 'edited_read')
    assert '更新' in ''.join(item['text'] for item in page['items'])
    assert '应清空' not in ''.join(item['text'] for item in page['items'])
    assert Path(original['path']).read_bytes() == original_bytes


def test_novel_family_through_worker(family_runtime):
    workspace, _, store, runtime = family_runtime
    (workspace / 'chapter1.md').write_text('# 起点\nAlice is 20 years old.\n', encoding='utf-8')
    (workspace / 'chapter2.md').write_text('# 后来\nAlice is 25 years old.\n', encoding='utf-8')
    listing = completed(runtime, 'chapter_list', {}, 'list')
    assert listing['chapter_count'] == 2
    read = completed(runtime, 'chapter_read', {'path': 'chapter1.md', 'limit': 3}, 'read')
    assert read['next_offset'] == 3 and read['truncated']
    outline = completed(runtime, 'chapter_outline', {'path': 'chapter1.md'}, 'outline')
    assert outline['source_refs'][0] in store.record.sources
    checked = completed(runtime, 'consistency_check', {'path': 'chapter2.md', 'fact_limit': 1}, 'check')
    assert checked['next_fact_offset'] == 1
    assert {item['value'] for item in checked['potential_differences'][0]['evidence']} == {'20', '25'}


def test_media_metadata_frames_and_audio_through_worker(family_runtime):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('需要本地 FFmpeg 与 FFprobe')
    workspace, _, store, runtime = family_runtime
    source = workspace / 'clip.mp4'
    media.run('ffmpeg', ['-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=160x120:r=10',
        '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=16000', '-t', '1', '-c:v', 'mpeg4', '-c:a', 'aac', str(source)])
    probe = completed(runtime, 'media_probe', {'path': 'clip.mp4'}, 'probe')
    assert {item['codec_type'] for item in probe['streams']} == {'audio', 'video'}
    frames = completed(runtime, 'video_frames', {'path': 'clip.mp4', 'output_prefix': 'frame'}, 'frames')
    assert frames['frames'][0]['format'] == 'png' and frames['frames'][0]['width'] > 0
    audio = completed(runtime, 'media_audio', {'path': 'clip.mp4', 'output': 'audio.wav', 'duration_seconds': .5}, 'audio')
    assert audio['sample_rate'] == 16000 and audio['source_ref'] in store.record.sources
    assert audio['artifact_refs'][0] in store.record.artifacts


def test_ocr_exclusive_source_is_checked_before_execution():
    ocr = definition('pdf_ocr')
    for arguments in ({}, {'path': 'a.pdf', 'source_ref': 'src_abcd'}):
        with pytest.raises(ToolError, match='必须且只能'):
            ocr.bind(arguments)


@pytest.mark.parametrize(('name', 'path'), [('pdf_ocr', 'scan.pdf'), ('audio_transcribe', 'speech.wav')])
def test_optional_engine_absence_is_explicit_through_runtime(family_runtime, name, path):
    _, _, store, runtime = family_runtime
    reason = runtime.registry.get(name).spec.unavailable_reason()
    if reason is None:
        pytest.skip('本机已安装该引擎，缺依赖路径不适用；由实际引擎专项覆盖')
    result = execute(runtime, name, {'path': path}, 'missing_engine')
    assert not result['ok'] and result['error']['code'] == 'tool_unavailable', result
    assert 'genesisai[' in result['error']['message']
    assert result['error']['execution_state'] == 'not_started'
    assert store.record.calls['missing_engine']['executed'] is False


def test_invalid_service_output_fails_declared_result(family_runtime, monkeypatch):
    _, _, _, runtime = family_runtime
    declared = definition('chapter_list')
    service = importlib.import_module(declared.handler.__module__.rsplit('.', 1)[0] + '.service').Service
    monkeypatch.setattr(service, 'execute', lambda *_: {'chapter_count': '错误类型', 'total_words': 0, 'chapters': [], 'text': ''})
    with pytest.raises(ToolError, match='返回值不符合'):
        declared.implementation().execute(runtime.context, {})
