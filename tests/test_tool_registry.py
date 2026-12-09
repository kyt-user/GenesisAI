"""显式声明目录的加载、隔离、启用和动态适配约束。"""
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest
import genesisai
from genesisai.core.extensions.tools.catalog import BUILTIN_MODULES
from genesisai.core.tools.registry import RegistryError, ToolRegistry
from genesisai.core.extensions.tools.kernel.read_files.tool import TOOL


def test_builtin_catalog_is_explicit_and_has_only_declarations():
    registry = ToolRegistry()
    assert len(registry) == len(BUILTIN_MODULES) == 45
    assert registry.root == Path(genesisai.__file__).resolve().parent
    for descriptor in registry.values():
        assert descriptor.declaration is not None
        assert descriptor.spec.parameters == descriptor.declaration.parameters
        assert descriptor.definition_fingerprint
        assert not (descriptor.directory / 'tool.yaml').exists()
        assert not (descriptor.directory / 'spec.py').exists()


@pytest.mark.parametrize('modules', [(), (BUILTIN_MODULES[0], BUILTIN_MODULES[0]), ('workspace.tool',)])
def test_untrusted_empty_or_duplicate_module_lists_fail(modules):
    with pytest.raises(RegistryError):
        ToolRegistry(modules=modules)


def test_invalid_declaration_is_rejected(monkeypatch):
    monkeypatch.setattr('genesisai.core.tools.registry.importlib.import_module', lambda _: SimpleNamespace(TOOL=None))
    with pytest.raises(RegistryError, match='@tool'):
        ToolRegistry(modules=(BUILTIN_MODULES[0],))


def test_name_must_match_catalog_module(monkeypatch):
    monkeypatch.setattr('genesisai.core.tools.registry.importlib.import_module', lambda _: SimpleNamespace(TOOL=TOOL))
    with pytest.raises(RegistryError, match='不一致'):
        ToolRegistry(modules=(BUILTIN_MODULES[0],))


@pytest.mark.parametrize('enabled', [{'read_files': 'false'}, {'missing': True}])
def test_invalid_application_enabled_configuration_fails(enabled):
    with pytest.raises(RegistryError):
        ToolRegistry(enabled=enabled)


def test_registry_refresh_applies_enabled_configuration():
    registry = ToolRegistry()
    registry.enabled['read_files'] = False
    registry.refresh()
    assert registry.get('read_files').enabled is False


def test_registry_never_imports_business_services():
    modules = [name.rsplit('.', 1)[0] + suffix for name in BUILTIN_MODULES for suffix in ('.implementation', '.service')]
    removed = {name: sys.modules.pop(name) for name in modules if name in sys.modules}
    try:
        ToolRegistry()
        assert not any(name in sys.modules for name in modules)
    finally:
        sys.modules.update(removed)


def test_dynamic_external_adapter_survives_refresh_and_cannot_shadow_builtin():
    registry = ToolRegistry()
    external = replace(TOOL.descriptor(), name='external_read', source='external', scope='project', provider='test', declaration=None)
    registry.register(external)
    registry.refresh()
    assert registry.get('external_read') == external
    with pytest.raises(RegistryError, match='重名'):
        registry.register(TOOL.descriptor())
    registry.unregister_dynamic('external_read')
    assert 'external_read' not in registry
