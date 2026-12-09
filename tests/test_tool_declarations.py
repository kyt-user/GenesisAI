"""声明编译、真实工作进程、作业与副作用账本的回归。"""

import json
import os
import sys
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import pytest
import cloudpickle

from genesisai.core.tools import (
    Continuation, DeclarationError, Failure, Job, JsonValue, Param, ReadPath, ToolContext, ToolResult, WritePath, tool,
)
from genesisai.core.tools.base import SchemaValidationError
from genesisai.core.tools.declaration import schema_for
from test_upgrade_p2_p6 import execute, runtime_for


@dataclass(frozen=True)
class Receipt:
    total: int
    worker_pid: int


@dataclass(frozen=True)
class Item:
    name: str
    count: Annotated[int, Param('数量', ge=1)] = 2


@dataclass(frozen=True)
class Add:
    operation: Literal['add']
    item: Item


@dataclass(frozen=True)
class Remove:
    operation: Literal['remove']
    name: str


@dataclass(frozen=True)
class JsonEnvelope:
    operation: Literal['json']
    payload: list[dict[str, JsonValue]]
    count: int = 3


@tool
def declaration_json(ctx: ToolContext, *, request: Annotated[JsonEnvelope | Remove, Param('递归 JSON 或删除说明', discriminator='operation')],
                     optional: Annotated[JsonValue, Param('可省略的异构 JSON')] = None) -> dict[str, JsonValue]:
    """验证带默认值的嵌套异构 JSON 经真实工作进程仍遵循严格契约。"""
    return {'payload': request.payload if isinstance(request, JsonEnvelope) else request.name,
            'optional': optional, 'count': request.count if isinstance(request, JsonEnvelope) else 0,
            'worker_pid': os.getpid()}


@tool
def declaration_sum(ctx: ToolContext, *, value: Annotated[int, Param('初值', ge=0)],
                    increment: Annotated[int, Param('增量', ge=1, le=10)] = 2) -> Receipt:
    """返回严格整数计算以及实际工作进程身份。"""
    return Receipt(value + increment, os.getpid())


@tool
def declaration_nested(ctx: ToolContext, *,
                       request: Annotated[Add | Remove, Param('操作请求', discriminator='operation')],
                       note: Annotated[str | None, Param('可空但不可省略的备注')]) -> str:
    """检查带标签请求在执行前被构造成数据类。"""
    return f'{request.item.count}:{note}' if isinstance(request, Add) else request.name


@tool(resources=(ReadPath('path'),), execution=Job())
def declaration_read(ctx: ToolContext, *, path: Annotated[str, Param('工作区文本路径')]) -> str:
    """通过持久作业读取已解析的路径。"""
    return ctx.resources['path'].read_text(encoding='utf-8')


def prepare_bad_write(ctx, args):
    """冻结本次测试写入的实际路径。"""
    return {'operation': 'create', 'path': str(ctx.resources['path'])}


@tool(resources=(WritePath('path'),), prepare=prepare_bad_write)
def declaration_bad_write(ctx: ToolContext, *, path: Annotated[str, Param('待写入的测试路径')]) -> Receipt:
    """故意在实际写入后返回错误类型，验证不会标记尚未执行。"""
    ctx.resources['path'].write_text('已经执行', encoding='utf-8')
    return {'total': '非法字符串', 'worker_pid': os.getpid()}


@tool
def declaration_partial(ctx: ToolContext, *, invalid: Annotated[bool, Param('模拟错误元数据')] = False) -> ToolResult[Receipt]:
    """验证公共部分结果、续读请求与元数据校验。"""
    return ToolResult(Receipt(1, os.getpid()), outcome='partial', error=Failure('page_incomplete', '仍有后续结果'),
                      source_refs=(1,) if invalid else (),
                      continuation=Continuation('declaration_sum', {'value': 1}))


def test_schema_defaults_and_context_are_single_source():
    schema = declaration_sum.parameters
    assert schema['required'] == ['value'] and 'ctx' not in schema['properties']
    assert schema['properties']['increment']['default'] == 2
    assert declaration_sum.bind({'value': 3}) == {'value': 3, 'increment': 2}
    schema['properties']['increment']['default'] = 999
    assert declaration_sum.bind({'value': 3})['increment'] == 2
    assert not callable(declaration_sum)


@pytest.mark.parametrize('value', ['3', True, 3.0, float('inf')])
def test_integer_binding_never_coerces(value):
    with pytest.raises(SchemaValidationError):
        declaration_sum.bind({'value': value})


@pytest.mark.parametrize('arguments', [{}, {'value': 1, 'ctx': {}}, {'value': 1, 'increment': 11}])
def test_missing_unknown_and_out_of_range_arguments_are_rejected(arguments):
    with pytest.raises(SchemaValidationError):
        declaration_sum.bind(arguments)


def test_nested_dataclass_defaults_and_tagged_union():
    args = declaration_nested.bind({'request': {'operation': 'add', 'item': {'name': '甲'}}, 'note': None})
    assert args['request'] == Add('add', Item('甲', 2))
    branch = declaration_nested.parameters['properties']['request']
    assert len(branch['oneOf']) == 2
    with pytest.raises(SchemaValidationError):
        declaration_nested.bind({'request': {'operation': 'remove', 'name': '甲'}})


@pytest.mark.parametrize('request_data', [
    {'operation': 'add', 'item': {'name': '甲', 'extra': 1}},
    {'operation': 'add', 'item': {'name': '甲', 'count': True}},
    {'operation': 'remove', 'item': {'name': '甲'}},
    {'operation': 'absent', 'name': '甲'},
])
def test_invalid_union_objects_never_construct(request_data):
    with pytest.raises(SchemaValidationError):
        declaration_nested.bind({'request': request_data, 'note': None})


@pytest.mark.parametrize('annotation', [Any, object, dict, list, set[int]])
def test_unsupported_types_are_definition_errors(annotation):
    with pytest.raises(DeclarationError):
        schema_for(annotation)


def test_mutable_shared_defaults_and_factories_are_rejected():
    def invalid(ctx: ToolContext, *, values: Annotated[list[int], Param('整数列表')] = []) -> int:
        """无效共享默认值。"""
        return len(values)
    with pytest.raises(DeclarationError, match='可变'):
        tool(invalid)

    @dataclass
    class Invalid:
        values: list[int] = field(default_factory=list)
    with pytest.raises(DeclarationError, match='default_factory'):
        schema_for(Invalid)


def test_invalid_definition_and_example_fail_during_registration():
    def untyped(ctx, **kwargs):
        """无效未声明函数。"""
        return kwargs
    with pytest.raises(DeclarationError):
        tool(untyped)
    with pytest.raises(SchemaValidationError):
        tool(declaration_sum.handler, examples=({'value': '3'},))


@pytest.fixture
def declaration_runtime(tmp_path):
    # 测试模块不安装到子进程路径；按值冻结测试用函数和数据类。
    cloudpickle.register_pickle_by_value(sys.modules[__name__])
    workspace, output, store, runtime = runtime_for(tmp_path)
    for definition in (declaration_sum, declaration_nested, declaration_read, declaration_bad_write, declaration_partial, declaration_json):
        runtime.register_tool(definition.descriptor(), definition.implementation())
    yield workspace, output, store, runtime
    runtime.close()
    cloudpickle.unregister_pickle_by_value(sys.modules[__name__])


def test_real_worker_default_binding_and_ledger_reuse(declaration_runtime):
    _, _, store, runtime = declaration_runtime
    result = execute(runtime, 'declaration_sum', {'value': 3})
    assert result['ok'] and result['data']['total'] == 5, result
    assert result['data']['worker_pid'] != os.getpid()
    assert execute(runtime, 'declaration_sum', {'value': 3}) == result
    other = execute(runtime, 'declaration_sum', {'value': 4})
    assert other['error']['code'] == 'duplicate_call_id'
    invalid = execute(runtime, 'declaration_sum', {'value': True}, 'invalid_input')
    assert invalid['error']['execution_state'] == 'not_started'
    assert store.record.calls['invalid_input']['executed'] is False


def test_real_worker_constructs_nested_arguments(declaration_runtime):
    runtime = declaration_runtime[-1]
    result = execute(runtime, 'declaration_nested', {'request': {'operation': 'add', 'item': {'name': '甲'}}, 'note': None})
    assert result['ok'] and result['data']['value'] == '2:None', result


def test_unused_json_definition_is_absent_from_input_and_output_schemas():
    for definition in (declaration_sum, declaration_nested, declaration_read):
        assert '$defs' not in definition.parameters
        assert '$defs' not in definition.result_schema


def test_nested_json_reference_keeps_one_root_definition_and_defaults():
    from genesisai.core.tools.declaration import _complete_schema
    schema = declaration_json.parameters
    assert set(schema['$defs']) == {'JsonValue'}
    assert schema['properties']['optional']['default'] is None
    assert '$defs' not in schema['properties']['request']
    assert _complete_schema(schema) == schema
    assert set(declaration_json.result_schema['$defs']) == {'JsonValue'}
    # 文案或默认 JSON 数据恰好含 $ref 不代表 Schema 真的依赖该定义。
    literal = {'type': 'object', 'default': {'$ref': '#/$defs/JsonValue'},
               'description': '#/$defs/JsonValue', 'enum': [{'$ref': '#/$defs/JsonValue'}]}
    assert _complete_schema(literal) == literal
    # 字段名与 Schema 关键字相同，也必须继续检查该字段的类型引用。
    nested = {'type': 'object', 'properties': {'default': {'type': 'array', 'items': {'$ref': '#/$defs/JsonValue'}}}}
    assert '$defs' in _complete_schema(nested)
    assert '$defs' not in nested


@pytest.mark.parametrize('value', [float('nan'), float('inf'), {1: '非字符串键'}, {'nested': (1, 2)}, {'nested': object()}])
def test_recursive_json_values_still_reject_invalid_python_values(value):
    with pytest.raises(SchemaValidationError):
        declaration_json.bind({'request': {'operation': 'json', 'payload': [{'value': value}]}})
    from genesisai.shared.security import ToolError
    with pytest.raises(ToolError) as result:
        _invalid_json_output(value)
    assert result.value.error_type == 'invalid_result'


def _invalid_json_output(value):
    """构造独立返回值探针，实际走声明输出校验。"""
    @tool
    def invalid_json(ctx: ToolContext) -> dict[str, JsonValue]:
        """返回不符合 JSON 契约的 Python 对象。"""
        return {'value': value}
    return invalid_json.implementation().execute(None, {})


def test_real_worker_retains_recursive_json_and_rejects_invalid_nested_fields(declaration_runtime):
    _, _, store, runtime = declaration_runtime
    payload = [{'nested': [None, True, 1, 1.5, '中文', {'deep': [False, []]}]}]
    result = execute(runtime, 'declaration_json', {'request': {'operation': 'json', 'payload': payload}})
    assert result['ok'], result
    assert result['data']['payload'] == payload
    assert result['data']['optional'] is None and result['data']['count'] == 3
    assert result['data']['worker_pid'] != os.getpid()
    rejected = execute(runtime, 'declaration_json', {'request': {'operation': 'json', 'payload': payload, 'count': True}}, 'invalid_json_count')
    assert rejected['error']['execution_state'] == 'not_started'
    assert store.record.calls['invalid_json_count']['executed'] is False


def test_declared_read_uses_existing_durable_job_and_access(declaration_runtime, tmp_path):
    workspace, _, _, runtime = declaration_runtime
    (workspace / 'sample.txt').write_text('中文正文', encoding='utf-8')
    result = execute(runtime, 'declaration_read', {'path': 'sample.txt'})
    assert result['ok'] and result['data']['value'] == '中文正文', result
    outside = tmp_path / 'outside.txt'
    outside.write_text('未授权', encoding='utf-8')
    runtime.set_permission('user')
    denied = execute(runtime, 'declaration_read', {'path': str(outside)}, 'outside')
    assert not denied['ok'] and denied['error']['code'] == 'permission_denied', denied


def test_invalid_result_preserves_side_effect_and_blocks_replay(declaration_runtime):
    workspace, _, store, runtime = declaration_runtime
    result = execute(runtime, 'declaration_bad_write', {'path': 'changed.txt'})
    assert not result['ok'] and result['error']['execution_state'] == 'unknown', result
    assert (workspace / 'changed.txt').read_text(encoding='utf-8') == '已经执行'
    assert store.record.calls['call_declaration_bad_write']['executed'] is True
    again = execute(runtime, 'declaration_bad_write', {'path': 'changed.txt'})
    assert again['error']['code'] == 'unknown_execution'
    from dataclasses import replace
    prior = dict(store.record.calls['call_declaration_bad_write'])
    upgraded = replace(declaration_bad_write, fingerprint='changed-after-unknown')
    runtime.registry.unregister_dynamic('declaration_bad_write')
    runtime.loader.unregister_dynamic('declaration_bad_write')
    runtime.register_tool(upgraded.descriptor(), upgraded.implementation())
    after_upgrade = execute(runtime, 'declaration_bad_write', {'path': 'changed.txt'})
    assert after_upgrade['error']['code'] == 'unknown_execution'
    assert after_upgrade['error']['execution_state'] == 'unknown'
    assert store.record.calls['call_declaration_bad_write'] == prior


def test_partial_result_and_invalid_metadata_use_normal_worker_pipeline(declaration_runtime):
    runtime = declaration_runtime[-1]
    partial = execute(runtime, 'declaration_partial', {})
    assert not partial['ok'] and partial['error']['code'] == 'page_incomplete', partial
    assert partial['data']['total'] == 1
    assert partial['data']['continuation'] == {'tool': 'declaration_sum', 'arguments': {'value': 1}}
    invalid = execute(runtime, 'declaration_partial', {'invalid': True}, 'invalid_metadata')
    assert invalid['error']['code'] == 'invalid_result', invalid


def test_list_output_is_not_coerced_from_tuple():
    @tool
    def tuple_result(ctx: ToolContext) -> list[int]:
        """故意返回错误容器类型。"""
        return (1, 2)
    from genesisai.shared.security import ToolError
    with pytest.raises(ToolError) as raised:
        tuple_result.implementation().execute(None, {})
    assert raised.value.error_type == 'invalid_result'


def test_definition_change_preserves_old_receipt_and_requires_new_id(declaration_runtime):
    _, _, store, runtime = declaration_runtime
    original = execute(runtime, 'declaration_sum', {'value': 3})
    before = dict(store.record.calls['call_declaration_sum'])
    @tool(name='declaration_sum')
    def upgraded(ctx: ToolContext, *, value: Annotated[int, Param('初值', ge=0)],
                 increment: Annotated[int, Param('增量', ge=1, le=10)] = 3) -> Receipt:
        """新版本把默认增量改为三。"""
        return Receipt(value + increment, os.getpid())
    runtime.registry.unregister_dynamic('declaration_sum')
    runtime.loader.unregister_dynamic('declaration_sum')
    runtime.register_tool(upgraded.descriptor(), upgraded.implementation())
    rejected = execute(runtime, 'declaration_sum', {'value': 3})
    assert rejected['error']['code'] == 'tool_definition_changed'
    assert store.record.calls['call_declaration_sum'] == before
    fresh = execute(runtime, 'declaration_sum', {'value': 3}, 'new_version')
    assert original['data']['total'] == 5 and fresh['data']['total'] == 6
    assert store.record.calls['new_version']['definition'] == upgraded.fingerprint != before['definition']


def test_shared_business_source_is_part_of_runtime_revision(tmp_path):
    from genesisai.core.tools.declaration import _source_revision
    helper = tmp_path / 'core' / 'extensions' / 'office' / 'helpers.py'
    helper.parent.mkdir(parents=True)
    helper.write_text('VALUE = 1', encoding='utf-8')
    before = _source_revision(tmp_path)
    helper.write_text('VALUE = 2', encoding='utf-8')
    assert _source_revision(tmp_path) != before


@pytest.mark.parametrize('annotation', [Annotated[str, Param('说明', ge=1)],
    Annotated[int, Param('说明', min_length=1)], Annotated[str, Param('说明', min_length=4, max_length=2)],
    Annotated[int, Param('说明', ge=5, le=2)]])
def test_incompatible_and_reversed_constraints_fail_at_compile_time(annotation):
    with pytest.raises(DeclarationError):
        schema_for(annotation)


def test_integer_literal_does_not_accept_float_or_boolean():
    from genesisai.core.tools.declaration import _check
    for value in (1.0, True):
        with pytest.raises(SchemaValidationError):
            _check(schema_for(Literal[1]), value)


def test_nested_path_binding_is_checked_before_registration():
    with pytest.raises(DeclarationError, match='字符串路径'):
        tool(declaration_sum.handler, resources=(ReadPath('value'),))
    with pytest.raises(DeclarationError, match='选择器'):
        tool(declaration_nested.handler, resources=(ReadPath('request.no_such_field'),))


@pytest.mark.parametrize('arguments', [
    {'operation': 'delete', 'path': 'a', 'scope': 'workspace'},
    {'operation': 'move', 'source': 'a'},
    {'operation': 'create', 'path': 'a'},
    {'operation': 'create', 'path': 'a', 'content': 'a', 'content_ref': {'path': 'x', 'sha256': 'a' * 64}},
    {'operation': 'patch', 'path': 'a', 'patches': [{'path': 'a', 'patch': '@@ -1 +1 @@'}]},
])
def test_editor_operation_contract_rejects_wrong_fields_before_execution(arguments):
    from genesisai.core.extensions.tools.kernel.editor.tool import TOOL
    with pytest.raises(SchemaValidationError):
        TOOL.bind(arguments)


def test_editor_flat_schema_constructs_tagged_request_and_default_scope():
    from genesisai.core.extensions.tools.kernel.editor.tool import TOOL, Create
    bound = TOOL.bind({'operation': 'create', 'path': 'a', 'content': ''})
    assert isinstance(bound['request'], Create) and bound['request'].scope == 'output'
    assert 'request' not in TOOL.parameters['properties']
    assert len(TOOL.parameters['oneOf']) == 7


@pytest.mark.parametrize('arguments', [
    {'path': 'a', 'line_start': 1}, {'path': 'a', 'line_start': 2, 'line_end': 1},
    {'files': [{'path': 'a'}], 'offset': 0}, {'path': 'a', 'line_start': 1, 'line_end': 1, 'offset': 0}])
def test_read_files_cross_field_contract_is_checked_before_worker(arguments):
    from genesisai.core.extensions.tools.kernel.read_files.tool import TOOL
    with pytest.raises(SchemaValidationError):
        TOOL.bind(arguments)
