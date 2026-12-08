from genesisai.core.tools.base import ToolSpec, object_schema

SPEC = ToolSpec(
    routes=("base", "memory", "tool_output"),
    parameters=object_schema(
        ["ref"],
        ref={"type": "string", "minLength": 1, "maxLength": 100},
        view={'type': 'string', 'enum': ['record', 'content', 'conversation'], 'description': 'content 按字符分页读取用户消息原文；record 读取完整存档记录；conversation 围绕引用查看邻文与完整工具批次'},
        offset={"type": "integer", "minimum": 0},
        revision={"type": "integer", "minimum": 1},
        limit={"type": "integer", "minimum": 1, "maximum": 200000,
               "description": "本页最多读取字符数；默认按模型上下文和剩余空间动态分配，实际范围以 next_offset 为准"},
        before={"type": "integer", "minimum": 0, "maximum": 20, "description": "仅 conversation：引用之前消息数，默认 2；工具批次自动补齐"},
        after={"type": "integer", "minimum": 0, "maximum": 20, "description": "仅 conversation：引用之后消息数，默认 2；工具批次自动补齐"},
        cursor_seq={"type": "integer", "minimum": 1, "description": "仅 conversation：续页使用 next_cursor_seq，并保持相同 ref/before/after/end_seq"},
        end_seq={"type": "integer", "minimum": 1, "description": "仅 conversation：续页原样传回首屏 end_seq，冻结读取窗口"},
    ),
    permission="core",
    history_lookup=True,
    side_effect=False,
    max_output_chars=1500000,
)
