# 工具单一声明：实施与验收

日期：2026-12-09。状态：声明编译器、42 个内置工具迁移、四个代表链路与正式 MCP/LSP 适配已落地，专项回归及导入边界检查已完成；本页不把后续真实模型复杂任务验收记为完成。

对应设计：[工具声明格式与 @tool 公共抽象](2026-12-08-tool-declaration-contract.md)、[工具体系重设计](2026-12-08-tool-system-redesign.md)。此前探针和失败记录保留为历史证据。

## 生产入口与范围

`core/tools/contracts.py` 是作者使用的公共类型，`declaration.py` 的 `@tool` 编译不可直接调用的 `ToolDefinition`。函数首参数固定为注入的 `ctx: ToolContext`，其余是带 `Annotated[T, Param(...)]` 的关键字参数；中文函数文档字符串是工具说明，签名和数据类字段保存默认值。`ToolSpec` 由声明编译，保留为执行器内部策略描述符。

显式清单 `core/extensions/tools/catalog.py` 注册 42 个 `tool.py` 中导出的 `TOOL`：kernel 23、office 11、media 4、novel 4。原有 84 份 `tool.yaml` / `spec.py` 全部移除，加载器没有旧格式回退，也不扫描用户工作区。Office/Media/Novel 的业务文件改为 `service.py`；kernel 保留业务文件名 `implementation.py`，它仅由新入口按需调用，不再是目录发现或兼容加载协议。

启用状态通过 `ToolRegistry(enabled=...)` 应用配置传入。注册时加载轻量类型声明，业务服务在工作进程准备/执行时才导入。可选依赖缺失仍可发现工具，并返回明确不可用原因。MCP、LSP、已安装宿主扩展及能力库的动态适配是正式接入层，继续注册自身的外部 Schema 和服务实例。

## 编译、绑定与输出

支持严格 JSON 标量、`Literal`、联合、嵌套数据类、`list[T]`、`dict[str, T]`，以及明确表示异构数据的 `JsonValue`。拒绝 `Any`、裸容器、未注解参数、可变参数、未知字段、错误类型、非有限数值、共享可变默认值和 `default_factory`。整数不接受布尔或浮点数；不会把字符串转换为数字。约束类型不匹配和上下界倒置在注册阶段失败。

`Param` 支持数值/长度/数量/正则/单位约束；数据类联合可指定单值 `Literal` 判别字段。`unpack='request'` 把唯一请求数据类的字段展开为模型可见参数，内部仍构造成类型化对象。`editor` 使用七种操作联合，使删除/移动等操作不接受创建专属字段；正文与文件引用二选一及批量补丁互斥在纯参数校验阶段检查。`read_files` 的范围与目标互斥、`read_job` 的状态/输出分页约束也在工作进程前校验，并将约束说明附入模型定义。依赖其它参数或项目状态的条件默认值保留在业务服务中，声明用 `None` 表示未指定，并说明实际行为。

`ReadPath` / `WritePath` 在编译时核对选择器类型，准备时沿现有 `Access` 解析实际路径；没有静态路径的宿主服务通过 `Access` 声明访问类别。声明不会授予用户权限。有副作用的工具必须提供 `prepare`；准备与执行共用本次调用服务实例，编辑器预检产生的状态不会串到其它调用。

所有声明返回值都经过递归 JSON 类型验证。四个代表工具 `editor/read_files/run_commands/read_job` 与 Office/Media/Novel 19 个工具使用固定字段数据类或联合结果，未知输出字段也会被拒绝。其余 19 个内核入口当前声明为 `dict[str, JsonValue]`，会拒绝非 JSON 值、非字符串对象键和无穷数，但没有约束每个业务字段名称；这是一项明确的精度边界，不能据此宣称全部工具输出已具备字段级契约。

`ToolResult[T]` 支持完整/部分结果、`Failure`、来源/产物引用、`Continuation` 与真实 `Observation`。元数据独立校验后接入既有统一封套；续读请求仍是普通工具调用，不绕过权限。原有业务 `PartialToolResult` 仍是执行协议中的正式部分结果载体。结果在工作进程中验证；有副作用的执行后返回值无效会成为 unknown，旧调用 ID 禁止自动重放。

## 原执行管线与回执版本

保持 `ToolRuntime → Executor → 参数校验 → 权限/prepare → check_prepared → 前台 worker 或持久 jobs → 结果验证 → 账本/结果投影`。没有另建权限、作业或结果存储系统。预览中的 `args` 按既有协议保留原始模型请求，默认值用于解析实际目标，避免前台与排队作业的预览摘要不同。

声明版本在编译时冻结，包含输入/输出 Schema、策略、资源及回调代码；还包含整个受信任 `core` 和 `shared` 的源码摘要，覆盖跨目录业务 helper 和 jobs 服务。摘要每个进程读取一次；代码升级需重启服务，不支持运行中热替换。这样会保守地使未直接相关的运行时代码变化也使旧回执不能直接复用。

账本在 prepared/awaiting_input/started/finished/unknown 中保留版本。同调用 ID 的代码或默认值已变化时返回 `tool_definition_changed`，保留原回执，要求新调用重新准备；历史缺版本的旧回执也不会被当成当前声明的成功结果或确认依据。会话和历史文件不删除、不迁移，unknown 的事实不转成尚未执行。MCP/LSP 的版本仅覆盖本地提供方与契约，不能证明远端服务实现未变化。

## 验证证据

所有本轮 pytest 使用仓库 `temp/` 下新建 `--basetemp`，关闭 pytest 缓存和字节码写入；没有删除旧测试数据、会话或日志。

- 声明编译/真实 worker/持久 job、默认绑定、严格类型、嵌套联合、资源权限、部分结果、元数据错误、输出错误副作用、版本变化保留回执：最终 `test_tool_declarations.py + test_nested_tool_schema.py` **54 passed**，报告 `temp/declaration-last-unit.xml`。
- 注册/catalog/可用性/文件作业审计批：一次 **88 passed / 1 failed**，唯一失败为新增版本测试重复注册同名工具的测试写法，已改为注销动态项后注册新版本，并在上项最终通过；不是产品注册放行。
- 四代表链路附加 durable_jobs/read_job_batches/source_file_create 等：**97 passed / 1 failed**，同一测试写法问题，最终单独已通过；报告 `temp/kernel-contract-review-20261209.xml`。包含真实创建、编辑、读取分页、命令输出、作业查询，没有固定返回字段遗漏。
- 家族声明、4 格式文档真实创建/分页与编辑、小说、FFmpeg，以及缺 OCR/Whisper 引擎的明确不可用：**44 passed / 3 skipped**。跳过为 Windows junction、未安装 RapidOCR、未配置 Whisper 本地模型；不声称这些环境能力已实跑。报告见家族测试记录。
- MCP/LSP/统一 Runtime/公共契约/结果通道/CLI 输入批：**143 passed / 2 failed**，报告 `temp/declaration-contracts.xml`。其一为联合 Schema 诊断只定位到外层字段，已改为选择最深约束节点，在上述 54 项复验通过；另一为 Windows 沙箱命名管道 `WinError 2`，与既有工具可用性审计一致。
- registry/catalog/嵌套 Schema/CLI 再验：**33 passed / 1 failed**，剩余仍是同一命名管道隔离；报告 `temp/declaration-cli-rerun.xml`。随后保持认证和实现不变，仅将 `test_job_input_cli.py` 放在授权的沙箱外运行，**5 passed**，报告 `temp/declaration-cli-host.xml`。未把沙箱内失败隐去或宣称通过。
- `.venv/Scripts/lint-imports.exe --no-cache`：**2 contracts kept / 0 broken**；`git diff --check` 通过。各批有重叠，不相加作为不重复测试总数。

未在本项重新调用真实外部模型或联网服务；后续复杂用户任务与父子 Skill 预算独立验收，不与工具声明迁移合并计数。
