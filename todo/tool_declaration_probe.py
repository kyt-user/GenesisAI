"""在隔离会话中验证装饰器声明与现有工具执行链，不安装正式接口。"""

import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
from dataclasses import asdict, dataclass, fields, is_dataclass
from typing import Annotated, get_args, get_origin, get_type_hints

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from jsonschema import Draft202012Validator
from genesisai.core.tools.base import ToolContext, ToolDescriptor, ToolSpec
from genesisai.shared.security import ToolError


@dataclass(frozen=True)
class Param:
    description: str
    ge: int | None = None
    le: int | None = None


@dataclass(frozen=True)
class ReadPath:
    parameter: str


def schema_for(annotation):
    """只支持探针实际用到的类型，不支持的类型明确拒绝。"""
    if get_origin(annotation) is Annotated:
        base, *metadata = get_args(annotation)
        if len(metadata) != 1 or not isinstance(metadata[0], Param):
            raise ValueError("探针字段必须使用一个 Param")
        schema = schema_for(base)
        param = metadata[0]
        if not param.description.strip():
            raise ValueError("参数说明不能为空")
        schema["description"] = param.description
        if param.ge is not None:
            schema["minimum"] = param.ge
        if param.le is not None:
            schema["maximum"] = param.le
        return schema
    primitives = {str: "string", int: "integer", bool: "boolean"}
    if annotation in primitives:
        return {"type": primitives[annotation]}
    if isinstance(annotation, type) and is_dataclass(annotation):
        hints = get_type_hints(annotation, include_extras=True)
        return {"type": "object", "additionalProperties": False,
                "properties": {f.name: schema_for(hints[f.name]) for f in fields(annotation)},
                "required": [f.name for f in fields(annotation)]}
    raise ValueError(f"探针不支持类型：{annotation}")


@dataclass(frozen=True)
class Declaration:
    handler: object
    signature: object
    parameters: dict
    result_schema: dict
    resources: tuple

    def descriptor(self):
        return ToolDescriptor(
            self.handler.__name__, True, "kernel", inspect.getdoc(self.handler), REPO / "todo",
            ToolSpec(parameters=self.parameters,
                     permission="read" if self.resources else "core",
                     path_scope="authorized" if self.resources else "none"),
        )


def tool(handler=None, *, resources=()):
    """将单份函数声明编译为现有运行时可以使用的描述符。"""
    def compile_function(fn):
        signature = inspect.signature(fn)
        hints = get_type_hints(fn, include_extras=True)
        params = list(signature.parameters.values())
        if not params or params[0].name != "ctx" or hints.get("ctx") is not ToolContext:
            raise ValueError("首参数必须是注入的 ToolContext")
        if not inspect.getdoc(fn):
            raise ValueError("缺少工具说明")
        properties, required = {}, []
        for param in params[1:]:
            if param.kind is not inspect.Parameter.KEYWORD_ONLY:
                raise ValueError("模型参数必须为显式关键字参数")
            hint = hints.get(param.name)
            if get_origin(hint) is not Annotated:
                raise ValueError("模型参数缺少类型或 Param 说明")
            schema = schema_for(hint)
            if param.default is inspect.Parameter.empty:
                required.append(param.name)
            else:
                Draft202012Validator(schema).validate(param.default)
                schema["default"] = param.default
            properties[param.name] = schema
        for resource in resources:
            if not isinstance(resource, ReadPath) or properties.get(resource.parameter, {}).get("type") != "string":
                raise ValueError("读取资源必须绑定字符串参数")
        parameters = {"type": "object", "properties": properties,
                      "required": required, "additionalProperties": False}
        result_schema = schema_for(hints.get("return"))
        Draft202012Validator.check_schema(parameters)
        Draft202012Validator.check_schema(result_schema)
        return Declaration(fn, signature, parameters, result_schema, tuple(resources))
    return compile_function(handler) if handler is not None else compile_function


class Adapter:
    """仅供探针桥接现有 prepare／execute 协议，不作为兼容层安装。"""
    def __init__(self, declaration):
        self.declaration = declaration

    def prepare(self, context, args):
        for resource in self.declaration.resources:
            context.access.read(args[resource.parameter])
        return None

    def execute(self, context, args):
        declaration = self.declaration
        bound = declaration.signature.bind(context, **args)
        bound.apply_defaults()
        result = declaration.handler(*bound.args, **bound.kwargs)
        payload = asdict(result) if is_dataclass(result) else result
        if not Draft202012Validator(declaration.result_schema).is_valid(payload):
            raise ToolError("invalid_result", "工具返回值不符合声明类型")
        return payload


@dataclass(frozen=True)
class SumResult:
    total: int
    worker_pid: int
    call_id: str


@tool
def probe_sum(ctx: ToolContext, *,
              value: Annotated[int, Param("初始整数", ge=0)],
              increment: Annotated[int, Param("增加值", ge=1, le=10)] = 2) -> SumResult:
    """计算整数之和，并返回执行进程与调用标识以核实运行链。"""
    return SumResult(value + increment, os.getpid(), ctx.call_id)


@dataclass(frozen=True)
class ReadResult:
    text: str


@tool(resources=(ReadPath("path"),))
def probe_read(ctx: ToolContext, *,
               path: Annotated[str, Param("工作区内 UTF-8 文本文件路径")]) -> ReadResult:
    """读取隔离夹具中的中文文本。"""
    target = ctx.access.read(path)
    return ReadResult(target.read_text(encoding="utf-8"))


@tool
def probe_bad_result(ctx: ToolContext) -> ReadResult:
    """故意返回错误类型以验证结果校验。"""
    return {"text": 123}


def main():
    root = Path(tempfile.mkdtemp(prefix="genesis-declaration-probe-"))
    workspace = root / "workspace"
    workspace.mkdir()
    (workspace / "sample.txt").write_text("中文内容：探针正常", encoding="utf-8")
    (root / "outside.txt").write_text("隔离夹具中未授权的文件", encoding="utf-8")
    state, output = root / "state", root / "output"
    os.environ.update(GENESISAI_HOME=str(state), GENESISAI_CONFIG_DIR=str(root / "config"),
                      GENESISAI_MODEL_CATALOG_OFFLINE="1")
    from genesisai.core.persistence.session import Session
    from genesisai.core.tools.tool_runtime import ToolRuntime
    from genesisai.shared.security import Access

    store = Session(state, workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(output),
                       run_id="run_declaration_probe", permission_mode="auto")
    store.record.run_runtime.update(profile="local_files", protocols=["local_files", "coding"],
                                    objective="验证隔离的工具声明探针")
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], output, state, workspace_root=workspace),
                          providers=[], permission_mode="auto")
    runtime.tasks.begin_task("验证隔离的工具声明探针", run_id="run_declaration_probe")
    evidence = {"fixture_root": str(root), "host_pid": os.getpid(), "cases": [], "definitions": []}
    destination = REPO / "todo" / "2026-12-08-tool-declaration-probe-verified.json"

    def check(label, passed, detail):
        evidence["cases"].append({"label": label, "passed": bool(passed), "detail": detail})
        print(json.dumps({"label": label, "passed": bool(passed)}, ensure_ascii=False), flush=True)

    def call(name, args, call_id=None):
        request = {"id": call_id or f"decl_{len(evidence['cases'])}", "name": name,
                   "arguments": json.dumps(args, ensure_ascii=False)}
        result = runtime.execute(request)
        return {"request": request, "result": result, "model_content": runtime.model_content(request, result)}

    try:
        for declaration in (probe_sum, probe_read, probe_bad_result):
            runtime.register_tool(declaration.descriptor(), Adapter(declaration))
        definitions = runtime.definitions(names=["probe_sum", "probe_read", "probe_bad_result"])
        evidence["definitions"] = definitions
        schema = next(d["function"]["parameters"] for d in definitions if d["function"]["name"] == "probe_sum")
        check("定义生成与上下文隐藏", schema["required"] == ["value"] and "ctx" not in schema["properties"]
              and schema["properties"]["increment"]["default"] == 2, schema)
        first = call("probe_sum", {"value": 3}, "decl_default")
        data = first["result"].get("data") or {}
        check("默认值经真实工作进程执行", first["result"].get("ok") and data.get("total") == 5
              and data.get("worker_pid") != os.getpid() and data.get("call_id") == "decl_default", first)
        repeated = call("probe_sum", {"value": 3}, "decl_default")
        check("重复调用复用账本结果", repeated["result"] == first["result"], repeated)
        changed = call("probe_sum", {"value": 4}, "decl_default")
        check("相同标识不同参数被拒绝", (changed["result"].get("error") or {}).get("code") == "duplicate_call_id", changed)
        explicit = call("probe_sum", {"value": 3, "increment": 4})
        check("显式覆盖默认值", (explicit["result"].get("data") or {}).get("total") == 7, explicit)
        for label, args in [("缺必填参数", {}), ("拒绝数字字符串", {"value": "3"}),
                            ("拒绝布尔值充当整数", {"value": True}),
                            ("范围约束", {"value": 3, "increment": 20}),
                            ("拒绝注入上下文", {"value": 3, "ctx": {}})]:
            row = call("probe_sum", args)
            error = row["result"].get("error") or {}
            check(label, error.get("code") == "validation_error" and error.get("execution_state") == "not_started", row)
        read = call("probe_read", {"path": "sample.txt"})
        check("读取真实中文文件", (read["result"].get("data") or {}).get("text") == "中文内容：探针正常", read)
        allowed = call("probe_read", {"path": str(root / "outside.txt")})
        check("自动模式遵循现有主机访问策略", allowed["result"].get("ok") is True, allowed)
        runtime.set_permission("user")
        denied = call("probe_read", {"path": str(root / "outside.txt")})
        error = denied["result"].get("error") or {}
        check("用户模式拒绝未授权资源", error.get("code") == "permission_denied"
              and error.get("execution_state") == "not_started", denied)
        invalid = call("probe_bad_result", {})
        check("输出类型错误被拒绝", (invalid["result"].get("error") or {}).get("code") == "invalid_result", invalid)
        try:
            runtime.register_tool(probe_sum.descriptor(), Adapter(probe_sum))
        except ValueError as exc:
            check("拒绝重复注册", True, str(exc))
        else:
            check("拒绝重复注册", False, "未拒绝")

        def missing_annotation(ctx: ToolContext, *, value) -> ReadResult:
            """用于检查不完整声明。"""
            return ReadResult(str(value))
        try:
            tool(missing_annotation)
        except ValueError as exc:
            check("缺少参数声明立即报错", True, str(exc))
        else:
            check("缺少参数声明立即报错", False, "未拒绝")
    finally:
        runtime.close()
        evidence["summary"] = {"total": len(evidence["cases"]),
                               "passed": sum(c["passed"] for c in evidence["cases"])}
        destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence["summary"], ensure_ascii=False))
    return int(evidence["summary"]["total"] != evidence["summary"]["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
