"""Tool Runtime 共用的声明、契约与 JSON Schema 参数校验。"""

from __future__ import annotations

import sys
import json
from functools import lru_cache
import importlib.util
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


class SchemaValidationError(Exception):
    """工具参数不满足 Schema。"""

    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.details = dict(details or {})


def _json_type(value) -> str:
    """只描述参数类型，不把参数正文带入诊断。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    return "non_json"


def _schema_failure(error) -> SchemaValidationError:
    """从 Schema 规则生成安全诊断，禁止使用可能回显实参的 error.message。"""
    if error.context:
        def leaves(item):
            return [child for branch in item.context for child in leaves(branch)] if item.context else [item]
        error = max(leaves(error), key=lambda item: (len(item.absolute_path), item.validator != 'type'))
    schema = error.schema if isinstance(error.schema, dict) else {}
    details = {
        "path": error.json_path,
        "constraint": error.validator or "schema",
        "actual_type": _json_type(error.instance),
    }
    expected = schema.get("type")
    if expected is not None:
        details["expected"] = expected
    bounds = {
        name: schema[name]
        for name in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                     "minLength", "maxLength", "minItems", "maxItems")
        if name in schema
    }
    if bounds:
        details["bounds"] = bounds
    if error.validator == "required":
        details["missing"] = [name for name in error.validator_value if name not in error.instance]
    message = f"字段 '{error.json_path}' 不满足 {details['constraint']} 约束"
    if expected is not None:
        expected_text = "/".join(expected) if isinstance(expected, list) else expected
        message += f"；期望类型 {expected_text}，实际类型 {details['actual_type']}"
    if error.validator in {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}:
        lower = schema.get("minimum", schema.get("exclusiveMinimum", "-∞"))
        upper = schema.get("maximum", schema.get("exclusiveMaximum", "+∞"))
        if type(error.instance) in (int, float):
            message += f"；实际 {error.instance}，允许范围 {lower}..{upper}"
    if details.get("missing"):
        message += "；缺少字段 " + ", ".join(details["missing"])
    return SchemaValidationError(message + "；请按工具 Schema 修正参数", details=details)


class SchemaConfigError(Exception):
    """工具 Schema 本身无效。"""


class Tool:
    """模型可见的工具元数据和参数约束。"""

    def __init__(self, *, name: str, description: str, parameters: dict):
        self.name = name
        self.description = description
        self.parameters = parameters

    def to_openai_format(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def _validate_args(self, args: object) -> None:
        validator = self._validate_schema()
        if not isinstance(args, dict):
            raise SchemaValidationError(
                f"工具参数必须是 JSON object；实际类型 {_json_type(args)}",
                details={"path": "$", "constraint": "type", "expected": "object",
                         "actual_type": _json_type(args)},
            )
        try:
            json.dumps(args, allow_nan=False)
        except (ValueError, TypeError, RecursionError) as exc:
            raise SchemaValidationError('工具参数必须是有限数值组成的有效 JSON 数据') from exc
        from referencing.exceptions import Unresolvable
        try:
            error = next(validator.iter_errors(args), None)
        except (Unresolvable, RecursionError) as exc:
            raise SchemaConfigError('工具 Schema 含不可解析或循环引用') from exc
        if error is not None:
            raise _schema_failure(error)

    def _validate_schema(self):
        schema = self.parameters
        if not isinstance(schema, dict) or schema.get('type') != 'object':
            raise SchemaConfigError('Schema 配置无效：parameters 必须声明 object 类型')
        if schema.get('additionalProperties') is not False:
            raise SchemaConfigError('Schema 配置无效：必须禁止未知参数')
        properties, required = schema.get('properties', {}), schema.get('required', [])
        if (not isinstance(properties, dict) or not isinstance(required, list)
                or any(not isinstance(name, str) or name not in properties for name in required)):
            raise SchemaConfigError('Schema 配置无效：required 必须引用已声明属性')
        try:
            encoded = json.dumps(schema, sort_keys=True, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as exc:
            raise SchemaConfigError('Schema 配置必须是有效 JSON 数据') from exc
        return _builtin_validator(encoded)


@lru_cache(maxsize=128)
def _builtin_validator(encoded):
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry
    schema = json.loads(encoded)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise SchemaConfigError('Schema 配置无效：' + exc.message) from exc
    return Draft202012Validator(schema, registry=Registry())


@dataclass(frozen=True)
class ToolSpec:
    """由内置代码固定的参数、安全与运行契约。"""

    parameters: dict
    permission: str
    path_scope: str = "none"
    network: bool = False
    network_boundary: str = 'public'
    side_effect: bool = False
    timeout_seconds: int = 30
    execution: str = 'foreground'
    execution_timeout_seconds: float | None = None
    max_output_chars: int = 12000
    platforms: tuple[str, ...] = ("win32", "linux", "darwin")
    dependencies: tuple[str, ...] = ()
    dependency_extra: str | None = None
    history_lookup: bool = False
    routes: tuple[str, ...] = ()
    launches_service: bool = False
    awaits_input: bool = False
    external_schema: bool = False
    completion_field: str | None = None
    requires_acceptance: bool = False

    def validate(self) -> None:
        import math
        if self.execution not in {'foreground', 'job'}:
            raise SchemaConfigError('Spec execution 必须是 foreground 或 job')
        if self.execution_timeout_seconds is not None and (
                type(self.execution_timeout_seconds) not in (int, float)
                or not math.isfinite(self.execution_timeout_seconds) or self.execution_timeout_seconds <= 0
                or self.execution != 'job'):
            raise SchemaConfigError('作业执行时限必须是正数，或不设置总时限')
        if self.execution == 'job' and (self.awaits_input or self.requires_acceptance or self.completion_field):
            raise SchemaConfigError('输入、注册验收和完成控制必须由前台处理')
        if type(self.requires_acceptance) is not bool or (self.requires_acceptance and (self.permission != "write" or not self.side_effect)):
            raise SchemaConfigError("用户验收操作必须是有副作用的 write 工具")
        if not isinstance(self.routes, tuple) or not all(isinstance(r, str) and r for r in self.routes):
            raise SchemaConfigError("Spec routes 必须是任务标签元组")
        if type(self.launches_service) is not bool or type(self.awaits_input) is not bool:
            raise SchemaConfigError("服务启动和用户提问标记必须为布尔值")
        if self.awaits_input and (self.permission != "core" or self.side_effect or self.launches_service):
            raise SchemaConfigError("提问工具必须为无副作用的 core 工具")
        if self.completion_field is not None and (not isinstance(self.completion_field, str) or not self.completion_field):
            raise SchemaConfigError("Spec completion_field 必须是结果中的文字字段名")
        if type(self.history_lookup) is not bool or (
            self.history_lookup and (self.side_effect or self.network or self.launches_service or self.awaits_input or self.permission not in {"read", "core"})
        ):
            raise SchemaConfigError("历史查阅工具必须只读且不访问网络")
        if self.permission not in {"core", "read", "write", "network", "shell"}:
            raise SchemaConfigError("Spec permission 无效")
        if self.path_scope not in {"none", "authorized", "output", "workspace"}:
            raise SchemaConfigError("Spec path_scope 无效")
        if not isinstance(self.network, bool) or not isinstance(self.side_effect, bool):
            raise SchemaConfigError("Spec 布尔字段无效")
        if self.network_boundary not in {'public', 'private'} or (self.network_boundary == 'private' and not self.network):
            raise SchemaConfigError('Spec network_boundary 必须是 public/private；private 仅适用于网络工具')
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, int) or self.timeout_seconds < 1:
            raise SchemaConfigError("Spec timeout_seconds 无效")
        if type(self.max_output_chars) is not int or self.max_output_chars < 256:
            raise SchemaConfigError("Spec max_output_chars 至少为 256，以容纳完整结果的引用")
        if not isinstance(self.platforms, tuple) or not self.platforms or any(not isinstance(item, str) for item in self.platforms):
            raise SchemaConfigError("Spec platforms 无效")
        if not isinstance(self.dependencies, tuple) or any(not isinstance(item, str) or not item for item in self.dependencies):
            raise SchemaConfigError("Spec dependencies 无效")
        if self.dependency_extra is not None and (not isinstance(self.dependency_extra, str) or not self.dependency_extra.isidentifier()):
            raise SchemaConfigError('Spec dependency_extra 必须是可选依赖组名')
        if self.permission == "network" and not self.network:
            raise SchemaConfigError("网络工具必须声明 network=True")
        if self.permission != "network" and self.network:
            raise SchemaConfigError("非网络工具不能声明 network=True")
        if self.permission == "write" and not self.side_effect:
            raise SchemaConfigError("写入工具必须声明 side_effect=True")
        if self.permission == "shell" and not self.side_effect:
            raise SchemaConfigError("Shell 工具必须声明 side_effect=True")
        if self.path_scope == "authorized" and self.permission != "read":
            raise SchemaConfigError("authorized 路径只适用于只读工具")
        if self.path_scope == "output" and self.permission != "write":
            raise SchemaConfigError("output 路径只适用于写入工具")
        if self.path_scope == "workspace" and self.permission not in {"read", "write", "shell"}:
            raise SchemaConfigError("workspace 路径不适用于当前权限")
        if self.external_schema:
            from .external_schema import validator
            validator(self.parameters)
            return
        Tool(name="spec_check", description="spec", parameters=self.parameters)._validate_schema()

    def unavailable_reason(self) -> str | None:
        if sys.platform not in self.platforms:
            return f"当前平台 {sys.platform} 不受支持"
        missing = [name for name in self.dependencies if importlib.util.find_spec(name) is None]
        return (('缺少可选依赖，请安装 genesisai[' + self.dependency_extra + ']：')
                if self.dependency_extra else '缺少可选依赖：') + ', '.join(missing) if missing else None


@dataclass(frozen=True)
class ToolDescriptor:
    """声明编译结果或外部提供方的只读注册项。"""

    name: str
    enabled: bool
    category: str
    description: str
    directory: Path
    spec: ToolSpec
    source: str = "builtin"
    scope: str = "application"
    provider: str | None = None
    declaration: object | None = None

    @property
    def definition_fingerprint(self):
        """内置使用冻结源码版本，外部适配使用提供方和契约版本。"""
        if self.declaration is not None:
            return self.declaration.fingerprint
        from genesisai.shared.security import digest
        return digest({'name': self.name, 'source': self.source, 'scope': self.scope,
                       'provider': self.provider, 'spec': asdict(self.spec)})

    def validate_arguments(self, args):
        if self.declaration is not None:
            self.declaration.bind(args)
            return
        if self.spec.external_schema:
            from .external_schema import validator
            if not isinstance(args, dict):
                raise SchemaValidationError(
                    f"工具参数必须是 JSON object；实际类型 {_json_type(args)}",
                    details={"path": "$", "constraint": "type", "expected": "object",
                             "actual_type": _json_type(args)},
                )
            error = next(validator(self.spec.parameters).iter_errors(args), None)
            if error:
                raise _schema_failure(error)
        else:
            Tool(name=self.name, description=self.description, parameters=self.spec.parameters)._validate_args(args)

    def definition(self) -> dict:
        return Tool(name=self.name, description=self.description, parameters=self.spec.parameters).to_openai_format()


class PartialToolResult(dict):
    """A failed operation with known partial results and observations."""
    def __init__(self, code, message, /, **data):
        super().__init__(data)
        self.error = {"code": code, "message": message, "retryable": False}


class HostBoundTool:
    """Adapter for a persistent host-owned service, e.g. a live MCP connection."""

    def __init__(self, service):
        self.host_service = service


@dataclass
class ToolContext:
    """工具实现可使用的受控运行依赖。"""

    store: Any
    access: Any
    network: Any
    providers: list
    runtime: Any = None
    # Explicitly injected live clients keep their identity on the host.
    hosted_network: bool = True
    hosted_providers: bool = True
    call_id: str | None = None
    authorization: dict | None = None
    resources: dict = field(default_factory=dict)
    plan: object = None


def object_schema(required: list[str], **properties) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
