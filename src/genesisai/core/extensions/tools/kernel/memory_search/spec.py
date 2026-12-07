from genesisai.core.tools.base import ToolSpec, object_schema

SPEC = ToolSpec(
    routes=('memory',),
    parameters=object_schema(
        [],
        query={"type": "string", "minLength": 1, "maxLength": 4000},
        corpus={"type": "string", "enum": ["all", "history", "project", "code"]},
        limit={"type": "integer", "minimum": 1, "maximum": 100},
        offset={"type": "integer", "minimum": 0},
        start_time={"type": "string", "description": "仅 history：带时区 ISO8601 起点（包含）；无关键词时须提供至少一个筛选条件"},
        end_time={"type": "string", "description": "仅 history：带时区 ISO8601 终点（不包含）"},
        session_id={"type": "string", "minLength": 1, "maxLength": 100, "description": "仅 history：限定当前工作区中的会话"},
        run_id={"type": "string", "minLength": 1, "maxLength": 100, "description": "仅 history：限定逻辑运行"},
        task_id={"type": "string", "minLength": 1, "maxLength": 100, "description": "仅 history：按任务已登记的运行定位原文"},
        current_session_first={"type": "boolean", "description": "默认 true：相关命中优先当前会话；不会扩大工作区范围"},
        snapshot={"type": "integer", "minimum": 0, "description": "all/history 的历史水位：改词及翻页原样复用；all 的知识和代码不受此水位限制；0 表示空历史快照"},
    ),
    permission="core",
    history_lookup=True,
    side_effect=False,
    max_output_chars=24000,
)
