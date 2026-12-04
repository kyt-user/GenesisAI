"""独立保存当前运行的补充收件箱，不让终端线程改写会话事务。"""

from dataclasses import fields
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from genesisai.core.persistence.files import atomic_json
from genesisai.shared.messages import ImageAttachment, UserInput
from genesisai.shared.run_control import SteeringInbox


_IMAGE_FIELDS = {field.name for field in fields(ImageAttachment)} - {'data', 'original'}


def _object(value, keys, label):
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError(f'补充{label}字段无效')
    return value


def _session_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'session_[a-f0-9]{16}', value):
        raise ValueError('补充消息的会话编号无效')
    return value


def _run_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'run_[a-f0-9]{16}', value):
        raise ValueError('补充消息的运行编号无效')
    return value


def _validate_image(image):
    """存储边界只接受已冻结的附件和完整元数据，不重新编码原图。"""
    if (not isinstance(image, ImageAttachment)
            or not isinstance(image.name, str) or not image.name or len(image.name) > 200
            or not isinstance(image.original_mime_type, str)
            or image.original_mime_type not in {'image/png', 'image/jpeg', 'image/webp'}
            or any(type(getattr(image, key)) is not int or getattr(image, key) < 1
                   for key in ('width', 'height', 'original_width', 'original_height', 'max_side'))
            or any(type(getattr(image, key)) is not bytes or not getattr(image, key)
                   for key in ('data', 'original'))):
        raise ValueError('补充图片附件无效')
    region = image.region
    if region is not None and (not isinstance(region, tuple) or len(region) != 4
            or any(type(value) is not int for value in region)
            or min(region[:2]) < 0 or min(region[2:]) < 1
            or region[0] + region[2] > image.original_width
            or region[1] + region[3] > image.original_height):
        raise ValueError('补充图片裁剪范围无效')
    width, height = region[2:] if region is not None else (image.original_width, image.original_height)
    if image.width > min(width, image.max_side) or image.height > min(height, image.max_side):
        raise ValueError('补充图片预览尺寸无效')


def _write_blob(directory, data):
    """附件使用内容哈希保存，收件箱只记录引用，不内嵌图片字节。"""
    digest = hashlib.sha256(data).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (digest + '.bin')
    if path.exists():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError('补充图片存储损坏，原文件已保留')
        return digest
    descriptor, temporary = tempfile.mkstemp(dir=directory, suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return digest


def _read_blob(directory, digest):
    if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
        raise ValueError('补充图片引用无效')
    try:
        data = (directory / (digest + '.bin')).read_bytes()
    except OSError as exc:
        raise ValueError('补充图片缺失或无法读取，收件箱已保留') from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('补充图片校验失败，原文件已保留')
    return data


def load_steering_inbox(store, run_id=None):
    """无运行编号时创建待绑定收件箱；指定编号时恢复同一逻辑运行。"""
    session_id = _session_name(store.id)
    root = store.root / 'steering' / session_id
    blobs = root / 'images'

    def persist(snapshot):
        identity = _run_name(snapshot['run_id'])
        entries = []
        for item in snapshot['entries']:
            request = item['request']
            images = []
            for image in request.images:
                _validate_image(image)
                value = {name: getattr(image, name) for name in sorted(_IMAGE_FIELDS)}
                value.update(data_ref=_write_blob(blobs, image.data), original_ref=_write_blob(blobs, image.original))
                images.append(value)
            entries.append({**item, 'request': {'text': request.text, 'images': images}})
        atomic_json(root / (identity + '.json'), {
            'schema_version': 1, 'session_id': session_id, **snapshot, 'entries': entries,
        })

    initial = None
    if run_id is not None:
        path = root / (_run_name(run_id) + '.json')
        if path.exists():
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise ValueError('补充收件箱格式损坏，原文件已保留') from exc
            _object(value, {'schema_version', 'session_id', 'run_id', 'closed', 'entries'}, '收件箱')
            if (type(value['schema_version']) is not int or value['schema_version'] != 1
                    or value['session_id'] != session_id or value['run_id'] != run_id):
                raise ValueError('补充收件箱与当前会话或运行不一致')
            if not isinstance(value['entries'], list):
                raise ValueError('补充收件箱条目无效')
            entries = []
            for item in value['entries']:
                _object(item, {'id', 'state', 'request'}, '消息条目')
                if not isinstance(item['state'], str):
                    raise ValueError('补充消息状态无效')
                request = _object(item['request'], {'text', 'images'}, '请求')
                if not isinstance(request['text'], str) or not isinstance(request['images'], list):
                    raise ValueError('补充请求文字或图片列表无效')
                images = []
                for raw in request['images']:
                    raw = dict(_object(raw, _IMAGE_FIELDS | {'data_ref', 'original_ref'}, '图片'))
                    data = _read_blob(blobs, raw.pop('data_ref'))
                    original = _read_blob(blobs, raw.pop('original_ref'))
                    if raw['region'] is not None:
                        if not isinstance(raw['region'], list):
                            raise ValueError('补充图片裁剪范围无效')
                        raw['region'] = tuple(raw['region'])
                    attachment = ImageAttachment(**raw, data=data, original=original)
                    _validate_image(attachment)
                    images.append(attachment)
                entries.append({**item, 'request': UserInput(request['text'], tuple(images))})
            initial = {key: value[key] for key in ('run_id', 'closed')}
            initial['entries'] = entries
    inbox = SteeringInbox(persist=persist, initial=initial)
    if run_id is not None and initial is None:
        inbox.bind(run_id)
    return inbox
