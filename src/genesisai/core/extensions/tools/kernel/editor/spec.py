from genesisai.core.tools.base import ToolSpec, object_schema

TEXT_REFERENCE = object_schema(['path', 'sha256'],
    path={'type': 'string', 'minLength': 1, 'maxLength': 2000},
    sha256={'type': 'string', 'minLength': 64, 'maxLength': 64})

SPEC = ToolSpec(
    routes=('direct_answer', 'local_files', 'file_management', 'coding', 'revision', 'creative'),
    parameters=object_schema(
        ["operation"],
        operation={"type": "string", "enum": ["create", "replace", "patch", "move", "delete", "copy", "mkdir"]},
        path={"type": "string", "minLength": 1, "maxLength": 2000,
              "description": "create 的相对路径由 scope 决定，默认 output；replace/patch/delete/mkdir 相对工作区；copy 的目标相对产物目录。预览 target 为实际绝对路径。"},
        content={"type": "string", "maxLength": 100000},
        content_ref=TEXT_REFERENCE,
        source={"type": "string", "minLength": 1, "maxLength": 2000},
        destination={"type": "string", "minLength": 1, "maxLength": 2000},
        old_text={"type": "string", "minLength": 1, "maxLength": 100000},
        new_text={"type": "string", "maxLength": 100000},
        old_text_ref=TEXT_REFERENCE,
        new_text_ref=TEXT_REFERENCE,
        patches={"type": "array", "minItems": 1, "items": object_schema(
            ["path"], path={"type": "string", "minLength": 1, "maxLength": 2000},
            patch={"type": "string", "minLength": 1, "maxLength": 100000},
            patch_ref=TEXT_REFERENCE,
            expected_sha256={"type": "string", "minLength": 64, "maxLength": 64})},
        patch={"type": "string", "minLength": 1, "maxLength": 100000,
               "description": "带行号的 unified diff，例如 @@ -1,1 +1,1 @@\\n-旧行\\n+新行；不支持裸 @@。批量使用 patches，每项遵循相同格式。"},
        patch_ref=TEXT_REFERENCE,
        expected_sha256={"type": "string", "minLength": 64, "maxLength": 64},
        source_refs={"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 2000}},
        scope={"type": "string", "enum": ["output", "workspace"], "default": "output",
               "description": "仅用于 create：output 在产物目录新建（默认），workspace 在工作区新建。其他操作不接受 scope。"},
    ),
    execution="job",
    permission="write",
    path_scope="workspace",
    side_effect=True,
    max_output_chars=4000,
)
