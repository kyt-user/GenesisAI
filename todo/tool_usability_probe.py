"""在独立临时工作区实测工具契约，保留原始返回与模型可见结果供审计。"""

from __future__ import annotations

import importlib.util
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time


def main():
    repo = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--follow-up', action='store_true', help='运行对照补测')
    parser.add_argument('--output', required=True, type=Path, help='本轮新证据文件，必须尚不存在')
    options = parser.parse_args()
    destination = options.output.resolve()
    if destination.exists():
        parser.error('证据文件已经存在；请指定新文件，保留历史证据')
    destination.parent.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="genesis-tool-probe-"))
    workspace = root / "workspace"
    workspace.mkdir()
    state = root / "state"
    output = root / "output"
    os.environ["GENESISAI_HOME"] = str(state)
    os.environ["GENESISAI_CONFIG_DIR"] = str(root / "config")
    os.environ["GENESISAI_MODEL_CATALOG_OFFLINE"] = "1"
    sys.path.insert(0, str(repo / "src"))

    from genesisai.core.persistence.session import Session
    from genesisai.core.tools.tool_runtime import ToolRuntime
    from genesisai.shared.security import Access

    (workspace / "notes.txt").write_text("重复行\n重复行\n末尾\n", encoding="utf-8")
    (workspace / "long.txt").write_text("".join(f"第{i:04d}行 needle " + "内容" * 25 + "\n" for i in range(600)), encoding="utf-8")
    (workspace / "example.py").write_text("def first():\n    return 'needle'\n\ndef second():\n    return 'needle'\n", encoding="utf-8")
    for i in range(5):
        (workspace / f"item_{i}.txt").write_text(f"needle {i}", encoding="utf-8")
    if importlib.util.find_spec("docx"):
        from docx import Document
        doc = Document()
        for i in range(5):
            doc.add_paragraph(f"段落{i}：" + "正文" * 50)
        doc.save(workspace / "sample.docx")
    if importlib.util.find_spec("openpyxl"):
        from openpyxl import Workbook
        book = Workbook()
        book.active.title = "数据"
        for i in range(8):
            book.active.append([i, f"第{i}行"])
        book.create_sheet("其他")
        book.save(workspace / "sample.xlsx")

    store = Session(state, workspace=workspace)
    store.record.apply(grants=[str(workspace)], output=str(output), run_id="run_tool_probe", permission_mode="auto")
    store.record.run_runtime.update(profile="local_files", protocols=["local_files", "coding", "testing"], objective="实测工具参数与反馈")
    store.record.messages.append({"role": "user", "content": "测试给定单价 USD 10，数量 2 件。"})
    store.commit()
    runtime = ToolRuntime(store, Access([workspace], output, state, workspace_root=workspace), providers=[], permission_mode="auto")
    runtime.tasks.begin_task("实测工具参数与反馈", run_id="run_tool_probe")
    evidence = {"fixture_root": str(root), "definitions": runtime.definitions(names=[x["name"] for rows in runtime.inventory().values() for x in rows]), "cases": []}
    follow_up = options.follow_up

    def save():
        destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def call(label, name, args):
        request = {"id": f"probe_{len(evidence['cases']) + 1}", "name": name, "arguments": json.dumps(args, ensure_ascii=False)}
        started = time.monotonic()
        try:
            result = runtime.execute(request)
            visible = runtime.model_content(request, result)
        except Exception as exc:
            result = {"probe_exception": type(exc).__name__, "message": str(exc)}
            visible = None
        row = {"label": label, "tool": name, "arguments": args, "elapsed": round(time.monotonic() - started, 3), "result": result, "model_content": visible}
        evidence["cases"].append(row)
        save()
        data = result.get("data") or {}
        print(json.dumps({"case": label, "tool": name, "ok": result.get("ok"), "error": result.get("error"), "keys": list(data), "status": data.get("status"), "elapsed": row["elapsed"]}, ensure_ascii=False), flush=True)
        return result

    def complete(label, result):
        data = result.get("data") or {}
        if data.get("job_id") and data.get("status") in {"queued", "running", "stopping"}:
            return call(label + "_收取", "read_job", {"job_id": data["job_id"], "output": True, "wait_seconds": 30, "limit": 4000})
        return result

    try:
        if follow_up:
            call("编辑显式工作区", "editor", {"operation": "create", "scope": "workspace", "path": "created.txt", "content": "临时测试"})
            call("编辑有效行号补丁", "editor", {"operation": "patch", "path": "notes.txt", "patch": "@@ -3,1 +3,1 @@\n-末尾\n+修改后\n"})
            call("读取混合存在与缺失", "read_files", {"paths": ["notes.txt", "missing.txt"]})
            call("技能补齐stage", "use_skill", {"name": "missing_skill", "stage": "run"})
            call("默认编码对照", "run_commands", {"command": [sys.executable, "-c", "import sys;print(sys.stdout.encoding);print('中文输出')"], "cwd": str(workspace), "write_paths": []})
            call("显式UTF8对照", "run_commands", {"command": [sys.executable, "-X", "utf8", "-c", "import sys;print(sys.stdout.encoding);print('中文输出')"], "cwd": str(workspace), "write_paths": []})
            pipe = call("就绪后交互管道", "run_commands", {"command": [sys.executable, "-u", "-c", "print(input())"], "cwd": str(workspace), "background": True, "interaction": {"mode": "pipe"}, "write_paths": [], "timeout_seconds": 25})
            jid = (pipe.get("data") or {}).get("job_id")
            if jid:
                ready = False
                for _ in range(6):
                    r = call("查询交互就绪", "read_job", {"job_id": jid})
                    if (r.get("data") or {}).get("control_ready"):
                        ready = True
                        break
                    time.sleep(.2)
                if ready:
                    sent = call("就绪后写入", "write_job_input", {"job_id": jid, "action": "write", "text": "hello", "append_newline": True})
                    receipt = (sent.get("data") or {}).get("input_id")
                    if not receipt:
                        import re
                        match = re.search(r"input_[0-9a-f]+", str(sent.get("error")))
                        receipt = match.group() if match else None
                    if receipt:
                        call("按回执查询", "read_job", {"job_id": jid, "input_id": receipt, "wait_seconds": 1})
                    call("就绪后交互结果", "read_job", {"job_id": jid, "output": True, "wait_seconds": 2})
                call("清理自建交互进程", "stop_job", {"job_id": jid})
            return
        call("发现读取工具", "discover_tools", {"query": "read_files"})
        call("发现目录首屏", "discover_tools", {"limit": 2, "activate": False})
        complete("读取缺参数", call("读取缺参数", "read_files", {}))
        complete("读取缺文件", call("读取缺文件", "read_files", {"path": "missing.txt"}))
        page = complete("读取字符页", call("读取字符页", "read_files", {"path": "long.txt", "limit": 20}))
        if (page.get("data") or {}).get("remaining_requests"):
            call("照返回值续读", "read_files", {"files": page["data"]["remaining_requests"]})
        complete("读取行缺配对", call("读取行缺配对", "read_files", {"path": "notes.txt", "line_start": 2}))
        complete("读取行末尾", call("读取行末尾", "read_files", {"path": "notes.txt", "line_start": 2, "line_end": 3}))
        large = complete("读取大页", call("读取大页", "read_files", {"path": "long.txt", "limit": 30000, "max_output_chars": 30000}))
        visible = evidence["cases"][-1]["model_content"]
        if isinstance(visible, str):
            try:
                ref = json.loads(visible).get("ref")
            except ValueError:
                ref = None
            if ref:
                call("照截断引用读取", "memory_read", {"ref": ref, "limit": 300})
        listing = complete("列文件首屏", call("列文件首屏", "list_files", {"path": ".", "limit": 2}))
        if (listing.get("data") or {}).get("next_offset") is not None:
            call("列文件续页", "list_files", {"path": ".", "limit": 2, "offset": listing["data"]["next_offset"]})
        call("搜索缺关键词", "search_codebase", {"path": "."})
        call("搜索普通内容", "search_codebase", {"path": ".", "query": "needle", "limit": 2})
        call("搜索非法正则", "search_codebase", {"path": ".", "query": "[", "regex": True})
        call("索引首屏", "search_codebase", {"path": ".", "mode": "index", "limit": 1})
        complete("编辑新建默认位置", call("编辑新建默认位置", "editor", {"operation": "create", "path": "created.txt", "content": "临时测试"}))
        complete("编辑不存在文本", call("编辑不存在文本", "editor", {"operation": "replace", "path": "notes.txt", "old_text": "不存在", "new_text": "替换"}))
        complete("编辑重复匹配", call("编辑重复匹配", "editor", {"operation": "replace", "path": "notes.txt", "old_text": "重复行", "new_text": "替换"}))
        complete("编辑补丁格式", call("编辑补丁格式", "editor", {"operation": "patch", "path": "notes.txt", "patch": "@@\n-末尾\n+修改后\n"}))
        call("编辑未知操作", "editor", {"operation": "append", "path": "notes.txt", "content": "新增"})
        call("命令字符串误用", "run_commands", {"command": "echo hello"})
        failed = complete("命令非零退出", call("命令非零退出", "run_commands", {"command": [sys.executable, "-c", "import sys; print('可见标准输出'); print('错误尾部',file=sys.stderr);sys.exit(3)"], "cwd": str(workspace), "write_paths": []}))
        jid = (failed.get("data") or {}).get("job_id")
        if jid:
            call("失败作业默认读取", "read_job", {"job_id": jid, "limit": 100})
            call("失败作业显式输出", "read_job", {"job_id": jid, "output": True, "limit": 100})
        longjob = call("后台长输出", "run_commands", {"command": [sys.executable, "-c", "print('甲乙丙'*3000)"], "cwd": str(workspace), "background": True, "write_paths": []})
        jid = (longjob.get("data") or {}).get("job_id")
        if jid:
            call("作业仅limit", "read_job", {"job_id": jid, "limit": 40, "wait_seconds": 10})
            part = call("作业字节第一页", "read_job", {"job_id": jid, "output": True, "limit": 40})
            call("作业字节续页", "read_job", {"job_id": jid, "output": True, "limit": 40, "offset": (part.get("data") or {}).get("next_offset", 0)})
        call("未知作业", "read_job", {"job_id": "job_0000000000000000"})
        pipe = call("交互管道", "run_commands", {"command": [sys.executable, "-u", "-c", "print(input())"], "cwd": str(workspace), "background": True, "interaction": {"mode": "pipe"}, "write_paths": [], "timeout_seconds": 20})
        jid = (pipe.get("data") or {}).get("job_id")
        if jid:
            call("交互写入", "write_job_input", {"job_id": jid, "action": "write", "text": "hello", "append_newline": True})
            call("交互结果", "read_job", {"job_id": jid, "output": True, "wait_seconds": 10})
        stoppable = call("待停止作业", "run_commands", {"command": [sys.executable, "-c", "import time;time.sleep(20)"], "cwd": str(workspace), "background": True, "write_paths": [], "timeout_seconds": 25})
        jid = (stoppable.get("data") or {}).get("job_id")
        if jid:
            call("停止自建作业", "stop_job", {"job_id": jid})
        complete("项目检查", call("项目检查", "inspect_project", {"cwd": str(workspace)}))
        call("记忆无条件查询", "memory_search", {})
        call("记忆无匹配", "memory_search", {"query": "不存在的事实", "corpus": "project"})
        call("记忆未知引用", "memory_read", {"ref": "missing_ref"})
        call("记忆缺来源", "memory_write", {"entries": [{"title": "测试事实", "kind": "hypothesis", "body": "测试内容"}]})
        plan = call("计划读取", "plan", {"operation": "read"})
        call("计划更新缺版本", "plan", {"operation": "update", "upsert": [{"id": "step1", "text": "检查工具"}]})
        call("用户前提计算", "calculate_price", {"operation": "multiply", "operands": [{"type": "money", "value": "10", "currency": "USD", "source_ref": "user", "quote": "USD 10"}, {"type": "quantity", "value": "2", "source_ref": "user", "quote": "2 件"}]})
        call("图片能力未配置", "read_image", {"path": "missing.png"})
        call("未知技能", "use_skill", {"name": "missing_skill"})
        if (workspace / "sample.docx").exists():
            first = complete("文档分页", call("文档分页", "docx_read", {"path": "sample.docx", "limit": 1, "max_chars": 80}))
            if (first.get("data") or {}).get("next"):
                complete("文档照next续页", call("文档照next续页", "docx_read", first["data"]["next"]))
        if (workspace / "sample.xlsx").exists():
            complete("表格默认读取", call("表格默认读取", "xlsx_read", {"path": "sample.xlsx"}))
            complete("表格指定工作表", call("表格指定工作表", "xlsx_read", {"path": "sample.xlsx", "sheet": "数据", "limit": 2}))
            complete("表格无效工作表", call("表格无效工作表", "xlsx_read", {"path": "sample.xlsx", "sheet": "不存在"}))
    finally:
        evidence["created_locations"] = {"workspace": (workspace / "created.txt").exists(), "output": (output / "created.txt").exists()}
        runtime.close()
        save()
    print(json.dumps({"cases": len(evidence["cases"]), "tools": len({x["tool"] for x in evidence["cases"]}), "evidence": str(destination)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
