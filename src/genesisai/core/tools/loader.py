"""从声明构造受控实现，外部工具仍由其服务适配器注册。"""

from __future__ import annotations

from genesisai.shared.security import ToolError
from genesisai.core.tools.base import ToolDescriptor


class ToolLoader:
    """声明和外部服务共享实现缓存，不保留旧目录约定回退。"""
    def __init__(self):
        self._cache: dict[str, object] = {}
        self._dynamic: set[str] = set()

    def register(self, name: str, implementation) -> None:
        """注册非模块来源的工具实现（如 MCP），供 execute 直接调用。"""
        if not callable(getattr(implementation, "prepare", None)) or not callable(
            getattr(implementation, "execute", None)
        ):
            raise ToolError("tool_load_failed", f"工具实现契约无效：{name}")
        self._cache[name] = implementation
        self._dynamic.add(name)

    def unregister_dynamic(self, name: str) -> None:
        if name in self._dynamic:
            self._dynamic.remove(name)
            del self._cache[name]

    def load(self, descriptor: ToolDescriptor):
        if descriptor.name in self._cache:
            return self._cache[descriptor.name]
        if descriptor.declaration is not None:
            implementation = descriptor.declaration.implementation()
            self._cache[descriptor.name] = implementation
            return implementation
        raise ToolError('tool_load_failed', f'工具没有声明入口或已注册的外部服务：{descriptor.name}')

    def load_many(self, descriptors: list[ToolDescriptor]) -> None:
        before = set(self._cache)
        try:
            for descriptor in descriptors:
                self.load(descriptor)
        except Exception:
            for name in set(self._cache) - before:
                self._cache.pop(name, None)
            raise

    def loaded(self, name: str) -> bool:
        return name in self._cache

    def loaded_names(self) -> set[str]:
        return set(self._cache)

    def discard_newer_than(self, checkpoint: set[str]) -> None:
        for name in set(self._cache) - checkpoint - self._dynamic:
            self._cache.pop(name, None)

