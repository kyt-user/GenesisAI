"""公开模型资料目录，更新时无需发布新的应用版本。"""

from functools import lru_cache
import json
import math
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
import time

import httpx

from genesisai.shared.paths import application_home


CATALOG_URL = 'https://models.dev/api.json'
SNAPSHOT_PATH = Path(__file__).with_name('models.dev.json')
OFFLINE_ENV = 'GENESISAI_MODEL_CATALOG_OFFLINE'
MAX_BYTES = 16 * 1024 * 1024
REFRESH_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 5 * 60


def normalize_catalog(data):
    """仅保留需要的模型资料；缺失的输入输出类型信息保持未知。"""
    if not isinstance(data, dict) or not data:
        raise ValueError('Model catalog must contain providers')
    providers = {}
    for provider_id, provider in data.items():
        if not isinstance(provider_id, str) or not provider_id or not isinstance(provider, dict):
            raise ValueError('Invalid model catalog provider')
        models = provider.get('models')
        if not isinstance(models, dict):
            raise ValueError('Model catalog provider has no model map')
        cleaned = {'id': provider_id, 'name': provider.get('name', provider_id), 'models': {}}
        if not isinstance(cleaned['name'], str):
            raise ValueError('Invalid model catalog provider name')
        api = provider.get('api')
        if isinstance(api, str) and api:
            cleaned['api'] = api
        for model_id, model in models.items():
            if not isinstance(model_id, str) or not model_id or not isinstance(model, dict):
                raise ValueError('Invalid model catalog model')
            item = {'id': model_id, 'name': model.get('name', model_id)}
            if not isinstance(item['name'], str):
                raise ValueError('Invalid model catalog model name')
            modalities = model.get('modalities')
            if isinstance(modalities, dict):
                item['modalities'] = {
                    direction: list(values) for direction in ('input', 'output')
                    if isinstance(values := modalities.get(direction), list)
                    and values and all(isinstance(value, str) and value for value in values)
                }
            for key in ('canonical_model_id', 'status'):
                if isinstance(model.get(key), str):
                    item[key] = model[key]
            override = model.get('provider')
            if isinstance(override, dict) and isinstance(override.get('api'), str):
                item['provider'] = {'api': override['api']}
            if isinstance(model.get('tool_call'), bool):
                item['tool_call'] = model['tool_call']
            if isinstance(model.get('limit'), dict):
                item['limit'] = {
                    key: value for key in ('context', 'input', 'output')
                    if isinstance(value := model['limit'].get(key), int)
                    and not isinstance(value, bool) and value > 0
                }
            cleaned['models'][model_id] = item
        providers[provider_id] = cleaned
    if not any(provider['models'] for provider in providers.values()):
        raise ValueError('Model catalog has no models')
    return providers


def fetch_catalog():
    """仅从固定公开地址获取目录，不使用模型客户端或认证信息。"""
    deadline = time.monotonic() + 6
    chunks, size = [], 0
    with httpx.Client(timeout=1.5, follow_redirects=False, headers={
        'User-Agent': 'GenesisAI/0.1 model-catalog', 'Accept': 'application/json',
    }) as client:
        with client.stream('GET', CATALOG_URL) as response:
            response.raise_for_status()
            if int(response.headers.get('content-length', '0')) > MAX_BYTES:
                raise ValueError('Model catalog is too large')
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError('Model catalog is too large')
                if time.monotonic() > deadline:
                    raise TimeoutError('Model catalog download timed out')
                chunks.append(chunk)
    return json.loads(b''.join(chunks))


def _read_snapshot(path):
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        snapshot = json.loads(raw)
        if (not isinstance(snapshot, dict) or type(snapshot.get('version')) is not int
                or snapshot['version'] != 1):
            return None
        fetched = snapshot.get('fetched_at')
        if (not isinstance(fetched, (int, float)) or isinstance(fetched, bool)
                or not math.isfinite(fetched) or fetched <= 0
                or snapshot.get('source') != CATALOG_URL):
            return None
        return fetched, normalize_catalog(snapshot.get('providers'))
    except (OSError, ValueError):
        return None


def _write_snapshot(path, providers, fetched_at):
    payload = {'version': 1, 'source': CATALOG_URL, 'fetched_at': fetched_at, 'providers': providers}
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                prefix='.model-catalog-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


class ModelCatalog:
    def __init__(self, *, cache_path=None, snapshot_path=SNAPSHOT_PATH, fetch=None,
                 clock=None, offline=None):
        self.cache_path = Path(cache_path) if cache_path is not None else application_home() / 'cache' / 'model-catalog.json'
        self.snapshot_path = Path(snapshot_path)
        self._fetch = fetch or fetch_catalog
        self._clock = clock or time.time
        self._offline = offline
        self._lock = Lock()
        self._providers = None
        self._fetched_at = 0
        self._last_attempt = None

    def data(self, *, refresh_on_miss=False):
        with self._lock:
            if self._providers is None:
                snapshots = [value for path in (self.snapshot_path, self.cache_path)
                             if (value := _read_snapshot(path)) is not None]
                self._fetched_at, self._providers = max(snapshots, key=lambda value: value[0]) if snapshots else (0, {})
            offline = self._offline if self._offline is not None else os.environ.get(OFFLINE_ENV) == '1'
            now = self._clock()
            due = refresh_on_miss or now - self._fetched_at >= REFRESH_SECONDS or not self._providers
            cooled = self._last_attempt is None or now - self._last_attempt >= RETRY_SECONDS
            if not offline and due and cooled:
                self._last_attempt = now
                try:
                    providers = normalize_catalog(self._fetch())
                except (httpx.HTTPError, OSError, ValueError):
                    pass
                else:
                    self._providers, self._fetched_at = providers, now
                    try:
                        _write_snapshot(self.cache_path, providers, now)
                    except OSError:
                        pass  # 缓存不可写时，仍保留已成功更新的内存数据。
            return self._providers


@lru_cache(maxsize=8)
def _catalog_for_path(path):
    return ModelCatalog(cache_path=path)


def get_catalog():
    return _catalog_for_path(application_home() / 'cache' / 'model-catalog.json')
