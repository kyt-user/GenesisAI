"""从单份 Python 声明编译严格参数、默认值、输出与现有执行描述符。"""

from __future__ import annotations

import inspect
import hashlib
import json
import math
import marshal
import re
import types
from functools import lru_cache
from dataclasses import MISSING, dataclass, fields, is_dataclass
from pathlib import Path
from typing import Annotated, Literal, Union, get_args, get_origin, get_type_hints

from jsonschema import Draft202012Validator, validators

from genesisai.core.tools.base import (
    PartialToolResult, SchemaConfigError, SchemaValidationError, ToolContext, ToolDescriptor,
    ToolSpec, _schema_failure,
)
from genesisai.core.tools.contracts import (
    Access, Availability, Continuation, Failure, Foreground, Job, JsonValue, Output, Param, ReadPath, ToolResult, WritePath,
)
from genesisai.shared.security import ToolError, digest


class DeclarationError(SchemaConfigError):
    """声明不完整、含歧义或使用未支持类型。"""


_STRICT_TYPES = Draft202012Validator.TYPE_CHECKER.redefine_many({
    'integer': lambda _, value: type(value) is int,
    'number': lambda _, value: type(value) is int or (type(value) is float and math.isfinite(value)),
    'boolean': lambda _, value: type(value) is bool,
    'string': lambda _, value: type(value) is str,
    'array': lambda _, value: type(value) is list,
    'object': lambda _, value: type(value) is dict,
})
StrictValidator = validators.extend(Draft202012Validator, type_checker=_STRICT_TYPES)

_JSON_DEFINITION = {'anyOf': [
    {'type': ['null', 'boolean', 'integer', 'number', 'string']},
    {'type': 'array', 'items': {'$ref': '#/$defs/JsonValue'}},
    {'type': 'object', 'additionalProperties': {'$ref': '#/$defs/JsonValue'}},
]}


def _complete_schema(schema):
    """只有声明实际引用异构 JSON 时才附加递归定义，所有嵌套字段共享根引用。"""
    def referenced(node):
        if not isinstance(node, dict):
            return False
        if node.get('$ref') == '#/$defs/JsonValue':
            return True
        # 只遍历本编译器生成的 Schema 子节点，default/enum/说明中的字面数据不是引用。
        children = list(node.get('properties', {}).values())
        for keyword in ('anyOf', 'oneOf'):
            children.extend(node.get(keyword, []))
        children.extend(node.get(keyword) for keyword in ('items', 'additionalProperties'))
        return any(referenced(child) for child in children)
    if not referenced(schema):
        return dict(schema)
    return {**schema, '$defs': {'JsonValue': _JSON_DEFINITION}}


def _json(value):
    """转换数据类，拒绝非 JSON 值，不做字符串或数值类型转换。"""
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _json(getattr(value, item.name)) for item in fields(value)}
    if type(value) is dict:
        if any(type(key) is not str for key in value):
            raise DeclarationError('JSON 对象键必须是字符串')
        return {key: _json(item) for key, item in value.items()}
    if type(value) is list:
        return [_json(item) for item in value]
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise DeclarationError('声明或结果包含非 JSON 值')


def _default(value):
    """注册阶段拒绝共享可变默认值，包括嵌套容器和可变数据类。"""
    if type(value) in (list, dict, set, bytearray):
        raise DeclarationError('默认值不得为共享可变对象，请使用 None 或不可变值')
    if type(value) is tuple:
        for item in value:
            _default(item)
    if is_dataclass(value) and not isinstance(value, type):
        if not value.__dataclass_params__.frozen:
            raise DeclarationError('数据类默认值必须冻结')
        for item in fields(value):
            _default(getattr(value, item.name))
    return _json(value)


def _check(schema, value):
    # JSON Schema 不限制 Python 对象键的类型，进入校验前补上真实 JSON 边界。
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise SchemaValidationError('参数或结果必须为有效 JSON') from exc
    def valid_keys(item):
        if isinstance(item, dict):
            return all(type(key) is str and valid_keys(child) for key, child in item.items())
        return all(valid_keys(child) for child in item) if isinstance(item, list) else True
    if not valid_keys(value):
        raise SchemaValidationError('JSON 对象键必须为字符串')
    error = next(StrictValidator(_complete_schema(schema)).iter_errors(value), None)
    if error is not None:
        raise _schema_failure(error)


def _parts(annotation):
    if get_origin(annotation) is Annotated:
        base, *metadata = get_args(annotation)
        if len(metadata) != 1 or not isinstance(metadata[0], Param):
            raise DeclarationError('Annotated 只接受一个 Param')
        return base, metadata[0]
    return annotation, None


def schema_for(annotation, *, seen=()):
    """首版支持明确 JSON 类型；未支持类型不退化为无约束 Schema。"""
    annotation, param = _parts(annotation)
    origin, args = get_origin(annotation), get_args(annotation)
    primitives = {str: 'string', int: 'integer', float: 'number', bool: 'boolean', type(None): 'null'}
    if annotation is JsonValue:
        schema = {'$ref': '#/$defs/JsonValue'}
    elif annotation in primitives:
        schema = {'type': primitives[annotation]}
    elif origin is Literal:
        if not args or any(value is not None and type(value) not in (str, int, float, bool) for value in args):
            raise DeclarationError('Literal 只接受 JSON 标量')
        kinds = list(dict.fromkeys(primitives[type(value)] for value in args))
        schema = {'type': kinds[0] if len(kinds) == 1 else kinds, 'enum': [_json(value) for value in args]}
    elif origin in (Union, types.UnionType):
        schema = {'anyOf': [schema_for(item, seen=seen) for item in args]}
    elif origin is list:
        schema = {'type': 'array', 'items': schema_for(args[0], seen=seen)}
    elif origin is dict and len(args) == 2 and args[0] is str:
        schema = {'type': 'object', 'additionalProperties': schema_for(args[1], seen=seen)}
    elif isinstance(annotation, type) and is_dataclass(annotation):
        if annotation in seen:
            raise DeclarationError('首版不接受递归数据类')
        hints = get_type_hints(annotation, include_extras=True)
        properties, required = {}, []
        for item in fields(annotation):
            if not item.init:
                raise DeclarationError('声明数据类的字段必须参与构造')
            # 工作进程按值冻结测试/用户声明时，哨兵身份可能变化，但哨兵类型不变。
            if not isinstance(item.default_factory, type(MISSING)):
                raise DeclarationError('声明数据类不执行 default_factory，请使用明确不可变默认值')
            child = schema_for(hints[item.name], seen=(*seen, annotation))
            if isinstance(item.default, type(MISSING)):
                required.append(item.name)
            else:
                child['default'] = _default(item.default)
                _check(child, child['default'])
            properties[item.name] = child
        schema = {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}
    else:
        raise DeclarationError(f'未支持的工具声明类型：{annotation}')
    if param is not None:
        if not isinstance(param.description, str) or not param.description.strip():
            raise DeclarationError('Param 说明不能为空')
        schema['description'] = param.description.strip() + (f'（单位：{param.unit}）' if param.unit else '')
        constraints = {'ge': 'minimum', 'le': 'maximum', 'min_length': 'minLength',
                       'max_length': 'maxLength', 'min_items': 'minItems', 'max_items': 'maxItems', 'pattern': 'pattern'}
        for attribute, key in constraints.items():
            value = getattr(param, attribute)
            if value is not None:
                accepted = {'integer', 'number'} if attribute in {'ge', 'le'} else {'array'} if attribute.endswith('items') else {'string'}
                branches = schema.get('anyOf', [schema])
                kinds = {kind for branch in branches for kind in ([branch.get('type')] if isinstance(branch.get('type'), str) else branch.get('type', []))} - {'null'}
                if not kinds or not kinds <= accepted:
                    raise DeclarationError(f'Param {attribute} 与参数类型不匹配')
                schema[key] = value
        for lower, upper in (('minimum', 'maximum'), ('minLength', 'maxLength'), ('minItems', 'maxItems')):
            if lower in schema and upper in schema and schema[lower] > schema[upper]:
                raise DeclarationError('Param 下界不得大于上界')
        if param.discriminator is not None:
            if origin not in (Union, types.UnionType):
                raise DeclarationError('判别字段只适用于数据类联合')
            tags = []
            for branch in schema['anyOf']:
                field = branch.get('properties', {}).get(param.discriminator, {})
                tag = field.get('enum', [])
                if param.discriminator not in branch.get('required', []) or len(tag) != 1:
                    raise DeclarationError('联合每个分支须有必填的单值 Literal 判别字段')
                tags.extend(tag)
            if len({json.dumps(tag) for tag in tags}) != len(tags):
                raise DeclarationError('联合判别字段值必须唯一')
            schema['oneOf'] = schema.pop('anyOf')
        try:
            Draft202012Validator.check_schema(schema)
        except Exception as exc:
            raise DeclarationError('Param 约束不是有效 JSON Schema') from exc
    return schema


def _construct(annotation, value):
    """递归严格校验并绑定默认值；只在整个对象合法后构造数据类。"""
    _check(schema_for(annotation), value)
    annotation, _ = _parts(annotation)
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (Union, types.UnionType):
        for branch in args:
            try:
                return _construct(branch, value)
            except SchemaValidationError:
                continue
        raise SchemaValidationError('参数不满足任何联合分支')
    if isinstance(annotation, type) and is_dataclass(annotation):
        hints = get_type_hints(annotation, include_extras=True)
        return annotation(**{item.name: _construct(hints[item.name], value[item.name])
                             if item.name in value else item.default for item in fields(annotation)})
    if origin is list:
        return [_construct(args[0], item) for item in value]
    if origin is dict:
        return {key: _construct(args[1], item) for key, item in value.items()}
    return value


def _resource_targets(annotation, parts):
    """注册时验证路径选择器，避免拼错字段后直到写入准备阶段才失败。"""
    annotation, _ = _parts(annotation)
    origin, args = get_origin(annotation), get_args(annotation)
    if origin in (Union, types.UnionType):
        return [target for branch in args if branch is not type(None) for target in _resource_targets(branch, parts)]
    if not parts:
        if annotation is not str:
            raise DeclarationError('资源选择器必须指向字符串路径')
        return [annotation]
    if origin is list and parts[0] == '*':
        return _resource_targets(args[0], parts[1:])
    if isinstance(annotation, type) and is_dataclass(annotation):
        hints = get_type_hints(annotation, include_extras=True)
        if parts[0] in hints:
            return _resource_targets(hints[parts[0]], parts[1:])
    raise DeclarationError('资源选择器包含不存在的字段或错误的列表层级')


def service_arguments(bound):
    """把类型化输入交给业务服务；只省略可选参数，不删除异构 JSON 中的 null。"""
    def value(item):
        if is_dataclass(item) and not isinstance(item, type):
            return {part.name: value(getattr(item, part.name)) for part in fields(item)
                    if getattr(item, part.name) is not None}
        if isinstance(item, list):
            return [value(child) for child in item]
        if isinstance(item, dict):
            return {key: value(child) for key, child in item.items()}
        return item
    return {key: value(item) for key, item in bound.items() if item is not None}


def prepare_service(context, bound, factory):
    """每次调用创建一个业务服务，准备与执行共用，状态不写入共享模块。"""
    context._declared_service = factory()
    return context._declared_service.prepare(context, service_arguments(bound))


def execute_service(context, bound):
    """在已有受控工作进程内执行刚刚准备的同一业务服务。"""
    return context._declared_service.execute(context, service_arguments(bound))


@dataclass(frozen=True)
class ToolDefinition:
    """不可直接调用的工具声明；生产执行必须经注册表和受控 Runtime。"""

    handler: object
    signature: inspect.Signature
    hints: tuple
    name: str
    description: str
    category: str
    parameters_json: str
    result_json: str
    result_type: object
    options: tuple
    resources: tuple
    fingerprint: str
    unpack: str | None = None
    prepare: object = None
    observe: object = None
    validate: object = None

    @property
    def parameters(self):
        return json.loads(self.parameters_json)

    @property
    def result_schema(self):
        return json.loads(self.result_json)

    def bind(self, arguments):
        _check(self.parameters, arguments)
        hints = dict(self.hints)
        if self.unpack is not None:
            bound = {self.unpack: _construct(hints[self.unpack], arguments)}
            if self.validate is not None:
                self.validate(bound)
            return bound
        bound = {}
        for item in list(self.signature.parameters.values())[1:]:
            value = arguments[item.name] if item.name in arguments else _json(item.default)
            bound[item.name] = _construct(hints[item.name], value)
        if self.validate is not None:
            self.validate(bound)
        return bound

    def descriptor(self, *, enabled=True):
        spec = ToolSpec(parameters=self.parameters, **dict(self.options))
        spec.validate()
        return ToolDescriptor(self.name, enabled, self.category, self.description,
                              Path(inspect.getfile(self.handler)).resolve().parent, spec, declaration=self)

    def implementation(self):
        return DeclaredImplementation(self)


class DeclaredImplementation:
    """把已编译声明接入现有 prepare／execute／observe 工作进程协议。"""

    def __init__(self, definition):
        self.definition = definition
        self._observations = ()

    def prepare(self, context, arguments):
        bound = self.definition.bind(arguments)
        context.resources = {}
        for resource in self.definition.resources:
            values = [bound]
            for part in resource.parameter.split('.'):
                values = [child for value in values if value is not None
                          for child in (list(value) if part == '*' else
                                        [value.get(part)] if isinstance(value, dict) else [getattr(value, part)])]
            paths = []
            for value in values:
                if value is None:
                    continue
                path = Path(value)
                if not path.is_absolute():
                    path = (context.access.output if resource.base == 'output' else context.access.workspace) / path
                if isinstance(resource, ReadPath):
                    paths.append(context.access.read(path))
                elif resource.base == 'output':
                    paths.append(context.access.write(value, overwrite=True))
                else:
                    paths.append(context.access.workspace_path(path))
            context.resources[resource.parameter] = paths if '*' in resource.parameter else next(iter(paths), None)
        context.plan = self.definition.prepare(context, bound) if self.definition.prepare is not None else None
        if isinstance(context.plan, dict) and 'args' in context.plan:
            # 预览保存模型原始请求；绑定后的默认值已参与实际目标解析和声明版本。
            context.plan = {**context.plan, 'args': arguments}
        return context.plan

    def execute(self, context, arguments):
        result = self.definition.handler(context, **self.definition.bind(arguments))
        metadata = result if isinstance(result, ToolResult) else None
        try:
            raw = metadata.data if metadata is not None else result
            payload = _json(dict(raw) if isinstance(raw, PartialToolResult) else raw)
            _check(self.definition.result_schema, payload)
        except (DeclarationError, SchemaValidationError, RecursionError) as exc:
            raise ToolError('invalid_result', '工具返回值不符合声明类型') from exc
        if not isinstance(payload, dict):
            payload = {'value': payload}
        if metadata is not None:
            try:
                if type(metadata.outcome) is not str or metadata.outcome not in {'complete', 'partial'} or (metadata.outcome == 'partial') != (metadata.error is not None):
                    raise ValueError('部分结果与错误状态不一致')
                for refs in (metadata.source_refs, metadata.artifact_refs):
                    if type(refs) is not tuple or any(type(ref) is not str or not ref for ref in refs):
                        raise ValueError('结果引用必须为非空字符串元组')
                if metadata.error is not None:
                    if not isinstance(metadata.error, Failure):
                        raise ValueError('结果错误类型无效')
                    _check(schema_for(Failure), _json(metadata.error))
                    if not metadata.error.code or not metadata.error.message:
                        raise ValueError('结果错误说明不能为空')
                if metadata.continuation is not None:
                    if not isinstance(metadata.continuation, Continuation):
                        raise ValueError('续读元数据类型无效')
                    _check(schema_for(Continuation), _json(metadata.continuation))
                if type(metadata.observations) is not tuple:
                    raise ValueError('结果观察必须为元组')
                from genesisai.core.tools.observations import Observation
                for observation in metadata.observations:
                    if not isinstance(observation, Observation):
                        raise ValueError('结果观察类型无效')
                    observation.validate()
            except (DeclarationError, SchemaValidationError, ValueError, TypeError) as exc:
                raise ToolError('invalid_result', '工具返回了无效的结果元数据') from exc
            if metadata.source_refs:
                payload['source_refs'] = list(metadata.source_refs)
            if metadata.artifact_refs:
                payload['artifact_refs'] = list(metadata.artifact_refs)
            if metadata.continuation is not None:
                payload['continuation'] = _json(metadata.continuation)
            self._observations = metadata.observations
            if metadata.error is not None:
                partial = PartialToolResult(metadata.error.code, metadata.error.message, **payload)
                partial.error['retryable'] = metadata.error.retryable
                return partial
        if isinstance(result, PartialToolResult):
            partial = PartialToolResult(result.error['code'], result.error['message'], **payload)
            partial.error = dict(result.error)
            return partial
        return payload

    def observe(self, arguments, payload):
        observed = self.definition.observe(arguments, payload) if self.definition.observe is not None else ()
        return [*observed, *self._observations]


def tool(handler=None, *, name=None, category='kernel', routes=(), resources=(), access=None, unpack=None,
         execution=Foreground(), prepare=None, observe=None, validate=None,
         availability=Availability(), output=Output(), examples=(), history_lookup=False,
         launches_service=False, awaits_input=False, completion_field=None, requires_acceptance=False):
    """编译声明，不全局注册、不启动服务、不在导入时执行业务函数。"""
    def compile_function(fn):
        signature = inspect.signature(fn)
        try:
            hints = get_type_hints(fn, include_extras=True)
        except (NameError, TypeError) as exc:
            raise DeclarationError('无法解析工具类型注解') from exc
        parameters = list(signature.parameters.values())
        if (not parameters or parameters[0].name != 'ctx' or hints.get('ctx') is not ToolContext
                or parameters[0].kind not in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)):
            raise DeclarationError('首参数必须是运行时注入的 ctx: ToolContext')
        description = inspect.getdoc(fn)
        tool_name = name or fn.__name__
        if not description or not re.fullmatch(r'[a-z][a-z0-9_]{1,63}', tool_name):
            raise DeclarationError('工具名称或说明无效')
        properties, required = {}, []
        for item in parameters[1:]:
            if item.kind is not inspect.Parameter.KEYWORD_ONLY:
                raise DeclarationError('工具参数必须是显式关键字参数，不接受可变参数')
            annotation = hints.get(item.name)
            if _parts(annotation)[1] is None:
                raise DeclarationError(f'参数 {item.name} 必须声明类型与 Param 说明')
            schema = schema_for(annotation)
            if item.default is inspect.Parameter.empty:
                required.append(item.name)
            else:
                schema['default'] = _default(item.default)
                _check(schema, schema['default'])
            properties[item.name] = schema
        result_type = hints.get('return')
        if get_origin(result_type) is ToolResult:
            result_type, = get_args(result_type)
        result_schema = _complete_schema(schema_for(result_type))
        parameters_schema = _complete_schema({'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False})
        if unpack is not None:
            if list(properties) != [unpack] or required != [unpack]:
                raise DeclarationError('展开请求必须是唯一必填关键字参数')
            request_schema = properties[unpack]
            variants = request_schema.get('oneOf', request_schema.get('anyOf', [request_schema]))
            if any(branch.get('type') != 'object' or branch.get('additionalProperties') is not False for branch in variants):
                raise DeclarationError('展开请求必须是数据类或数据类联合')
            merged = {}
            for branch in variants:
                for key, value in branch['properties'].items():
                    alternatives = merged.setdefault(key, [])
                    if value not in alternatives:
                        alternatives.append(value)
            merged = {key: items[0] if len(items) == 1 else {'anyOf': items} for key, items in merged.items()}
            shared_required = [key for key in variants[0]['required'] if all(key in branch['required'] for branch in variants)]
            parameters_schema = _complete_schema({'type': 'object', 'properties': merged,
                'required': shared_required, 'additionalProperties': False,
                'oneOf' if 'oneOf' in request_schema else 'anyOf': variants})
        if validate is not None:
            if not inspect.getdoc(validate):
                raise DeclarationError('跨字段校验函数必须说明约束')
            description += '\n参数约束：' + inspect.getdoc(validate)
        for resource in resources:
            if not isinstance(resource, (ReadPath, WritePath)) or resource.parameter.split('.')[0] not in properties:
                raise DeclarationError('资源须绑定已声明参数')
            if resource.base not in {'workspace', 'output'}:
                raise DeclarationError('资源路径基准无效')
            top, *parts = resource.parameter.split('.')
            _resource_targets(hints[top], parts)
        if resources and access is not None:
            raise DeclarationError('静态资源已推导访问策略，不可重复手填 access')
        policy = access or (Access('write', 'output' if all(r.base == 'output' for r in resources if isinstance(r, WritePath)) else 'workspace')
                            if any(isinstance(r, WritePath) for r in resources)
                            else Access('read', 'authorized') if resources else Access())
        if not isinstance(policy, Access) or not isinstance(execution, (Foreground, Job)):
            raise DeclarationError('工具访问或执行策略类型无效')
        side_effect = policy.kind in {'write', 'shell'} or policy.mutates_state
        if side_effect and prepare is None:
            raise DeclarationError('有副作用的工具必须声明 prepare 以冻结操作预览')
        options = dict(permission=policy.kind, path_scope=policy.scope,
                       network=policy.kind == 'network', network_boundary=policy.network_boundary,
                       side_effect=side_effect, execution='job' if isinstance(execution, Job) else 'foreground',
                       timeout_seconds=execution.timeout_seconds,
                       execution_timeout_seconds=execution.execution_timeout_seconds if isinstance(execution, Job) else None,
                       routes=tuple(routes), platforms=availability.platforms, dependencies=availability.dependencies,
                       dependency_extra=availability.extra, max_output_chars=output.max_chars,
                       history_lookup=history_lookup, launches_service=launches_service, awaits_input=awaits_input,
                       completion_field=completion_field, requires_acceptance=requires_acceptance)
        definition = ToolDefinition(fn, signature, tuple(hints.items()), tool_name, description, category,
                                    json.dumps(parameters_schema), json.dumps(result_schema), result_type,
                                    tuple(options.items()), tuple(resources),
                                    _fingerprint(fn, (prepare, observe, validate), parameters_schema, result_schema, options, resources),
                                    unpack, prepare, observe, validate)
        definition.descriptor()
        for example in examples:
            definition.bind(example)
        return definition
    return compile_function(handler) if handler is not None else compile_function


def _fingerprint(handler, callbacks, parameters, result, options, resources):
    """编译时冻结声明与受信任运行时代码，不在回执复用时重新读取磁盘。"""
    code = [hashlib.sha256(marshal.dumps(fn.__code__)).hexdigest()
            for fn in (handler, *callbacks) if fn is not None]
    return digest({'input': parameters, 'output': result, 'options': options,
                   'resources': [_json(resource) for resource in resources], 'code': code, 'runtime': _runtime_revision()})


def _source_revision(root):
    """把共享业务与执行服务也纳入版本，不依赖不完整的静态导入图。"""
    return digest({str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
                   for family in ('core', 'shared') for path in sorted((root / family).rglob('*.py'))})


@lru_cache(maxsize=1)
def _runtime_revision():
    """应用代码升级后需重启服务；每个进程只读取一次自己的源码版本。"""
    return _source_revision(Path(__file__).resolve().parents[2])
