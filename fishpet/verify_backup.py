"""只读核验快照文件哈希、素材完整性，并可与指定源仓库再次比对。"""

import argparse
import hashlib
import json
from pathlib import Path


def digest(path):
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return checksum.hexdigest()


def verify(source=None):
    directory = Path(__file__).resolve().parent
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8'))
    snapshot = directory / 'snapshot'
    errors = []
    for entry in manifest['files']:
        name = entry['path']
        for label, root in [('备份', snapshot)] + ([('源文件', source)] if source else []):
            path = root / name
            if not path.is_file():
                errors.append(f'{label}缺失：{name}')
            elif path.stat().st_size != entry['bytes'] or digest(path) != entry['sha256']:
                errors.append(f'{label}内容不一致：{name}')
    if len(manifest['files']) != manifest['source_file_count']:
        errors.append('清单文件数量不一致')
    if sum(entry['bytes'] for entry in manifest['files']) != manifest['source_total_bytes']:
        errors.append('清单文件总大小不一致')

    fish = snapshot / 'src/genesisai/app/assets/pet/fish'
    try:
        rules = json.loads((fish / 'animations.json').read_text(encoding='utf-8'))
        if len(rules) != 106 or len({rule['Id'] for rule in rules}) != 106:
            errors.append('动画规则数量或唯一性不符')
        for rule in rules:
            if Path(rule['File']).name != rule['File'] or not (fish / rule['File']).is_file():
                errors.append(f"动画素材缺失或路径不符：{rule['File']}")
        if len(list(fish.glob('*.webm'))) != 106:
            errors.append('动画文件数量不符')
    except (OSError, ValueError, KeyError) as exc:
        errors.append(f'动画配置不能读取：{exc}')

    result = {'passed': not errors, 'file_count': manifest['source_file_count'],
              'total_bytes': manifest['source_total_bytes'], 'source_compared': bool(source),
              'animation_count': len(list(fish.glob('*.webm'))), 'errors': errors}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, help='可选：同时比对原 GenesisAI 仓库目录')
    args = parser.parse_args()
    raise SystemExit(verify(args.source))
