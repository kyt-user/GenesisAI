# fishpet 桌宠备份

本目录保存 GenesisAI 蓝色大肥鱼桌宠的源码、全部素材、宿主接入参考和恢复说明。备份日期为 2026-12-09，基线提交为 `02d5afd`；快照取自当时工作区，具体源文件和 SHA-256 记录在 [manifest.json](manifest.json)。

原样复制 150 个文件，约 379.67 MiB。其中素材目录有 119 个文件，包含 106 个 WebM 动画、106 条动画规则、气泡字体、素材声明，以及系统中仍保留的旧精灵图。三个桌宠核心模块保持原样，原系统的文件和未提交改动均保留。

## 内容与用途

| 路径 | 用途 |
| --- | --- |
| `snapshot/src/genesisai/app/desktop_pet.py` | 子进程启动、状态与文字传递、退出清理 |
| `snapshot/src/genesisai/app/pet_window.py` | Qt 窗口、透明视频、气泡、拖动与交互 |
| `snapshot/src/genesisai/app/pet_policy.py` | 待机动作、季节、饭点、节日与权重策略 |
| `snapshot/src/genesisai/app/assets/pet/` | 完整动画、字体和历史图片 |
| `snapshot/src/genesisai/app/cli.py` 等 | 原宿主接入参考，保留原始目录 |
| `snapshot/tests/` | 桌宠专项测试、相关测试辅助与历史素材引用 |
| `snapshot/pyproject.toml` 等 | 原依赖声明、使用说明与许可证 |
| [DeepSeek Harness 装配建议](DeepSeek-Harness装配建议.md) | 对照本机 Harness 源码的接入方案与验收建议 |
| [run_pet.py](run_pet.py) | 新增的独立展示入口，无模型请求 |
| [verify_backup.py](verify_backup.py) | 只读核验快照和动画完整性 |

`snapshot/` 是桌宠子系统快照。宿主参考文件没有包含整个 GenesisAI 的依赖闭包；恢复完整 CLI 时应使用原仓库，不能直接把此快照当成完整 GenesisAI 安装包。`manifest.json` 校验原样复制文件，新增说明与脚本不在源文件清单内。

## 核验备份

在 `fishpet` 目录使用 Python 3.11 或更新版本执行：

```powershell
python -B verify_backup.py
```

仍有源仓库时，可同时检查源文件是否与备份时一致：

```powershell
python -B verify_backup.py --source E:\PROJECT\GenesisAI
```

未来源代码有新修改时，第二条命令会报告源文件差异；单独检查备份应使用第一条命令。复制完成时已逐文件比对源与目标 SHA-256。

## 独立展示

在 `fishpet` 目录创建自己的环境并启动：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-pet.txt
.\.venv\Scripts\python.exe -B run_pet.py
```

Linux 图形桌面使用 `.venv/bin/python` 替换上述解释器路径。透明窗口需要桌面会话；纯 SSH 环境应在有桌面的客户端运行鱼宠。原代码会在 Linux Wayland 下默认选择 `xcb`，并保留用户已设定的 `QT_QPA_PLATFORM`。

也可以展示状态和文字，10 秒后关闭：

```powershell
.\.venv\Scripts\python.exe -B run_pet.py --status running --message "正在整理任务" --seconds 10
```

原系统使用 `/pet` 开关。独立入口使用右键菜单关闭，或在启动终端按 Ctrl+C。这里只演示鱼宠显示，连接 Harness 任务状态按装配建议实施。

`requirements-pet.txt` 与原项目的桌宠可选依赖范围一致；`requirements-pet-observed.txt` 记录备份时本机安装的版本。原 `snapshot/requirements-lock.txt` 未包含桌宠依赖，不可单独用于恢复鱼宠。运行需要 Python、Qt、农历库及 `imageio-ffmpeg` 提供的 FFmpeg；没有复制虚拟环境或系统显示库。

## 恢复与验证边界

恢复前先比对目标文件，避免覆盖目标仓库后续的改动。桌宠核心由两个包初始化文件、三个核心模块和整个 `assets/pet/` 构成；宿主的调用点参考 `app/cli.py` 和 `app/command_input.py`。不要为了接入其他宿主而整份替换其 CLI。

原 `test_desktop_pet.py` 需要完整 GenesisAI 宿主；`test_pet_policy.py`、`test_pet_platform.py`、`test_pet_video.py` 可针对备份核心单独验证。备份交付的验证结果见 [validation.json](validation.json)。Harness 插件或 SDK 适配器尚未实现，装配建议不代表已经接入。

## 素材与声明

完整保留 [项目 LICENSE](snapshot/LICENSE)、[项目商业使用说明](snapshot/docs/商业使用说明.md)、[鱼动画声明](snapshot/src/genesisai/app/assets/pet/fish/LICENSE.txt)和[字体来源声明](snapshot/src/genesisai/app/assets/pet/Lemi-Xiao-Nai-PaoTi.txt)。后续迁移时连同对应文件保留这些声明。

备份范围不包含 `.env`、API 密钥、用户历史会话、日志、缓存及虚拟环境。本目录当前是同盘副本；需要跨设备备份时可复制整个 `fishpet` 目录后再次运行核验脚本。
