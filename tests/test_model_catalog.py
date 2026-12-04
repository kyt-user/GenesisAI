"""验证目录更新可离线停用、受资源限制，并且独立于模型请求。"""

import json

import httpx
import pytest

from genesisai.model import model_catalog as catalog


NOW = 2_000_000_000


def provider_data(model='vision-one', *, inputs=None):
    return {'example': {'name': 'Example', 'api': 'https://example.test/v1', 'models': {
        model: {'name': model, 'modalities': {'input': inputs or ['text', 'image']},
                'tool_call': True, 'limit': {'context': 4096}},
    }}}


def snapshot(path, data=None, *, fetched=NOW):
    path.write_text(json.dumps({'version': 1, 'source': catalog.CATALOG_URL,
                               'fetched_at': fetched, 'providers': data or provider_data()}), encoding='utf-8')
    return path


def reader(tmp_path, *, fetch=None, clock=None, offline=False):
    return catalog.ModelCatalog(cache_path=tmp_path / 'cache.json',
                                snapshot_path=tmp_path / 'snapshot.json',
                                fetch=fetch or (lambda: pytest.fail('Unexpected download')),
                                clock=clock or (lambda: NOW), offline=offline)


def test_offline_uses_bundled_public_metadata(monkeypatch, tmp_path):
    monkeypatch.setenv(catalog.OFFLINE_ENV, '1')
    subject = catalog.ModelCatalog(cache_path=tmp_path / 'absent.json',
                                   fetch=lambda: pytest.fail('Offline catalog must not download'))
    data = subject.data(refresh_on_miss=True)
    assert 'image' in data['deepseek']['models']['deepseek-v4-flash']['modalities']['input']
    assert 'image' in data['alibaba-token-plan-cn']['models']['qwen3.8-flash']['modalities']['input']
    assert data['deepseek']['models']['deepseek-v4-pro']['modalities']['input'] == ['text']
    assert not subject.cache_path.exists()


def test_latest_local_snapshot_wins_without_network(tmp_path):
    snapshot(tmp_path / 'snapshot.json', provider_data('bundled'), fetched=NOW - 10)
    snapshot(tmp_path / 'cache.json', provider_data('cached'), fetched=NOW)
    assert 'cached' in reader(tmp_path).data()['example']['models']
    snapshot(tmp_path / 'snapshot.json', provider_data('new-release'), fetched=NOW + 1)
    assert 'new-release' in reader(tmp_path).data()['example']['models']


def test_expired_catalog_refreshes_and_survives_a_new_process(tmp_path):
    snapshot(tmp_path / 'snapshot.json', fetched=NOW - catalog.REFRESH_SECONDS)
    subject = reader(tmp_path, fetch=lambda: provider_data('new-model'))
    assert 'new-model' in subject.data()['example']['models']
    saved = json.loads(subject.cache_path.read_text(encoding='utf-8'))
    assert saved['fetched_at'] == NOW
    assert 'new-model' in reader(tmp_path).data()['example']['models']
    assert not list(tmp_path.glob('.model-catalog-*.tmp'))


def test_missing_model_triggers_one_refresh_even_when_catalog_is_fresh(tmp_path):
    snapshot(tmp_path / 'snapshot.json')
    calls = []
    subject = reader(tmp_path, fetch=lambda: calls.append(True) or provider_data('new-model'))
    assert 'vision-one' in subject.data()['example']['models']
    assert calls == []
    assert 'new-model' in subject.data(refresh_on_miss=True)['example']['models']
    subject.data(refresh_on_miss=True)
    assert len(calls) == 1


@pytest.mark.parametrize('error', [OSError('offline'), httpx.ConnectError('unreachable'),
                                  ValueError('invalid catalog')])
def test_failed_refresh_keeps_data_and_obeys_cooldown(tmp_path, error):
    snapshot(tmp_path / 'snapshot.json', fetched=NOW - catalog.REFRESH_SECONDS)
    calls, current = [], [NOW]
    def fetch():
        calls.append(True)
        raise error
    subject = reader(tmp_path, fetch=fetch, clock=lambda: current[0])
    assert 'vision-one' in subject.data()['example']['models']
    subject.data(refresh_on_miss=True)
    current[0] += catalog.RETRY_SECONDS - 1
    subject.data(refresh_on_miss=True)
    assert len(calls) == 1
    current[0] += 1
    subject.data()
    assert len(calls) == 2
    assert not subject.cache_path.exists()


@pytest.mark.parametrize('malformed', [{}, {'data': []}, {'example': {'models': []}},
                                      {'example': {'models': {'new': 'wrong-schema'}}}])
def test_invalid_remote_schema_cannot_replace_good_cache(tmp_path, malformed):
    cache = snapshot(tmp_path / 'cache.json')
    before = cache.read_bytes()
    subject = reader(tmp_path, fetch=lambda: malformed)
    assert 'vision-one' in subject.data(refresh_on_miss=True)['example']['models']
    assert cache.read_bytes() == before


def test_corrupt_cache_uses_snapshot_without_deleting_user_file(tmp_path):
    snapshot(tmp_path / 'snapshot.json')
    cache = tmp_path / 'cache.json'
    cache.write_text('broken', encoding='utf-8')
    assert 'vision-one' in reader(tmp_path).data()['example']['models']
    assert cache.read_text(encoding='utf-8') == 'broken'


def test_write_failure_preserves_successful_in_memory_refresh(tmp_path, monkeypatch):
    snapshot(tmp_path / 'snapshot.json')
    def readonly(*args):
        raise PermissionError('read-only cache')
    monkeypatch.setattr(catalog, '_write_snapshot', readonly)
    subject = reader(tmp_path, fetch=lambda: provider_data('new-model'))
    assert 'new-model' in subject.data(refresh_on_miss=True)['example']['models']
    assert 'new-model' in subject.data()['example']['models']


@pytest.mark.parametrize('modalities', [None, {}, {'input': 'image'}, {'input': []},
                                       {'input': ['text', False]}])
def test_missing_or_unrecognized_modalities_stay_unknown(modalities):
    data = provider_data()
    data['example']['models']['vision-one']['modalities'] = modalities
    cleaned = catalog.normalize_catalog(data)['example']['models']['vision-one']
    assert 'input' not in cleaned.get('modalities', {})


def test_model_specific_endpoint_is_preserved():
    data = provider_data()
    data['example']['models']['vision-one']['provider'] = {'api': 'https://vision.test/v1', 'npm': 'unused'}
    cleaned = catalog.normalize_catalog(data)['example']['models']['vision-one']
    assert cleaned['provider'] == {'api': 'https://vision.test/v1'}


def test_missing_all_local_data_and_failed_network_returns_unknown(tmp_path):
    def offline():
        raise OSError('offline')
    assert reader(tmp_path, fetch=offline).data() == {}


def test_network_assertions_are_not_silently_swallowed(tmp_path):
    subject = reader(tmp_path, fetch=lambda: pytest.fail('network guard'))
    with pytest.raises(pytest.fail.Exception, match='network guard'):
        subject.data()


def test_catalog_singletons_follow_application_home(tmp_path, monkeypatch):
    monkeypatch.setenv('GENESISAI_HOME', str(tmp_path / 'first'))
    first = catalog.get_catalog()
    assert catalog.get_catalog() is first
    monkeypatch.setenv('GENESISAI_HOME', str(tmp_path / 'second'))
    second = catalog.get_catalog()
    assert second is not first
    assert second.cache_path != first.cache_path


def transport(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(catalog.httpx, 'Client', lambda **kwargs: original(
        **kwargs, transport=httpx.MockTransport(handler)))


def test_download_only_requests_public_metadata_without_model_credentials(monkeypatch):
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'private-fixture-key')
    def handle(request):
        assert str(request.url) == catalog.CATALOG_URL
        assert 'authorization' not in request.headers
        assert 'GenesisAI' in request.headers['user-agent']
        return httpx.Response(200, json=provider_data())
    transport(monkeypatch, handle)
    assert catalog.fetch_catalog() == provider_data()


@pytest.mark.parametrize('announced', [True, False])
def test_download_enforces_byte_limit(monkeypatch, announced):
    monkeypatch.setattr(catalog, 'MAX_BYTES', 16)
    headers = {'content-length': '17'} if announced else {'content-length': '0'}
    transport(monkeypatch, lambda _: httpx.Response(200, content=b'x' * 17, headers=headers))
    with pytest.raises(ValueError, match='too large'):
        catalog.fetch_catalog()


def test_download_deadline_and_redirects_are_bounded(monkeypatch):
    times = iter([0, 7])
    monkeypatch.setattr(catalog.time, 'monotonic', lambda: next(times))
    transport(monkeypatch, lambda _: httpx.Response(200, content=b'{}'))
    with pytest.raises(TimeoutError, match='timed out'):
        catalog.fetch_catalog()


def test_download_does_not_follow_redirects(monkeypatch):
    transport(monkeypatch, lambda _: httpx.Response(302, headers={'Location': 'https://other.test/catalog'}))
    with pytest.raises(httpx.HTTPStatusError):
        catalog.fetch_catalog()
