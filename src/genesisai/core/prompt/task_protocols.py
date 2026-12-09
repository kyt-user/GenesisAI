"""任务协议选择：根据用户输入与活动任务推断协议集合与继续意图。

从 `agent/loop.py` 拆出（规格 §6），属 L4 core；agent 经 `PromptPort` 调用，
自身不 import 任何 core.*。
"""

from __future__ import annotations

import re

from genesisai.shared.budgets import is_recall_request, needs_history_lookup
from genesisai.core.tools.selection import FORMAT_TERMS


_URL = re.compile(r"https?://[^\s<>()]+", re.I)
_NETWORK_ACTION = r'(?:联网|上网|访问(?:外部)?网络)'
_NETWORK_DENIAL = (r'(?:禁止|不要|不能|不得|不许|不准|请勿|不允许|不可以|不可)\s*(?:你|您)?\s*(?:再|擅自|自动)?\s*' + _NETWORK_ACTION
                  + r'|离线(?:处理|完成|操作)|\b(?:do not|must not|cannot|can\x27t|don\x27t)\s+(?:access the network|browse|go online)\b|\bno network\b')
_NETWORK_RELEASE = (r'(?:取消|解除|撤销)\s*(?:(?:之前|此前|原先|原来|刚才)(?:的)?\s*)?'
                    r'(?:[“\"\x27‘`]?\s*(?:禁止|不能|不得|不许|不要|请勿|不允许|不可以)\s*' + _NETWORK_ACTION
                    + r'\s*[”\"\x27’`]?\s*(?:的)?(?:限制|要求|约束|禁令)|(?:联网|网络访问)(?:限制|禁令))'
                    r'|不再(?:禁止|限制)' + _NETWORK_ACTION + r'|(?:允许|可以)\s*' + _NETWORK_ACTION + r'|联网权限已恢复')
_NETWORK_STATEMENT = re.compile(r'(?P<release>' + _NETWORK_RELEASE + r')|(?P<denial>' + _NETWORK_DENIAL + r')', re.I)
_NETWORK_CONDITION = re.compile(r'如果|假如|假设|倘若|若(?!干)|一旦|除非|只有|等(?:到|我|你|您|用户)|待(?:我|你|您|用户)|\b(?:if|suppose|assuming)\b', re.I)
_NETWORK_QUOTES = re.compile(r'“[^”\n]*”|‘[^’\n]*’|"[^"\n]*"|\x27[^\x27\n]*\x27|`[^`\n]*`')
_NETWORK_GRANT_PREFIX = re.compile(r'^\s*(?:(?:现在|当前|本次|这次|本任务|此次|接下来|我|已经|已|明确|正式|请|你|您|并且|并|新要求|补充要求|补充|权限|规则)\s*)*[:：]?\s*$')
_NETWORK_GRANT_CONDITION = re.compile(r'前提|条件|仅在|只在|只有|除非|的话|的情况下|之前|之后|以后|后(?:再|才|方)|(?:先|需要|必须|须|要经).{0,16}(?:确认|批准|授权|许可|同意|问)|(?:了)?[吗么呢吧]')


def network_constraint(text):
    """返回明确禁止/恢复或未变更；引用、询问和条件命题不自动改变任务权限。"""
    decision = None
    for sentence in re.findall(r'[^。！？!?；;\n.]+[。！？!?；;\n.]?', _URL.sub(' ', text)):
        conditional = False
        for clause in re.split(r'[，,]', sentence):
            if re.match(r'\s*(?:但现在|但是现在|实际上)', clause):
                conditional = False
            quotes = list(_NETWORK_QUOTES.finditer(clause))
            for statement in _NETWORK_STATEMENT.finditer(clause):
                prefix, suffix = clause[:statement.start()], clause[statement.end():]
                questioning = sentence if statement.lastgroup == 'release' else clause
                if '?' in questioning or '？' in questioning:
                    continue
                if conditional or _NETWORK_CONDITION.search(prefix):
                    continue
                if re.match(r'\s*(?:请)?(?:解释|说明|讨论|如何|怎么|为什么|是否|能否)', prefix):
                    continue
                if re.match(r'\s*(?:吗|么|怎么办|是什么意思|的含义)', suffix):
                    continue
                quoted = next((item for item in quotes if item.start() < statement.start() < item.end()), None)
                if quoted and not re.search(r'(?:要求|规则|限制|约束|指令|遵守|执行)[：:\s]*$', clause[:quoted.start()]):
                    continue
                if re.search(r'(?:不是|并非|并不是|不必|无需|不需要)\s*$', prefix):
                    continue
                if re.search(r'(?:不要|不得|不能|禁止|请勿|不许|不)\s*$', prefix):
                    # “不要取消禁止联网限制”继续明确禁网；否定禁止本身不算新禁令。
                    if statement.lastgroup == 'release':
                        decision = True
                    continue
                if statement.lastgroup == 'release' and (not _NETWORK_GRANT_PREFIX.fullmatch(prefix)
                        or _NETWORK_GRANT_CONDITION.search(sentence.replace(statement.group(), '', 1))
                        or _NETWORK_CONDITION.search(sentence)):
                    # 只接受直接授权；“我没有允许”“这不代表允许”“请确认可以”不是恢复权限。
                    continue
                decision = statement.lastgroup == 'denial'
            conditional |= bool(_NETWORK_CONDITION.search(clause))
    return decision


_DISCUSSION = re.compile(r"先讨论|先规划|只讨论|仅讨论|继续讨论|(?:不要|禁止|暂不)(?:再)?(?:执行|运行)|暂时不要(?:执行|开始|动手)|do not (?:execute|run)|discussion only", re.I)
_READ_ONLY = re.compile(r"只读|仅分析|(?:不要|禁止|不能|不得|不许|请勿)(?:修改|编辑|改动|写入|覆盖|删除|移动|重命名)|不要写|暂时不要|do not (?:modify|edit|write|delete)|read.only", re.I)
_PATH_DENIAL = re.compile(
    r"(?:暂时不要|不要|禁止|不能|不得|不许|请勿)(?:修改|编辑|改动|写入|覆盖|删除|移动|重命名)\s*(?:(?:测试)?文件\s*)?"
    r"|\bdo not (?:modify|edit|write(?: to)?|delete)\s+(?:the file\s+)?", re.I)
_CONSTRAINT_PATH = re.compile(
    r'`([^`\r\n]+)`|"([^"\r\n]+)"|“([^”\r\n]+)”|\'([^\'\r\n]+)\''
    r'|((?:[A-Za-z]:[\\/]|\.{0,2}[\\/])?[A-Za-z0-9_.-]+(?:[\\/][A-Za-z0-9_.-]+)*(?:\.[A-Za-z0-9_-]+|[\\/]))')


def write_constraints(text):
    """只将禁写动作紧邻的明确路径收窄为局部约束，歧义表述仍按全局只读。"""
    paths, spans, ambiguous = [], [], False
    for denial in _PATH_DENIAL.finditer(text):
        cursor, found = denial.end(), []
        while match := _CONSTRAINT_PATH.match(text, cursor):
            path = next(value for value in match.groups() if value is not None)
            if not path.strip() or any(char in path for char in '\0\r\n*?'):
                break
            found.append(path)
            cursor = match.end()
            separator = re.match(r'\s*(?:、|和|以及|及|,\s*|\band\b)\s*', text[cursor:], re.I)
            if separator is None:
                break
            cursor += separator.end()
            if not _CONSTRAINT_PATH.match(text, cursor) and ',' not in separator.group():
                ambiguous = True
        if found:
            paths.extend(found)
            spans.append((denial.start(), cursor))
    remaining = text
    for start, end in reversed(spans):
        remaining = remaining[:start] + ' ' * (end - start) + remaining[end:]
    return ambiguous or bool(_READ_ONLY.search(remaining)), list(dict.fromkeys(paths))


_LOCAL_ACTION = re.compile(r"修复|重构|修改|运行|执行(?:脚本|命令|程序)|跑测试|移动文件|删除文件|(?<![a-z])(?:fix|refactor|pytest)(?![a-z])", re.I)
_LOCAL_PATH = re.compile(r"[a-z]:[\\/]|(?:^|\s)(?:\./|/[^/])", re.I)
_FILE_SUBJECT = re.compile(
    r"文件|目录|工作区|脚本|本地(?:资料|数据)|这份(?:数据|资料|文档)|工作簿|电子表格|办公文档|演示文稿|幻灯片"
    r"|(?<![a-z0-9_])(?:csv|tsv|docx|xlsx|pptx|pdf|word|excel|powerpoint)(?![a-z0-9_])"
    r"|[\w.-]+\.(?:txt|md|json|yaml|yml|csv|tsv|docx|xlsx|pptx|pdf|py|m|js|ts|html)(?![a-z0-9_])", re.I)
_LANGUAGE = re.compile(r"(?<![a-z0-9_])(?:python|matlab)(?![a-z0-9_])", re.I)
_TASK_ACTION = re.compile(
    r"创建|生成|制作|编写|写入|保存|导出|修改|移动|复制|重命名|删除|整理|读取|阅读|查看|检查|分析|统计|计算|汇总|处理|清洗|去重|提取|绘图|画图|运行|执行"
    r"|\b(?:create|generate|write|save|export|edit|move|copy|rename|delete|read|inspect|analy[sz]e|calculate|summari[sz]e|run|execute)\b", re.I)
# 运行命令表示执行意图，只有明确的改动动作才能更新既有写入约束。
_MUTATION_ACTION = re.compile(r"创建|生成|制作|编写|写入|保存|导出|修改|移动|复制|重命名|删除|实现|修复|构建|开发|重构|\b(?:create|generate|write|save|export|edit|move|copy|rename|delete|fix|refactor|implement|build|develop)\b", re.I)
_SOFTWARE_SUBJECT = re.compile(
    r"代码|源码|仓库|软件|编程|重构|报错|小游戏|(?<![a-z0-9_])(?:bug|pyproject|pip|ruff|mypy|html)(?![a-z0-9_])"
    r"|(?:创建|开发|构建|修复|修改).{0,10}(?:网页|网站)"
    r"|(?:实现|开发|构建|修复).{0,10}(?:功能|接口|应用|程序)"
    r"|(?:编写|实现|修复|修改|重构).{0,12}(?:函数|模块|类\b)"
    r"|(?:修复|修改|重构).{0,24}[\w.-]+\.(?:py|js|ts|tsx|jsx|java|go|rs|cpp|c)\b", re.I)
_SOURCE_DELIVERY = re.compile(
    r"(?:创建|生成|编写).{0,24}(?:源码文件|源代码文件|程序文件)"
    r"|(?:创建|生成|编写)\s*(?:(?:一个|一份)\s*)?[\w.-]+\.(?:py|m|js|ts|tsx|jsx|java|go|rs|cpp|c)(?![a-z0-9_])", re.I)
_BUILDER_REQUEST = re.compile(
    r'创造模式|^/?create_(?:tool|skill|mcp)\b|能力库'
    r'|(?:创建|构建|制作|开发|注册|修订|测试|试用).{0,16}(?:外挂|扩展能力|skill|mcp)'
    r'|(?:创建|构建|制作|开发).{0,8}(?:可复用|可重复使用).{0,6}(?:工具|tool\b)'
    r'|\b(?:create|build|develop)\b.{0,24}\breusable\s+(?:tool|skill)\b'
    r'|\b(?:create|build|register|revise|test)\b.{0,24}\b(?:mcp|skill)\b', re.I)


def asks_for_explanation(text):
    return bool(re.match(r'^\s*(?:(?:请|帮我|麻烦你|只|仅)\s*)*(?:解释|说明|讨论|如何|怎么|为什么|是否支持|能否支持|explain\b|how\b|why\b)', text, re.I))


def new_task_requested(text):
    # 提及或否定“新任务”不代表用户要求丢弃当前目标。
    return bool(re.search(r'(?:^|[。！？!?\n])\s*(?:(?:好|好的)[，,]\s*)?'
                          r'(?:(?:现在|接下来)(?:开始|是)?|开始|这是(?:一个)?)?'
                          r'(?:新任务|另一个任务|换个话题|new task)(?:[\s:：，,。.!！?？]|$)', text, re.I))


def _local_subject(text):
    """文件、执行语言和明确路径表示本地工作对象，不等同软件开发。"""
    return bool(_FILE_SUBJECT.search(text) or _LANGUAGE.search(text) or _LOCAL_PATH.search(text))


def _software_workflow(text):
    """使用代码完成计算不自动进入软件工程流程。"""
    # 明确要求交付源码文件时，源码本身是产物，仍按代码任务验收。
    if _SOURCE_DELIVERY.search(text):
        return True
    computation = _LANGUAGE.search(text) and re.search(r"数据|统计|计算|汇总|清洗|绘图|画图", text)
    engineering = re.search(r"仓库|软件|重构|修复|(?:修改|维护).{0,12}(?:代码|函数|模块)", text)
    return bool(_SOFTWARE_SUBJECT.search(text) and (not computation or engineering))


def _explicit_execution(text, protocols):
    """从动作与工作对象判断执行意图，不靠 coding 协议授权。"""
    if _DISCUSSION.search(text) or "有什么要问" in text or asks_for_explanation(text):
        return False
    value = _URL.sub(" ", text.casefold())
    # 禁止某个动作本身不构成执行请求；同句的读取等明确动作仍可保留。
    value = re.sub(r"(?:不要|不许|禁止|无需|不用|不得)(?:再)?(?:创建|生成|制作|编写|写入|保存|导出|修改|移动|复制|重命名|删除)", "", value)
    if _TASK_ACTION.search(value) and _local_subject(value):
        return True
    if re.search(r"运行|执行(?:脚本|命令|程序)|跑(?:一下)?测试|\b(?:run|execute)\b", value):
        return True
    if "coding" in protocols and re.search(r"实现|修复|编写|创建|构建|开发|修改|重构|\b(?:fix|refactor|implement|build|develop)\b", value):
        return True
    return bool(re.search(r"(?:联网|上网|网上|官网).{0,8}(?:查|搜索|检索|研究)|(?:读取|阅读|查看|研究|调研).{0,12}https?://", text, re.I))


def select_initial_profile(text: str) -> str:
    """只选择起始工作流程；能力可组合，权限不由分类结果授予。"""
    value = _URL.sub(" ", text.casefold())
    if is_recall_request(value):
        return "direct_answer"
    if needs_history_lookup(value) and not _LOCAL_ACTION.search(value):
        return "direct_answer"
    if network_constraint(text) is not True:
        if any(word in value for word in ("深度调研", "深入调研", "全面调研", "deep research")):
            return "web_deep"
        if any(word in value for word in ("专题报告", "比较并整理", "对比报告", "研究报告")):
            return "web_normal"
    local_action = bool(_LOCAL_ACTION.search(value) or (_TASK_ACTION.search(value) and _local_subject(value)))
    local_path = bool(_LOCAL_PATH.search(value))
    if network_constraint(text) is not True and not local_action and not local_path and (
        _URL.search(text) or re.search(r"(?<![a-z])(?:github|gitlab)(?![a-z])", value)
        or any(word in value for word in ("官网", "联网", "上网", "网上查", "网络查询", "搜索", "检索", "目前", "当前价格", "今天", "近期", "最新", "售价", "多少钱"))
    ):
        return "web_quick"
    if any(word in value for word in ("写小说", "续写", "扩写", "角色", "章节", "故事", "剧情", "世界观", "人物设定", "情节", "写作", "创作", "第一章", "下一章")):
        return "creative"
    if asks_for_explanation(text) and not local_path:
        return "direct_answer"
    if local_action or local_path or _FILE_SUBJECT.search(value) or _software_workflow(value) or any(word in value for word in (
        "本地文件", "本地资料", "这个目录", "工作区", "代码", "仓库", "测试", "报错", "文件管理", "办公文档", "工作簿", "演示文稿",
    )) or re.search(r"(?<![a-z0-9_])(?:git|bug|python|pyproject|pip|ruff|mypy|skill|docx|xlsx|pptx|pdf)(?![a-z0-9_])", value):
        return "local_files"
    return "direct_answer"

_CONTINUATION_EXACT = {
    "开始",
    "开始吧",
    "继续",
    "继续吧",
    "继续实现",
    "继续执行",
    "运行",
    "执行",
    "run",
    "execute",
    "开始实现",
    "开始执行",
    "开始写",
    "动手吧",
    "就这样",
    "按这个来",
    "按默认来",
    "按你的默认来",
    "就按默认来",
    "就按你的默认来",
    "照默认来",
    "可以",
    "可以开始",
    "同意",
    "确认",
    "没问题",
    "照这个方案做",
    "按这个方案做",
}
_DEFAULT_PLAN_EXACT = {
    "就这样",
    "按这个来",
    "按默认来",
    "按你的默认来",
    "就按默认来",
    "就按你的默认来",
    "照默认来",
    "照这个方案做",
    "按这个方案做",
    "可以",
    "同意",
    "确认",
}


def _normalize(text: str) -> str:
    """去除空白与常见中英文标点，并转小写。"""
    return re.sub(r"[\s，。！？!,.；;：:]+", "", (text or "").casefold())


class TaskProtocolSelector:
    """按关键词判定继续意图与所需协议集合（原 Runner 静态谓词，属 L4 core）。"""

    def is_task_continuation(self, text: str, active_task) -> bool:
        """判断当前输入是否明确续接活动任务，不预设任务领域。"""
        if not active_task or active_task.get("status") in {"completed", "cancelled", "superseded"}:
            return False
        if 'capability_builder' in active_task.get('execution_context', {}).get('protocols', []):
            return False
        value = _normalize(text)
        if _DISCUSSION.search(text) or new_task_requested(text) or re.search(r"停止|取消", text):
            return False
        return value in _CONTINUATION_EXACT or bool(re.match(
            r"(?:请|帮我)?(?:继续(?:实现|执行|运行|修复|修改|开发|完成|创建|生成|整理|分析|读取|统计|研究)|按(?:刚才|上述|之前|这个|该)(?:的)?(?:计划|方案|清单).*(?:实现|执行|修复|完成|处理))", value
        ))

    def accepts_default_plan(self, text: str) -> bool:
        """判断文本是否表示接受默认计划。"""
        return _normalize(text) in _DEFAULT_PLAN_EXACT

    def requests_execution(self, text: str, protocols) -> bool:
        """判断是否要求实际操作，读取分析也属于执行。"""
        return _explicit_execution(text, protocols)

    def __init__(self):
        self.selectors = {}

    def route(self, text: str, active_task=None, previous=None) -> dict:
        new_task = new_task_requested(text)
        continuation = self.is_task_continuation(text, active_task)
        followup = continuation or bool(re.search(r"刚才|上述|上面|之前|你不是|再试|重试|为什么|怎么会|继续", text))
        builder_continuation = bool(previous and "capability_builder" in previous.get("capability_routes", [])
                                    and (followup or _normalize(text) in _CONTINUATION_EXACT
                                         or re.search(r"开始(?:创建|构建|制作)|^(?:那就|就按|按你|不用|不保|保留|不要保)", text)))
        if new_task:
            followup = continuation
            builder_continuation = False
        followup |= builder_continuation
        profile = select_initial_profile(text)
        protocols = self.protocols_for(text)
        if continuation:
            context = active_task.get("execution_context", {})
            objective = active_task.get("objective", "")
            # 结构化上下文尚未记录时按原目标推断，短回复不改变原任务类型。
            profile = context.get("profile", select_initial_profile(objective))
            protocols = list(dict.fromkeys([*context.get("protocols", self.protocols_for(objective)), *protocols]))
        if builder_continuation:
            protocols = ["capability_builder"]
        if "capability_builder" in protocols:
            profile = "local_files"
        routes = {profile, *protocols}
        if continuation:
            routes.update(active_task.get("execution_context", {}).get("capability_routes", []))
        historical = needs_history_lookup(text)
        if historical:
            routes.add("memory")
        value = _URL.sub(" ", text.casefold())
        for route, pattern in {
            "capability_builder": _BUILDER_REQUEST,
            "local_files": r"\b(?:local|files?|directory|workspace)\b",
            "testing": r"\b(?:tests?|testing|pytest)\b",
            "web": r"\b(?:web|online|internet)\b",
            "image": r"图片|截图|图像|image|\.png|\.webp|\.jpg",
            "jobs": r"后台|作业|job_|background job",
            "mcp": r"mcp", "skill": r"技能|skill",
            "memory": r"历史|记忆|之前|上次|上一轮|memory",
        }.items():
            if re.search(pattern, value):
                routes.add(route)
        for fmt, words in FORMAT_TERMS.items():
            if any(word in value for word in words):
                routes.add(fmt)
        network_update = network_constraint(text)
        if network_update is not True and (profile.startswith("web") or _URL.search(text) or any(w in text for w in ("联网", "上网", "官网", "查文档"))):
            routes.add("web")
        discussion_only = bool(_DISCUSSION.search(text))
        global_read_only, protected_paths = write_constraints(text)
        current_read_only = discussion_only or global_read_only
        constraints = {"network_forbidden": network_update is True, "read_only": current_read_only}
        constraint_updates = [{'key': key, 'value': True, 'scope': 'task'} for key, value in constraints.items() if value]
        active_open = bool(active_task and active_task.get("status") not in {"completed", "cancelled", "superseded"})
        # 未结束任务的权限约束持续生效，不依赖短句是否命中续接关键词。
        if previous and not new_task and (active_open or (followup and not active_task)):
            for key in constraints:
                constraints[key] |= previous.get("constraints", {}).get(key, False)
            protected_paths = list(dict.fromkeys([*previous.get('constraints', {}).get('protected_paths', []), *protected_paths]))
        if protected_paths:
            constraints['protected_paths'] = protected_paths
            constraint_updates.append({'key': 'protected_paths', 'value': protected_paths, 'scope': 'task'})
        if followup and previous:
            routes.update(previous.get("capability_routes", []))
            if self.requests_execution(text, protocols) and _MUTATION_ACTION.search(text) and not current_read_only:
                constraints["read_only"] = False
                constraint_updates.append({'key': 'read_only', 'value': False, 'scope': 'task'})
            if builder_continuation and not current_read_only and re.search(r"开始(?:创建|构建|制作|执行)", text):
                constraints["read_only"] = False
                constraint_updates.append({'key': 'read_only', 'value': False, 'scope': 'task'})
        if network_update is False:
            constraints['network_forbidden'] = False
            constraint_updates.append({'key': 'network_forbidden', 'value': False, 'scope': 'task'})
        if constraints['network_forbidden']:
            # 约束继承后也移除网络路线，不能因禁止语句中的联网词或旧路线再次加入。
            routes = {route for route in routes if route != 'web' and not route.startswith('web_')}
            if profile.startswith('web'):
                profile = 'local_files' if _local_subject(text) or _local_subject((active_task or {}).get('objective', '')) else 'direct_answer'
                routes.add(profile)
        explicit_start = _normalize(text) in {'开始执行', '继续执行', '开始写', '动手吧', '照这个方案做', '按这个方案做'}
        # 续接只读方案不扩大权限；短确认仅能启动原目标已有且未被禁止的写入操作。
        objective = (active_task or {}).get("objective", "")
        planned_write_start = (continuation and explicit_start and _MUTATION_ACTION.search(objective)
                               and not write_constraints(objective)[0])
        explicit_write = self.requests_execution(text, protocols) and _MUTATION_ACTION.search(text)
        if (explicit_write or planned_write_start) and not current_read_only:
            constraints['read_only'] = False
            constraint_updates.append({'key': 'read_only', 'value': False, 'scope': 'task'})
        constraint_updates = list({item['key']: item for item in constraint_updates}.values())
        builder_execution = "capability_builder" in protocols and not constraints["read_only"] and not asks_for_explanation(text)
        capability_goal = (previous or {}).get("capability_goal", "registered") if builder_continuation else "registered"
        if builder_execution:
            if re.search(r"(?:只|仅|先).{0,4}(?:创建|构建)?草稿|不要注册|暂不注册", text):
                capability_goal = "draft"
            elif re.search(r"(?:只|仅|先).{0,4}(?:测试|试用)", text):
                capability_goal = "tested"
            elif re.search(r"注册|安装|连接上|接入", text):
                capability_goal = "registered"
        requested = self.requests_execution(text, protocols)
        if continuation:
            # 短确认继承原执行意图；先讨论形成的只读约束不能被“继续”自动解除。
            inherited_execution = bool((previous or {}).get("execution_requested", active_task.get("execution_requested")))
            objective_execution = self.requests_execution(active_task.get("objective", ""), protocols)
            requested |= inherited_execution or (not constraints["read_only"] and objective_execution) or explicit_start
        execution_requested = not discussion_only and (builder_execution or requested)
        return {
            "new_task": new_task,
            "history_lookup": historical,
            "constraint_updates": constraint_updates,
            "capability_goal": capability_goal,
            "profile": profile,
            "protocols": protocols,
            "capability_routes": sorted(routes),
            "constraints": constraints,
            "followup": followup,
            "discussion_only": discussion_only,
            "task_continuation": continuation and execution_requested,
            "execution_requested": execution_requested,
        }

    def register(self, name, selector):
        if not name or name in self.selectors or not callable(selector):
            raise ValueError("Protocol selector requires a unique name and callable")
        self.selectors[name] = selector

    def protocols_for(self, text: str) -> list:
        """根据用户输入关键词推断所需的协议列表。"""
        value = _URL.sub(" ", text.casefold())
        result = []
        if _BUILDER_REQUEST.search(value):
            return ["capability_builder"]
        if _software_workflow(value):
            result.append("coding")
        if any(
            word in value
            for word in (
                "测试",
                "pytest",
                "unittest",
                "npm test",
                "cargo test",
                "跑测试",
                "跑一下测试",
            )
        ):
            result.append("testing")
        if re.search(r"(?<![a-z])(?:git|diff)(?![a-z])|提交记录|分支", value):
            result.append("git_read")
        if any(
            word in value for word in ("文件", "目录", "移动", "重命名", "删除", "整理")
        ):
            result.append("file_management")
        if any(
            word in value
            for word in (
                "docx",
                "xlsx",
                "pptx",
                "pdf",
                "word",
                "excel",
                "powerpoint",
                "办公文档",
            )
        ):
            result.append("office")
        if any(
            word in value
            for word in (
                "调试",
                "debug",
                "排查",
                "为什么失败",
                "异常",
                "traceback",
                "错误信息",
            )
        ):
            result.append("debugging")
        if any(
            word in value
            for word in (
                "写小说",
                "续写",
                "扩写",
                "章节",
                "故事",
                "剧情",
                "角色",
                "世界观",
                "创作",
                "写作",
            )
        ):
            result.append("creative_writing")
        if any(word in value for word in ("修改", "润色", "改写", "修订", "审稿")):
            result.append("revision")
        result.extend(
            name
            for name, selector in self.selectors.items()
            if selector(text) and name not in result
        )
        return result
