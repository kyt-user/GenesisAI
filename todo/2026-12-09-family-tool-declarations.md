# 文档、媒体与小说工具声明迁移验收

日期：2026-12-09。范围：office 11 个、media 4 个、novel 4 个，共 19 个工具。此记录只覆盖这三个家族；注册表、执行器、kernel 与其他家族由主线程和核心声明协作者统一验收。

## 已完成的修改

- 每个工具以 `tool.py` 中的 `@tool` 和导出的 `TOOL` 为唯一声明入口。显式关键字参数承载中文说明、默认值、数值范围、依赖与执行策略，不再导入旧 Spec。
- 业务模块由 `implementation.py` 更名为 `service.py`，类名为 `Service`。处理逻辑沿用，入口在执行或准备阶段延迟导入业务服务。全部 19 个旧 `tool.yaml`、19 个 `spec.py` 和19 个旧 `implementation.py` 已由新源文件替代。
- 新增三个家族 `contracts.py`。固定返回字段使用具名数据类；文档单元、FFprobe 元数据、续读参数等异构内容使用严格 `JsonValue`，禁止任意 Python 对象、非字符串对象键与非有限浮点数。
- PPTX 幻灯片采用 `Slide(title, bullets)`；XLSX 输入为二维 JSON 标量，编辑时保留 `null` 清空单元格的语义；PDF OCR 在执行前校验 `path` 与 `source_ref` 二选一。布尔值不能充当整数参数，未知嵌套字段会拒绝。
- 明确保留真实默认值：普通文档 `limit=100/max_chars=16000`、OCR `limit=1/dpi=150`、音轨提取 30 秒、语音转写 60 秒、章节读取上限 50000 字符并受上下文预算限制。`chapter_list` 显式提供原业务已经支持的 `path='.'` 和 `glob='**/*'`。
- 补全 PDF 创建后结构重开所需的 `pypdf` 依赖和语音解码所需的 `numpy` 依赖。未安装可选引擎时仍能注册声明，调用返回明确的 `tool_unavailable` 与安装入口。
- 更新现有小说、OCR、转写测试的旧入口引用；补充 `tests/test_family_tool_declarations.py`。更新 `docs/本地文档与媒体能力.md` 的声明和验证说明。

## 验证结果

去重合计 **44 通过、3 跳过、0 未解决失败**。其中家族新增专项包含真实工作进程与持久作业调用，不只是导入检查。

| 验证 | 结果 | 本地证据 |
| --- | --- | --- |
| 19 个入口完整注册、旧契约清理、默认值与严格输入/返回校验 | 通过 | `tests/test_family_tool_declarations.py` |
| DOCX/XLSX/PPTX/PDF 实际创建、结构重开、逐页续读、SHA256/来源/产物入账、拒绝隐式覆盖 | 通过 | 同上 |
| DOCX/XLSX 生成编辑副本、保留原件、XLSX null 清空单元格 | 通过 | 同上 |
| 小说四工具工作进程、跨章节事实、哈希过期、恢复和覆盖记录 | 通过 | `tests/test_novel_coverage.py`、家族专项 |
| 本地 FFmpeg/FFprobe 实际元数据、PNG 抽帧、WAV 提取及作业收取 | 通过 | `tests/test_local_media_documents.py`、家族专项 |
| 文档分页/来源/覆盖冲突及本地媒体专项 | 42 通过、3 跳过 | `temp/family-declarations-final-20261209.xml` |
| 缺 OCR/语音依赖经正式 runtime 拒绝，账本标记尚未执行 | 2 通过 | `temp/family-engines-20261209.xml` |

完整专项命令：

```powershell
.venv\Scripts\python.exe -X utf8 -m pytest tests/test_family_tool_declarations.py tests/test_novel_coverage.py tests/test_document_paging.py tests/test_local_media_documents.py tests/test_local_transcription.py -q --tb=short --basetemp=temp/family-all-20261209-a --junitxml=temp/family-declarations-final-20261209.xml
```

缺引擎两例是在完整专项之后新增并单独运行；因此以上旧 XML 为 42 通过，新测试文件现在包含这两例。两份 XML 去重为 44 通过。再次执行时应选用新的 `--basetemp` 子目录，不覆盖本次保留证据。

## 环境限制与验收边界

- Windows 当前沙箱不允许测试创建 junction；该条专项按现有条件跳过。
- 本机未安装 `rapidocr`/`pypdfium2`，真实 OCR 引擎测试跳过；本次验证的是声明、源参数互斥与缺依赖拒绝，不声称实测 OCR 识别精度。
- 本机未安装 `faster_whisper`/`numpy`，也未设置显式本地测试模型，真实语音模型测试跳过；本次验证声明、默认值与缺依赖拒绝，不下载模型。
- 首轮使用系统默认 pytest TEMP 时，10 个持久作业返回 `FileNotFoundError`。改为工作区内隔离 `--basetemp` 后，四格式专项和整组测试均通过。该问题来自 Windows 沙箱临时目录的跨进程可见性；未添加产品兼容回退或绕过权限。
- 这些改动未创建 Git 提交；主线程应连同核心声明、显式受信任工具清单及其余家族统一复核提交。
