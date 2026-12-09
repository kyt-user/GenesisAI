"""只加载显式受信任模块清单中的工具声明；不扫描用户工作区。"""
from __future__ import annotations

import importlib
from pathlib import Path
from genesisai.core.extensions.tools.catalog import BUILTIN_MODULES
from genesisai.core.tools.base import ToolDescriptor
from genesisai.core.tools.declaration import ToolDefinition

PACKAGE_ROOT = Path(__file__).resolve().parent.parent.parent


class RegistryError(ValueError):
    """受信任声明、启用配置或动态注册项无效。"""


class ToolRegistry:
    """内置工具来自单一 Python 声明；MCP/LSP 保留原生适配描述符。"""
    def __init__(self, *, modules=None, enabled=None):
        self.root = PACKAGE_ROOT
        self.modules = tuple(BUILTIN_MODULES if modules is None else modules)
        self.enabled = dict(enabled or {})
        self._dynamic: dict[str, ToolDescriptor] = {}
        self._items = self._load()

    def _load(self):
        if not self.modules or len(set(self.modules)) != len(self.modules):
            raise RegistryError('工具模块清单不能为空或重复')
        if any(type(value) is not bool for value in self.enabled.values()):
            raise RegistryError('工具启用配置必须为布尔值')
        items = {}
        for name in self.modules:
            if not isinstance(name, str) or not name.startswith('genesisai.core.extensions.tools.') or not name.endswith('.tool'):
                raise RegistryError('工具模块必须来自显式受信任的内置包')
            try:
                declaration = importlib.import_module(name).TOOL
                if not isinstance(declaration, ToolDefinition):
                    raise RegistryError('模块 TOOL 必须是 @tool 声明')
                if declaration.name != name.split('.')[-2] or declaration.category != name.split('.')[-3]:
                    raise RegistryError('工具名称或分类与显式模块清单不一致')
                descriptor = declaration.descriptor(enabled=self.enabled.get(declaration.name, True))
            except RegistryError:
                raise
            except Exception as exc:
                raise RegistryError(f'工具声明无法加载：{name}') from exc
            if descriptor.name in items:
                raise RegistryError(f'工具名称重复：{descriptor.name}')
            items[descriptor.name] = descriptor
        if self.enabled.keys() - items.keys():
            raise RegistryError('启用配置包含未知工具')
        return items

    def refresh(self):
        """重新应用启用配置，不重载 Python 模块；动态适配保留。"""
        items = self._load()
        if items.keys() & self._dynamic.keys():
            raise RegistryError('动态工具与内置工具重名')
        items.update(self._dynamic)
        self._items = items

    def register(self, descriptor):
        if not isinstance(descriptor, ToolDescriptor):
            raise RegistryError('动态工具描述符无效')
        if descriptor.source not in {'builtin', 'external'} or descriptor.scope not in {'application', 'user', 'project'}:
            raise RegistryError('工具来源或作用域无效')
        if descriptor.name in self._items and descriptor.name not in self._dynamic:
            raise RegistryError(f'动态工具与内置工具重名：{descriptor.name}')
        descriptor.spec.validate()
        self._dynamic[descriptor.name] = descriptor
        self._items[descriptor.name] = descriptor

    def unregister_dynamic(self, name):
        if name in self._dynamic:
            del self._dynamic[name]
            del self._items[name]

    def get(self, name):
        try:
            return self._items[name]
        except KeyError as exc:
            raise RegistryError(f'未知工具：{name}') from exc

    def values(self):
        return tuple(self._items[name] for name in sorted(self._items))

    def __contains__(self, name):
        return name in self._items

    def __len__(self):
        return len(self._items)
