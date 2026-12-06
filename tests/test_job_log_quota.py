"""验证批量管道输出超额时仍保留有效证据，且不会写入残缺 UTF-8。"""

import pytest

from genesisai.core.jobs import storage


def content(writer):
    return storage.read_log(writer.root, 0, writer.quota + 10)


def test_oversized_first_chunk_preserves_evidence_within_quota(tmp_path):
    writer = storage.LogWriter(tmp_path / 'output', 2000)
    with pytest.raises(ValueError, match='配额'):
        writer.write('before\n' + 'x' * 3000)

    assert content(writer) == b'before\n' + b'x' * 1993
    assert writer.size == storage.log_size(writer.root) == 2000


@pytest.mark.parametrize(('quota', 'expected'), [
    (1, ''), (2, ''), (3, '中'), (4, '中'), (6, '中'),
    (7, '中🙂'), (8, '中🙂A'),
])
def test_quota_keeps_only_complete_unicode_characters(tmp_path, quota, expected):
    writer = storage.LogWriter(tmp_path / 'output', quota)
    with pytest.raises(ValueError, match='配额'):
        writer.write('中🙂AB')

    assert content(writer).decode('utf-8') == expected
    assert writer.size == storage.log_size(writer.root) == len(expected.encode())
    assert writer.size <= quota


def test_truncated_stream_does_not_append_later_data_into_utf8_remainder(tmp_path):
    writer = storage.LogWriter(tmp_path / 'output', 10)
    writer.write('前')
    with pytest.raises(ValueError, match='配额'):
        writer.write('缀AB🙂')
    with pytest.raises(ValueError, match='配额'):
        writer.write('X')

    assert content(writer).decode('utf-8') == '前缀AB'
    assert writer.size == storage.log_size(writer.root) == 8


def test_exact_quota_and_segment_boundary_preserve_original_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, 'SEGMENT_BYTES', 7)
    expected = 'abcde中🙂尾'.encode()
    writer = storage.LogWriter(tmp_path / 'output', len(expected))
    writer.write('abcde')
    writer.write('中🙂尾')

    assert content(writer) == expected
    assert sorted(path.stat().st_size for path in writer.root.glob('*.log')) == [1, 7, 7]
    with pytest.raises(ValueError, match='配额'):
        writer.write('超额')
    assert content(writer) == expected
    assert writer.size == storage.log_size(writer.root) == len(expected)
