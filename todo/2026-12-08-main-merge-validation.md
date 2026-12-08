# 主分支合并验证记录

## 合并范围

- `codex/capability-builder`：`4ef689375e051d7fe8d0036f58b94900e0458c8b`，其提交原已包含在 `main`。
- `pet/big-blue-fish`：`d2feb44b40ff34d7ddd6c8447d11d47289b0d10e`，剩余 4 个提交合入 `main`。
- 合并提交：`11b0c8c0294ef3123b2c33cfaa4efc8679ef7a21`，无冲突；两个分支均为其祖先，合并后的文件树与原开发分支完全一致。

## 验证结果

- `lint-imports`：296 个文件、720 条依赖，2 项契约通过。
- 完整离线测试：1836 项通过、46 项跳过、1 项失败，用时 1244.78 秒。
- 完整测试报告：`temp/gm-ceeca9ec.xml`。
- 失败项独立复验仍失败，报告：`temp/gr-4468e741.xml`。
- 跳过项涉及可选依赖、Windows 不适用的 POSIX 测试及符号链接权限等环境条件。
- 首轮沙箱测试运行中断，未计入通过数；其临时目录保留。完整运行与复验均使用新建的独立临时目录，没有删除已有记录。

## 待办：同步源码开发模拟夹具的执行上下文

- [ ] 修正 `tests/test_source_development_eval.py::test_source_development_simulation_passes` 所使用的模拟夹具，并复验。
- 位置：`src/genesisai/app/evals/source_development.py` 的 `case_environment`、`html_case` 和 `python_case`。
- `case_environment` 用模拟案例名称建立任务，未指定执行上下文。通用路由调整后，模拟器落入 `direct_answer`，未满足原有开发场景的前提。
- HTML 子场景实际写入和静态验证成功，但 `profile_inherited` 断言失败。
- Python 子场景实际写入源码和测试；`run_commands` 因本批未下发而触发 `tool_not_offered` 恢复，固定响应序列却立即执行完成计划，因缺少真实验证证据而失败。
- 可参考 `tests/test_development_continuation.py` 对 `profile='local_files'` 和 `protocols=['coding']` 的显式上下文设置；修复时须维持当前路由与工具恢复要求，不增加旧行为兼容回退。
- 详情保留在 `temp/gr-4468e741/test_source_development_simula0/simulation/report-source-development.json` 及同目录生成的状态记录中。
- 该问题在合并前的开发分支内容中已经存在；本次仅完成分支整合并记录待办，未修改产品实现或测试夹具。
