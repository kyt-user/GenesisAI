"""补充收件箱的恢复、身份校验与写入失败边界；全部使用临时目录。"""

from dataclasses import replace
import hashlib
import io
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from genesisai.core.media.images import prepare_image
from genesisai.core.persistence import steering
from genesisai.shared.context_config import ContextConfig
from genesisai.shared.messages import UserInput


RUN_ID = 'run_0123456789abcdef'
OTHER_RUN_ID = 'run_fedcba9876543210'
SESSION_ID = 'session_0123456789abcdef'


@pytest.fixture
def store(tmp_path):
    return SimpleNamespace(root=tmp_path, id=SESSION_ID)


@pytest.fixture
def picture():
    output = io.BytesIO()
    Image.new('RGB', (30, 20), (10, 80, 160)).save(output, format='PNG')
    return prepare_image(output.getvalue(), '裁剪预览.png', ContextConfig(),
                         crop={'x': 2, 'y': 3, 'width': 20, 'height': 10}, max_side=12)


def inbox_path(store):
    return store.root / 'steering' / store.id / (RUN_ID + '.json')


def saved(store):
    return json.loads(inbox_path(store).read_text(encoding='utf-8'))


def overwrite(store, value):
    inbox_path(store).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')


def test_text_and_frozen_images_survive_restore_without_inline_bytes(store, picture):
    inbox = steering.load_steering_inbox(store)
    assert inbox.run_id is None and not inbox_path(store).exists()
    inbox.bind(RUN_ID)
    text = inbox.submit(UserInput('保留已有修改'), 'text')
    image = inbox.submit(UserInput('参考这张图片', (picture,)), 'image')
    image_only = inbox.submit(UserInput(images=(picture,)), 'image-only')
    value = saved(store)
    raw_image = value['entries'][1]['request']['images'][0]
    assert not {'data', 'original'} & set(raw_image)
    assert raw_image['data_ref'] == hashlib.sha256(picture.data).hexdigest()
    assert raw_image['original_ref'] == hashlib.sha256(picture.original).hexdigest()
    assert raw_image['region'] == [2, 3, 20, 10]
    assert len(list(inbox_path(store).parent.joinpath('images').glob('*.bin'))) == 2
    restored = steering.load_steering_inbox(store, RUN_ID)
    assert restored.peek() == [text, image, image_only]
    assert restored.peek()[1]['request'].images[0].region == (2, 3, 20, 10)
    assert restored.snapshot() == inbox.snapshot()


def test_pending_and_applied_ack_are_durable_and_idempotent(store, monkeypatch):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    inbox.submit(UserInput('第一条'), 'first')
    second = inbox.submit(UserInput('第二条'), 'second')
    inbox.ack(['first'])
    restored = steering.load_steering_inbox(store, RUN_ID)
    assert restored.peek() == [second]
    assert [item['state'] for item in restored.snapshot()['entries']] == ['applied', 'pending']
    writes = []
    original = steering.atomic_json
    monkeypatch.setattr(steering, 'atomic_json', lambda *args: (writes.append(args), original(*args)))
    restored.ack(['first'])
    assert not writes
    with pytest.raises(ValueError, match='不存在'):
        restored.ack(['unknown'])
    restored.ack(['second'])
    assert len(writes) == 1
    assert not steering.load_steering_inbox(store, RUN_ID).peek()


@pytest.mark.parametrize('pending', [False, True])
def test_closed_inbox_loads_without_rebinding_or_new_write(store, monkeypatch, pending):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    receipt = inbox.submit(UserInput('终止前收到的补充'), 'retained')
    if pending:
        inbox.close()
    else:
        inbox.ack(['retained'])
        assert inbox.seal_if_empty()
    before = inbox_path(store).read_bytes()

    def forbidden_write(*args):
        pytest.fail('加载已存在的收件箱不能重新绑定或写入')

    monkeypatch.setattr(steering, 'atomic_json', forbidden_write)
    restored = steering.load_steering_inbox(store, RUN_ID)
    assert restored.closed and restored.run_id == RUN_ID
    assert restored.snapshot() == inbox.snapshot()
    assert restored.peek() == ([receipt] if pending else [])
    with pytest.raises(ValueError, match='结束'):
        restored.submit(UserInput('不能绕过已终止任务'), 'later')
    assert inbox_path(store).read_bytes() == before


@pytest.mark.parametrize('field,value', [
    ('session_id', 'session_fedcba9876543210'),
    ('run_id', OTHER_RUN_ID), ('schema_version', True), ('schema_version', 2),
])
def test_restored_identity_and_version_must_match(store, field, value):
    steering.load_steering_inbox(store, RUN_ID)
    record = saved(store)
    record[field] = value
    overwrite(store, record)
    before = inbox_path(store).read_bytes()
    with pytest.raises(ValueError, match='不一致'):
        steering.load_steering_inbox(store, RUN_ID)
    assert inbox_path(store).read_bytes() == before


@pytest.mark.parametrize('run_id', ['', 'run_bad', '../escape', 'run_0123456789ABCDEF', 1])
def test_invalid_run_names_cannot_select_a_path_or_bind(store, run_id):
    with pytest.raises(ValueError):
        steering.load_steering_inbox(store, run_id)
    inbox = steering.load_steering_inbox(store)
    with pytest.raises(ValueError):
        inbox.bind(run_id)
    assert inbox.run_id is None
    assert not (store.root / 'steering').exists()


def test_other_run_binding_and_unsafe_session_name_are_rejected(store):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    with pytest.raises(ValueError):
        inbox.bind(OTHER_RUN_ID)
    store.id = '../outside'
    with pytest.raises(ValueError, match='会话编号'):
        steering.load_steering_inbox(store, RUN_ID)


@pytest.mark.parametrize('operation', ['bind', 'text', 'image', 'ack', 'seal', 'close'])
def test_failed_atomic_json_never_publishes_a_receipt_or_changed_state(store, picture, monkeypatch, operation):
    inbox = steering.load_steering_inbox(store)
    if operation != 'bind':
        inbox.bind(RUN_ID)
    if operation in {'ack', 'close'}:
        inbox.submit(UserInput('仍未应用'), 'pending')
    before = inbox.snapshot()
    before_bytes = inbox_path(store).read_bytes() if inbox_path(store).exists() else None
    original_replace = steering.os.replace

    def fail_json_replace(source, target):
        if str(target).endswith('.json'):
            raise OSError('模拟原子提交失败')
        return original_replace(source, target)

    monkeypatch.setattr(steering.os, 'replace', fail_json_replace)
    with pytest.raises(OSError, match='原子提交失败'):
        if operation == 'bind':
            inbox.bind(RUN_ID)
        elif operation == 'text':
            inbox.submit(UserInput('未成功接收'), 'new')
        elif operation == 'image':
            inbox.submit(UserInput(images=(picture,)), 'new')
        elif operation == 'ack':
            inbox.ack(['pending'])
        elif operation == 'seal':
            inbox.seal_if_empty()
        else:
            inbox.close()
    assert inbox.snapshot() == before
    assert not list(store.root.rglob('*.tmp'))
    if before_bytes is None:
        assert not inbox_path(store).exists()
    else:
        assert inbox_path(store).read_bytes() == before_bytes
        assert steering.load_steering_inbox(store, RUN_ID).snapshot() == before


def test_failed_image_blob_commit_does_not_accept_message(store, picture, monkeypatch):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    before = inbox_path(store).read_bytes()

    def fail_replace(*args):
        raise OSError('模拟图片提交失败')

    monkeypatch.setattr(steering.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='图片提交失败'):
        inbox.submit(UserInput(images=(picture,)), 'image')
    assert not inbox.peek()
    assert inbox_path(store).read_bytes() == before
    assert not list(store.root.rglob('*.bin'))
    assert not list(store.root.rglob('*.tmp'))


@pytest.mark.parametrize('corruption', ['missing', 'bad_hash', 'bad_reference'])
def test_corrupt_image_blob_is_explicit_and_preserves_inbox(store, picture, corruption):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    inbox.submit(UserInput(images=(picture,)), 'image')
    record = saved(store)
    raw = record['entries'][0]['request']['images'][0]
    path = inbox_path(store).parent / 'images' / (raw['data_ref'] + '.bin')
    if corruption == 'missing':
        path.unlink()
    elif corruption == 'bad_hash':
        path.write_bytes(b'corrupt fixture')
    else:
        raw['data_ref'] = '../other-file'
        overwrite(store, record)
    before = inbox_path(store).read_bytes()
    with pytest.raises(ValueError, match='补充图片'):
        steering.load_steering_inbox(store, RUN_ID)
    assert inbox_path(store).read_bytes() == before
    if corruption == 'bad_hash':
        assert path.read_bytes() == b'corrupt fixture'
        with pytest.raises(ValueError, match='存储损坏'):
            inbox.submit(UserInput('再次携带相同图', (picture,)), 'new')
        assert len(inbox.peek()) == 1


@pytest.mark.parametrize('changes', [
    {'width': True}, {'height': 0}, {'name': ''}, {'name': 'x' * 201},
    {'original_mime_type': []}, {'original_mime_type': 'text/plain'},
    {'data': bytearray(b'not frozen')}, {'original': b''},
    {'region': [2, 3, 20, 10]}, {'region': (2, 3, 40, 10)},
    {'max_side': 0}, {'width': 99},
])
def test_invalid_attachment_is_not_accepted(store, picture, changes):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    before = inbox_path(store).read_bytes()
    with pytest.raises(ValueError, match='补充图片'):
        inbox.submit(UserInput(images=(replace(picture, **changes),)), 'invalid')
    assert not inbox.peek()
    assert inbox_path(store).read_bytes() == before


@pytest.mark.parametrize('case', [
    'top_list', 'extra_top', 'missing_top', 'entries_object', 'closed_number',
    'duplicate_id', 'state_object', 'unknown_state', 'extra_request',
    'text_number', 'images_object', 'empty_request', 'extra_image', 'bad_image_size',
    'region_number', 'region_bounds',
])
def test_malformed_snapshot_is_rejected_without_repair(store, picture, case):
    inbox = steering.load_steering_inbox(store, RUN_ID)
    inbox.submit(UserInput('已有补充', (picture,)), 'first')
    record = saved(store)
    entry = record['entries'][0]
    request = entry['request']
    image = request['images'][0]
    if case == 'top_list':
        record = []
    elif case == 'extra_top':
        record['unknown'] = 1
    elif case == 'missing_top':
        del record['closed']
    elif case == 'entries_object':
        record['entries'] = {}
    elif case == 'closed_number':
        record['closed'] = 1
    elif case == 'duplicate_id':
        record['entries'].append(entry.copy())
    elif case == 'state_object':
        entry['state'] = {}
    elif case == 'unknown_state':
        entry['state'] = 'queued'
    elif case == 'extra_request':
        request['unknown'] = 1
    elif case == 'text_number':
        request['text'] = 1
    elif case == 'images_object':
        request['images'] = {}
    elif case == 'empty_request':
        request.update(text='  ', images=[])
    elif case == 'extra_image':
        image['unknown'] = 1
    elif case == 'bad_image_size':
        image['width'] = False
    elif case == 'region_number':
        image['region'] = 1
    else:
        image['region'] = [2, 3, 200, 100]
    overwrite(store, record)
    before = inbox_path(store).read_bytes()
    with pytest.raises(ValueError):
        steering.load_steering_inbox(store, RUN_ID)
    assert inbox_path(store).read_bytes() == before


@pytest.mark.parametrize('raw', [b'{', b'\xff'])
def test_invalid_json_is_reported_without_overwriting_original(store, raw):
    steering.load_steering_inbox(store, RUN_ID)
    inbox_path(store).write_bytes(raw)
    with pytest.raises(ValueError, match='格式损坏'):
        steering.load_steering_inbox(store, RUN_ID)
    assert inbox_path(store).read_bytes() == raw
