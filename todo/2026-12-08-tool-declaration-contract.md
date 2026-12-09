# 工具声明格式与 @tool 公共抽象

日期：2026-12-08；实施更新：2026-12-09。状态：本文保留设计草案与原始示例，当前生产 API、42 个入口迁移、验收证据及边界见[实施记录](2026-12-09-tool-declarations.md)。属于[工具体系重设计](2026-12-08-tool-system-redesign.md)的 TOOL-01。

历史最小可行性已有[真实运行探针](2026-12-08-tool-declaration-probe.md)：16 项检查通过，单份函数声明生成 Schema 并经现有工作进程执行；仅覆盖声明与调用的基本链路，该时点尚未完成完整 API；当前实施状态以上述实施记录为准。

## 1. 作者只维护一份定义

建议以 Python 函数作为工具入口：`@tool` 声明运行属性，函数签名声明输入和输出，中文文档字符串说明用途，函数体调用业务逻辑。公共层负责生成 Schema、绑定默认值、校验、授权、执行、保存结果和呈现。

迁移前内置工具将名称与说明放在 `tool.yaml`，参数和策略放在 `spec.py`，行为放在 `implementation.py`；默认值与条件约束还可能另写在实现里。目标是消除这些重复事实来源。工具是否启用属于应用配置，不写进业务函数；用户／项目权限也不由装饰器授予。

目标目录示例（复杂工具允许保留目录，文件数量不是约束）：

```text
core/tools/
  declaration.py       # tool、Param 及声明编译
  contracts.py         # 输入输出、错误、执行策略等公共类型
  registry.py          # 唯一性、可用性与注册
  executor.py          # 统一调用流程
  ...                  # 继续复用现有账本、权限、工作进程与作业服务
core/extensions/tools/
  catalog.py           # 显式列出受信任的工具入口模块
  kernel/read_files/
    tool.py            # 参数、输出类型和 @tool 入口
    service.py         # 必要时拆出的业务实现
```

这里是职责与目标布局建议，实施时优先整理现有组件，不要求为了文件名整体搬迁。

## 2. 一个普通工具的格式

下面的 `read_text` 是声明格式示例，不表示新增一个与 `read_files` 重复的产品工具。`TextPage` 由公共文件服务返回，字段定义同样用于结果校验。

```python
from dataclasses import dataclass
from typing import Annotated

from genesisai.core.tools import (
    Param, ReadPath, ToolContext, ToolResult, tool,
)


@dataclass(frozen=True)
class TextPage:
    path: str
    text: str
    sha256: str
    next_offset: int | None


@tool(
    category="kernel",
    resources=(ReadPath("path", base="workspace"),),
)
def read_text(
    ctx: ToolContext,
    *,
    path: Annotated[str, Param("文件路径；相对路径基于工作区", min_length=1)],
    offset: Annotated[int, Param("起始字符位置，从 0 开始", ge=0)] = 0,
    limit: Annotated[int, Param("本页最多返回的字符数", ge=1, le=20000)] = 8000,
) -> ToolResult[TextPage]:
    """分页读取 UTF-8 文本文件；二进制文件请使用对应格式工具。"""
    return ctx.files.read_text_page(
        ctx.resources["path"], offset=offset, limit=limit,
    )
```

`ctx.files.read_text_page` 是计划提取的公共服务：读取已解析且获准的资源，生成内容、来源引用和续读信息。示例中的 `ctx.resources` 由运行时绑定，业务函数不再根据当前工作目录另算路径。

最小声明可以使用 `@tool`，名称默认取函数名，说明取文档字符串；有配置时用 `@tool(...)`。缺少参数类型、必要说明或输出类型时报定义错误，不从模糊文案猜类型。无资源和副作用的纯计算工具不需要填写读写策略。文件、网络和命令工具必须声明其资源与效果。

## 3. 参数、默认值和 Schema

| 写法／来源 | 公共层负责的行为 |
| --- | --- |
| 函数名、文档字符串 | 生成工具名和用途说明；显式 `name=` 仅用于确有必要的稳定名称 |
| `str`、`int`、`float`、`bool`、`Literal`、列表与字符串键字典 | 生成 JSON 类型与枚举约束，严格校验，不将字符串数字或布尔值偷偷转换成整数 |
| `Annotated[T, Param(...)]` | 字段说明、取值范围、单位等；参数默认值只写在函数签名／数据类字段，`Param` 不再接受另一份默认值 |
| 无默认值的参数 | 必填；允许 `None` 不等于允许省略 |
| 有默认值的参数 | 可省略；同一默认值写入 Schema 并在执行前绑定、校验 |
| 数据类 | 嵌套对象和结构化输出；拒绝未知字段，递归校验后才构造对象 |
| 带 `Literal` 标签的数据类联合 | 多操作工具的不同参数形态；显式标明判别字段，生成对应分支约束 |
| `ToolContext` | 仅由运行时注入，不出现在模型参数中，模型不能传入或覆盖 |

首版只实现项目实际需要的类型集合，用现有 `jsonschema` 校验生成的标准 Schema，不额外创造一套通用数据建模框架。未支持的类型、任意 `Any`、`*args`、`**kwargs`、不可序列化或可变共享默认值在注册时拒绝；不退化成无约束参数。

例如 `editor` 的 create／replace／move 应各有自己的请求类型及必填字段，再用 `operation` 区分，避免在一个对象里挂大量可选字段。`line_end >= line_start` 等跨字段关系使用纯校验函数，并在模型可见说明中生成对应提示；不能只藏在执行函数中。模型提供方无法表达完整 Schema 时，适配层明确记录限制，运行时继续执行完整校验，不静默放宽。

首版保留 Python 标准库数据类和 `Annotated` 的方案；是否需要额外建模依赖，只有在代表链路验证确有收益后再决定。

## 4. @tool 声明哪些属性

| 配置 | 内容与默认原则 |
| --- | --- |
| `name`、`category`、`routes` | 名称默认函数名；分类与任务路由用于发现，不授予权限 |
| `resources` | 参数绑定的文件读取、写入、网络目标等；包含路径基准，规范化后用于授权与并发冲突判断 |
| `effects` | 进程启动、外部操作等不能由资源声明完整表达的效果；命令执行不能伪装成普通文件写入 |
| `execution` | 默认受控同步执行；长操作显式 `Job(...)`，提交和等待交给既有作业服务 |
| `prepare` | 可选准备函数，生成具体资源、改动预览与执行计划；复杂写入／命令操作需要 |
| `availability` | 平台、可选依赖、所需模型能力等；缺失时可发现并说明原因 |
| `output` | 模型可见结果预算及正文投影策略；采用公共默认值，不改变原始结果 |
| `examples` | 少量标准参数示例；构建时验证有效性，真实运行测试使用隔离夹具 |

资源声明推导通用读写需求，避免同时手填互相矛盾的 `permission`、`side_effect` 和路径声明。无法静态表达的需求由 `prepare` 给出具体计划，策略层核验其没有越过声明边界。重试由运行时结合操作幂等性和账本判断；首版不提供一个能够强行重试所有异常的 `retry=True`。

并发使用资源读写冲突规则，无关资源可并行。无法确定作用范围的命令采用保守串行策略，不能仅因装饰器缺少文件列表就视作无副作用。等待预算、执行时限、结果预算均有公共策略类型，单位写在字段名中；按需配置，不让普通工具填写整套运行参数。

## 5. 复杂工具：仍是一个入口，增加 prepare

```python
@tool(
    category="kernel",
    resources=(WritePath("request.path", base="workspace"),),
    prepare=prepare_edit,
    execution=Job(execution_timeout_seconds=60),
)
def edit_text(
    ctx: ToolContext,
    *,
    request: Annotated[EditRequest, Param("文本编辑请求")],
) -> ToolResult[EditReceipt]:
    """按已核对的编辑计划修改文件，并返回实际变更记录。"""
    return apply_edit(ctx, ctx.plan)
```

以上省略的 `EditRequest`、`EditReceipt`、`prepare_edit` 和 `apply_edit` 是各工具的业务类型与函数，不是框架自动生成的编辑行为。`WritePath` 与 `Job` 属于计划中的公共 API。

`prepare(ctx, 已校验参数对象) -> PreparedCall` 返回规范化参数、具体资源、预览及可序列化执行计划。准备阶段可做获准的必要读取与检查，不执行目标写入、不启动目标命令、不进行目标外部提交；资源声明已经满足需求时使用默认准备流程。

运行时冻结计划和授权摘要。执行阶段注入同一计划到 `ctx.plan`，禁止再次按另一组默认值重新解析目标。等待审批期间文件或目标变化时校验指纹／前置条件；不满足则重新准备，不应用过期计划。准备读取与最终执行都受现有访问控制约束。

普通工具不用编写 `prepare`，也不必继承基类。现有 `observe` 产生的资源读取、修改及验收证据迁入公共服务或结果中的 `observations`，不能在精简接口时丢掉任务证据。取消、作业启动和状态持久化由运行时完成，函数不手写生命周期。

## 6. 输出格式与错误

工具函数只提供业务结果，公共层负责外壳：

- 普通完整结果可直接返回已声明的数据类，运行时规范化为成功的 `ToolResult[T]`。
- 需要分页、来源、产物或部分成功时返回 `ToolResult[T]`；包含 `data`、`outcome`、`error`、`sources`、`artifacts`、`continuation`、`observations` 等公共字段，未使用字段可省略。
- 可预期错误抛出带错误码和定位信息的 `ToolError`；批量部分成功用 `outcome="partial"` 并保留逐项结果。未知异常由运行时转成有追踪标识的内部错误，不把敏感参数或堆栈直接交给模型。
- 返回类型也校验。执行后结果格式错误属于工具实现缺陷；若已经发生副作用，保留这一事实，不能当成“尚未执行”而重试。

建议模型可见外壳如下，展示“查询成功但所查作业失败”的语义（字段仍为设计草案）：

```json
{
  "call_id": "call_example",
  "tool": "read_job",
  "invocation": "completed",
  "execution": {"status": "succeeded"},
  "data": {
    "job_id": "job_example",
    "status": "failed",
    "exit_code": 3,
    "text": "实际错误输出"
  },
  "output": {"truncated": false, "ref": null, "continuation": null},
  "error": null
}
```

`invocation` 表达 rejected／waiting／accepted／completed；`execution` 表达本次工具实际操作状态，尚未开始时为空。提交长作业时是 accepted 和 queued／running，关联作业编号；查询工具自身执行成功，其查询对象的状态属于 `data`。用户目标是否完成继续由任务层验证。

分页使用公共 `Continuation(tool, arguments)`，可以直接再次调用；仍走权限与预算检查，不是自动授权命令。输出压缩只影响正文，外壳、错误与续读信息保留；如控制信息也过大则先分页控制列表并保留可达引用。原始输出与模型投影分开保存，不能拿已经截断的 JSON 再做前缀截断。图片等内容通过有类型的内容块／资产引用传递，不把大段 base64 当普通正文。

## 7. 装饰器、注册与执行分开

`@tool` 生成不可变的工具声明对象，包含函数引用及编译输入，不在导入时全局注册，也不启动服务或执行业务。声明对象不是可绕过权限直接执行的公共函数；生产调用统一经 `runtime.invoke`。可单测独立业务函数，工具集成测试必须走运行时。

受信任目录中的显式模块清单提供入口位置。注册阶段加载轻量声明、编译并校验 Schema、拒绝重名；工具函数内部再按需加载 Office／媒体等重依赖。启用状态放在应用配置，避免每次目录刷新依靠重载 Python 模块改变定义。新的定义随新运行实例或明确的注册流程生效，不承诺修改源码后正在运行的进程自动换版本。

不扫描整个工作区并导入所有带装饰器的 Python 文件。标记为工具、注册为可发现、获准执行是三个步骤；用户自建能力仍需现有试用与验收流程。装饰器不改变 Python 代码的信任边界，也不取代工作进程隔离。

MCP／LSP 等动态能力使用适配器生成相同的运行时描述符，不伪造 Python 参数注解，不要求给每个远程工具手写装饰器。保留提供方 Schema、内容类型及错误信息，再映射公共调用状态。提问、完成任务、注册验收等宿主控制工具保留专用运行策略，通过同一声明和执行入口接入，不强行变成普通后台作业。

## 8. 提取哪些公共抽象

| 抽象 | 职责 | 不承担的职责 |
| --- | --- | --- |
| `ToolDefinition` | 声明、输入输出类型、业务入口与策略，生成描述符 | 修改用户配置、全局自动注册 |
| `Param` 与声明编译器 | 类型、默认值、约束和文档一致性 | 猜测业务语义、静默转换非法参数 |
| `ToolContext` | 注入获准服务、当前调用、资源和计划 | 让模型传入权限或运行状态 |
| `PreparedCall` 与资源声明 | 具体操作、授权预览、并发目标与前置条件 | 在准备阶段提前产生目标副作用 |
| `ToolResult[T]`／`ToolError`／`Continuation` | 业务结果、部分完成、错误和续读 | 判断整个用户任务已经完成 |
| 既有 Runtime／Executor／账本／作业服务 | 执行生命周期、权限、取消、去重、保存与投影 | 重新实现每个工具的业务逻辑 |

这些抽象在现有职责上收敛实现，不另外引入一套与 `ToolSpec`、`ToolDescriptor` 并行的公共系统；内部描述符仍可作为编译产物，手工填写的重复定义最终移除。

## 9. 落地与验收待办

- [ ] **DECL-01：验证最小声明编译。** 用纯计算、文件读取、带条件请求的编辑工具验证参数与返回类型；覆盖默认值、未知字段、非法定义、跨字段约束和示例有效性。
- [ ] **DECL-02：接入现有执行链。** 验证 `prepare`／授权／工作进程／作业／结果投影衔接；调用标识绑定实际定义版本与参数，防止定义变化后误复用旧回执。
- [ ] **DECL-03：完成代表工具替换。** 对 `read_files`、`editor`、`run_commands`、`read_job` 确定最终输入输出格式，再迁移代码、调用方、测试与文档；公开参数不因示例而提前定稿。
- [ ] **DECL-04：验证特殊类别。** 覆盖输入等待、任务完成、宿主服务、动态 MCP／LSP、图片及 Office 结果，确保公共抽象没有丢失既有行为。
- [ ] **DECL-05：移除重复事实来源。** 完成各工具迁移时同步移除其 YAML／SPEC／Implementation 旧入口及打包引用，不保留自动回退到旧格式的逻辑。按可独立验收批次交付，禁止同一工具维护新旧双份定义。

每个工具迁移清单包含：用途、输入与默认值、输出、资源／效果、运行策略、正常示例、可恢复错误及验收证据。不是仅在函数上加装饰器就视作完成。

当前仅完成格式设计与待办记录，未增加装饰器实现、未修改现有工具业务代码，未变更用户数据或历史会话格式。
