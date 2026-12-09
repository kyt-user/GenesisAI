"""校验任务约束，并按规范路径检查受保护文件的写入范围。"""

from pathlib import Path

from genesisai.shared.security import ToolError


def valid_constraint(key, value):
    if key in {'read_only', 'network_forbidden'}:
        return type(value) is bool
    if key == 'protected_paths':
        return isinstance(value, list) and all(
            isinstance(path, str) and path.strip() == path and path
            and not any(char in path for char in '\0\r\n*?') for path in value)
    return False


def require_writable(targets, constraints, workspace):
    """同时比较规范路径、目录包含关系与已有硬链接，不把命令声明当沙箱。"""
    protected = [(Path(workspace) / value).resolve() for value in constraints.get('protected_paths', [])]
    for value in targets:
        target = (Path(workspace) / value).resolve()
        for path in protected:
            same_file = target.exists() and path.exists() and target.samefile(path)
            if same_file or target == path or target.is_relative_to(path) or path.is_relative_to(target):
                raise ToolError('task_constraint', f'当前任务禁止修改 {path}；写入范围 {target} 与其重叠。', executed=False)
