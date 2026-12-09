"""使用备份快照独立展示鱼宠，不加载 Genesis CLI 或模型。"""

import argparse
import multiprocessing
from pathlib import Path
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--status', default='idle', choices=[
        'idle', 'running', 'awaiting_input', 'awaiting_confirmation',
        'completed', 'failed', 'partial', 'interrupted', 'limit_reached', 'cancelled',
    ], help='预览时展示的任务状态')
    parser.add_argument('--message', default='', help='启动后显示的气泡文字')
    parser.add_argument('--seconds', type=float, default=0, help='正数表示自动关闭前的秒数，默认等待手动关闭')
    args = parser.parse_args()
    if args.seconds < 0:
        parser.error('--seconds 不能小于零')

    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'snapshot' / 'src'))
    from genesisai.app.desktop_pet import DesktopPet

    pet = DesktopPet()
    try:
        pet.update(args.status)
        pet.show()
        pet.say(args.message)
        started = time.monotonic()
        while pet.process is not None and pet.process.is_alive():
            if args.seconds > 0 and time.monotonic() - started >= args.seconds:
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    except (ImportError, OSError, RuntimeError) as exc:
        print(f'桌宠未能运行：{exc}', file=sys.stderr)
        print('独立备份依赖请安装 fishpet/requirements-pet.txt。', file=sys.stderr)
        return 1
    finally:
        pet.close()
    return 0


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
