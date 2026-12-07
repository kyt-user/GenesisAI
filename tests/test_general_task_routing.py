"""通用任务路由区分工作流程、执行意图和副作用权限。"""

import pytest

from genesisai.core.development.policy import DevelopmentPolicy
from genesisai.core.prompt.task_protocols import TaskProtocolSelector
from genesisai.core.tools.registry import ToolRegistry
from genesisai.core.tools.selection import select_tools
from test_development_continuation import development_env


@pytest.mark.parametrize("text,formats", [
    ("创建Word会议纪要", {"docx"}),
    ("创建销售汇总 Excel", {"xlsx"}),
    ("把这些 CSV 去重并汇总到 Excel", {"xlsx"}),
    ("读取 records.csv，清洗后保存 summary.csv", set()),
    ("把这个目录里的文件按日期重命名", set()),
    ("运行 analysis.py 脚本", set()),
    ("执行脚本统计本地数据", set()),
])
def test_artifact_and_file_tasks_request_execution_without_coding(text, formats):
    route = TaskProtocolSelector().route(text)
    assert route["profile"] == "local_files"
    assert route["execution_requested"]
    assert "coding" not in route["protocols"]
    assert formats <= set(route["capability_routes"])


@pytest.mark.parametrize("text", [
    "用Python统计这份数据的均值和标准差",
    "用 MATLAB 分析这份数据，计算均值并画图",
    "编写 Python 代码统计销售数据，并保存结果",
])
def test_data_computation_keeps_code_execution_available(tmp_path, text):
    _, _, _, _, runtime = development_env(tmp_path)
    route = TaskProtocolSelector().route(text)
    assert route["profile"] == "local_files"
    assert route["execution_requested"]
    assert "coding" not in route["protocols"]
    selected = select_tools(runtime.catalog.available_tools(), route, token_budget=16000)
    assert {"run_commands", "editor", "plan"} <= {item.name for item in selected}


@pytest.mark.parametrize("text", [
    "编写会议纪要",
    "请帮我撰写一段会议纪要",
    "解释 Python 的 mean 函数",
    "解释 MATLAB 如何计算标准差",
    "请帮我解释 Python 如何计算均值",
])
def test_chat_writing_and_language_explanations_do_not_request_execution(text):
    route = TaskProtocolSelector().route(text)
    assert route["profile"] == "direct_answer"
    assert not route["execution_requested"]
    assert "coding" not in route["protocols"]


@pytest.mark.parametrize("profile,protocols,routes", [
    ("local_files", ["office"], ["docx"]),
    ("local_files", [], ["local_files"]),
    ("web_normal", [], ["web"]),
])
def test_continuation_inherits_task_workflow(profile, protocols, routes):
    task = {
        "status": "in_progress", "objective": "完成原任务", "execution_requested": True,
        "execution_context": {"profile": profile, "protocols": protocols, "capability_routes": routes},
    }
    result = TaskProtocolSelector().route("继续", task)
    assert result["task_continuation"] and result["execution_requested"]
    assert result["profile"] == profile
    assert result["protocols"] == protocols
    assert set(routes) <= set(result["capability_routes"])
    assert "coding" not in result["protocols"]


def test_task_without_recorded_workflow_uses_its_original_objective():
    task = {"status": "planned", "objective": "创建销售汇总 Excel", "execution_requested": True,
            "execution_context": {}}
    route = TaskProtocolSelector().route("按你的默认来", task)
    assert route["task_continuation"]
    assert route["profile"] == "local_files"
    assert route["protocols"] == ["office"]


@pytest.mark.parametrize("text", ["只读分析这份数据并给出结论", "读取 data.csv，不要修改文件"])
def test_readonly_analysis_executes_without_write_permission(tmp_path, text):
    _, _, _, _, runtime = development_env(tmp_path)
    router = TaskProtocolSelector()
    route = router.route(text)
    assert route["execution_requested"] and not route["discussion_only"]
    assert route["constraints"]["read_only"]
    selected = select_tools(runtime.catalog.available_tools(), route, token_budget=16000)
    names = {item.name for item in selected}
    assert {"read_files", "plan"} <= names
    assert not {"run_commands", "editor"} & names
    continued = router.route("继续读取 data.csv", {
        "status": "in_progress", "objective": text, "execution_requested": True,
        "execution_context": {key: route[key] for key in ("profile", "protocols", "capability_routes")},
    }, route)
    assert continued["task_continuation"] and continued["execution_requested"]
    assert continued["constraints"]["read_only"]


def test_discussion_and_new_task_do_not_inherit_execution_authorization():
    router = TaskProtocolSelector()
    previous = router.route("先讨论如何创建 Word，不要执行，禁止联网")
    task = {"status": "planned", "objective": "创建 Word", "execution_requested": False,
            "execution_context": {"profile": "local_files", "protocols": ["office"]}}
    continued = router.route("继续", task, previous)
    assert not continued["execution_requested"]
    assert continued["constraints"] == {"read_only": True, "network_forbidden": True}
    allowed = router.route("开始执行", task, continued)
    assert allowed["execution_requested"] and allowed["task_continuation"]
    assert not allowed["constraints"]["read_only"]
    assert allowed["constraints"]["network_forbidden"]
    separate = router.route("新任务：编写会议纪要", task, previous)
    assert not separate["task_continuation"] and not separate["execution_requested"]
    assert separate["profile"] == "direct_answer"
    assert not any(separate["constraints"].values())


@pytest.mark.parametrize("text", ["先讨论 CSV 清洗方案", "运行脚本之前先讨论，不要执行"])
def test_explicit_discussion_does_not_request_execution(text):
    route = TaskProtocolSelector().route(text)
    assert route["discussion_only"]
    assert not route["execution_requested"]


@pytest.mark.parametrize("text", ["不要修改本地代码", "不要运行脚本", "补充：不要再运行旧工具"])
def test_negative_instruction_is_not_execution_authorization(text):
    route = TaskProtocolSelector().route(text)
    assert not route["execution_requested"]
    assert route["constraints"]["read_only"]


def test_discussion_after_prior_execution_is_not_reactivated_by_short_continue():
    router = TaskProtocolSelector()
    task = {"status": "in_progress", "objective": "创建 Word 文档", "execution_requested": True,
            "execution_context": {"profile": "local_files", "protocols": ["office"]}}
    discussion = router.route("先讨论，不要执行", task)
    continued = router.route("继续", task, discussion)
    assert not continued["execution_requested"]
    assert continued["constraints"]["read_only"]


@pytest.mark.parametrize("instruction", ["继续执行", "开始执行", "按这个方案做", "开始写", "运行", "继续运行", "run", "execute"])
def test_short_confirmation_of_readonly_goal_does_not_grant_write_permission(instruction):
    router = TaskProtocolSelector()
    objective = "只读分析 data.csv，不要修改文件"
    previous = router.route(objective)
    task = {"status": "in_progress", "objective": objective, "execution_requested": True,
            "execution_context": previous}
    continued = router.route(instruction, task, previous)
    assert continued["execution_requested"] and continued["task_continuation"]
    assert continued["constraints"]["read_only"]
    assert not any(item["key"] == "read_only" and not item["value"] for item in continued["constraint_updates"])
    changed = router.route("现在写入汇总结果到 summary.csv", task, continued)
    assert changed["execution_requested"] and not changed["constraints"]["read_only"]


@pytest.mark.parametrize("instruction", ["运行 analysis.py", "execute analysis.py"])
def test_execution_instruction_keeps_active_task_constraints_without_continuation_keyword(instruction):
    router = TaskProtocolSelector()
    objective = "只读分析 data.csv，不要修改文件，禁止联网"
    previous = router.route(objective)
    task = {"status": "in_progress", "objective": objective, "execution_requested": True,
            "execution_context": previous}
    following = router.route(instruction, task, previous)
    assert following["execution_requested"]
    assert following["constraints"] == {"read_only": True, "network_forbidden": True}
    assert not any(item["key"] == "read_only" and not item["value"] for item in following["constraint_updates"])
    assert not any(router.route("新任务：运行 another.py", task, previous)["constraints"].values())
    finished = {**task, "status": "completed"}
    assert not any(router.route(instruction, finished, previous)["constraints"].values())


@pytest.mark.parametrize("instruction", ["开始写", "继续执行", "现在实现刚才的代码修改"])
def test_explicit_start_can_execute_previously_discussed_software_plan(instruction):
    router = TaskProtocolSelector()
    previous = router.route("先讨论代码修改方案，不要执行")
    task = {"status": "planned", "objective": "修改本地代码", "execution_requested": False,
            "execution_context": {"profile": "local_files", "protocols": ["coding"]}}
    started = router.route(instruction, task, previous)
    assert started["execution_requested"]
    assert not started["constraints"]["read_only"]


@pytest.mark.parametrize("text", ["修复 calc.py 并测试", "构建一个 HTML 猜数字小游戏", "帮我编写一个函数"])
def test_software_tasks_still_use_coding_workflow(text):
    route = TaskProtocolSelector().route(text)
    assert "coding" in route["protocols"]
    assert route["execution_requested"]


@pytest.mark.parametrize("text,source_delivery", [
    ("生成一个 Python 程序文件 main.py", True),
    ("创建 main.py 文件，实现一个求和函数", True),
    ("创建 main.py 文件", True),
    ("生成一个 Python 统计程序文件 main.py", True),
    ("编写 Python 脚本清洗数据并生成 summary.csv", False),
    ("用 MATLAB 统计数据并生成 summary.csv", False),
])
def test_source_delivery_requires_verification_while_computation_keeps_task_acceptance(text, source_delivery):
    route = TaskProtocolSelector().route(text)
    assert route["execution_requested"]
    assert ("coding" in route["protocols"]) is source_delivery
    change = {"ok": True, "data": {"kind": "source"},
              "observations": [{"kind": "resource_changed", "path": "main.py"}]}
    assert DevelopmentPolicy().requires_change_verification(change, run_state=route) is source_delivery


@pytest.mark.parametrize("text,has_plan", [
    ("创建 Word 会议纪要", True),
    ("读取 summary.csv 并给出结论", True),
    ("只读分析这份资料并给出结论", True),
    ("编写会议纪要", False),
    ("解释 Python 的 mean 函数", False),
    ("只讨论这段代码", True),
])
def test_task_plan_is_available_for_execution_without_forcing_chat(text, has_plan):
    route = TaskProtocolSelector().route(text)
    selected = select_tools(ToolRegistry().values(), route, token_budget=16000)
    assert ("plan" in {item.name for item in selected}) is has_plan
