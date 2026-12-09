# JsonValue Schema 冗余定义整改

日期：2026-12-09。对应[复杂任务失败分析](2026-12-09-complex-budget-failure-analysis.md)的第二优先项。本轮只修声明编译器的一个函数，不调用真实模型，不修改 A/B 驱动、原始报告或 UI 驱动。

## 问题与改动

`src/genesisai/core/tools/declaration.py` 的 `_complete_schema` 原先无条件附加 `$defs.JsonValue`，没有使用 `JsonValue` 的工具也会向模型发送完整递归定义。

现在仅在 Schema 的实际类型节点包含 `$ref: #/$defs/JsonValue` 时附加这一根定义。扫描覆盖当前编译器生成的全部子节点：`properties`、`anyOf`、`oneOf`、`items`、`additionalProperties`；字段名恰好为 `default` 时仍会检查该字段的类型。默认值、枚举数据和说明文字里的同名字面量不算引用。

嵌套容器与带鉴别字段的联合仍共享一个根定义。没有改动联合的选择方式、默认值补齐、`_check`、`_construct`、`StrictValidator`、工具执行或失败回执行为。本函数面向内部编译器生成的 Schema，不是任意外部 JSON Schema 的引用解析器；以后若编译器增加承载子 Schema 的关键字，应同步补扫描与测试。

## 当前 45 项 catalog 字符测量

完整逐工具数据及口径保存在[字符测量 JSON](evidence/2026-12-09-schema-jsonvalue-sizing.json)。前后均按工具名称排序，使用 `len(json.dumps(value, ensure_ascii=False))`，保留 Python 默认分隔符；这是序列化字符数，不能换算为实际 Token 或价格。

| 项目 | 修改前 | 修改后 |
| --- | ---: | ---: |
| 默认 catalog 工具数 | 45 | 45 |
| 工具定义数组字符数 | 81,578 | 71,093 |
| 参数 Schema 附有 JsonValue 定义的工具 | 45 | 0 |
| 结果 Schema 附有 JsonValue 定义的工具 | 45 | 32 |

catalog 分布仍为 kernel 26、office 11、media 4、novel 4。当前 45 项工具的参数均没有使用 `JsonValue`，因此每项移除 233 个字符，定义数组总计减少 10,485 个字符。32 项结果类型实际使用该类型，所需递归定义全部保留；另 13 项结果 Schema 的冗余定义被移除。结果 Schema 并不属于上述模型工具定义数组，不能将其变化重复计入 10,485。

这是当前默认完整 catalog 的测量，不含运行时动态工具，也不代表某次实际下发的工具集合。历史 A/B 报告中的 15 项首请求工具及 `38,928 → 35,433` 字符属于另一份冻结输入，本轮没有重跑模型或更改那份证据。修改前原始本地快照另保留在 `temp/schema-jsonvalue-20261209-before.json`。

## 验证及冻结

运行命令：

```powershell
.venv\Scripts\python.exe -B -X utf8 -m pytest tests/test_tool_declarations.py tests/test_tool_registry.py -q -p no:cacheprovider --tb=short --basetemp=temp/schema-jsonvalue-20261209-tests --junitxml=temp/schema-jsonvalue-20261209-tests.xml
```

结果：**63 passed，0 failed，0 skipped，11.873 秒**。JUnit 保存在 `temp/schema-jsonvalue-20261209-tests.xml`。

新增回归覆盖无引用的参数与结果不附定义、嵌套数组与字典及联合保留根定义、默认值不变、同名数据不误识别、重复补全与输入不变性、输入和输出拒绝 NaN/Infinity/非字符串键/嵌套 tuple/任意 Python 对象。真实工具 worker 验证递归 JSON 值与默认值正常往返，以及嵌套整数参数误传布尔值时在执行前拒绝且账本 `executed=false`。原有类型、默认值、联合、失败副作用防重放及 Registry 测试同时通过。

独立只读审查确认扫描覆盖当前 `schema_for` 的实际生成路径，且严格校验路径未改；未发现提交阻塞。`git diff --check` 通过。

生产代码已经冻结，供下一轮 UI 验收使用；`src/genesisai/core/tools/declaration.py` 的 SHA256 为：

```text
0f5e767b8f017037b5833966eb84494bc85ed4dbca8f80a249e9d5fabdac163f
```

本项交付仅四个文件：上述生产文件、`tests/test_tool_declarations.py`、本审计页及字符测量 JSON。其他并行工作文件不属于本项。
