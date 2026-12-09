"""在资源预览完成后执行路径约束；读取来源不等同写入目标。"""

from genesisai.shared.security import ToolError
from genesisai.shared.task_constraints import require_writable


def write_targets(descriptor, args, preview, workspace):
    if not descriptor.spec.side_effect:
        return []
    preview = preview if isinstance(preview, dict) else {}
    if descriptor.name == 'run_commands':
        # 这是当前命令接口的写入声明，任意子进程仍不受 OS 沙箱隔离。
        return preview['write_paths']
    if descriptor.spec.permission == 'shell' or descriptor.source == 'external':
        return [str(workspace)]
    targets = []
    def collect(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == 'args':
                    continue
                if key in {'target', 'destination'} and isinstance(child, str):
                    targets.append(child)
                elif isinstance(child, (dict, list)):
                    collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)
    collect(preview)
    if args.get('operation') == 'move' and isinstance(preview.get('source'), str):
        targets.append(preview['source'])
    if not targets and descriptor.spec.path_scope in {'workspace', 'output'}:
        targets.append(str(workspace))
    return targets


def check_prepared(descriptor, args, preview, constraints, workspace):
    targets = write_targets(descriptor, args, preview, workspace)
    if constraints.get('read_only') and descriptor.spec.side_effect:
        raise ToolError('task_constraint', '当前任务只读，操作未执行。', executed=False)
    require_writable(targets, constraints, workspace)
    return targets
