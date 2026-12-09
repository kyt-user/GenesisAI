"""受信任内置工具入口清单；新增工具必须显式登记，禁止扫描工作区导入。"""

BUILTIN_MODULES = tuple('genesisai.core.extensions.tools.' + name + '.tool' for name in (
    'kernel.ask_user', 'kernel.attempt_completion', 'kernel.calculate_price', 'kernel.discover_tools',
    'kernel.browser_tabs', 'kernel.browser_observe', 'kernel.browser_action',
    'kernel.editor', 'kernel.fetch_private_resource', 'kernel.fetch_web_content', 'kernel.inspect_project',
    'kernel.list_files', 'kernel.memory_maintenance', 'kernel.memory_read', 'kernel.memory_search',
    'kernel.memory_write', 'kernel.plan', 'kernel.read_files', 'kernel.read_image', 'kernel.read_job',
    'kernel.render_web_page', 'kernel.run_commands', 'kernel.search_codebase', 'kernel.stop_job',
    'kernel.use_skill', 'kernel.write_job_input',
    'office.docx_create', 'office.docx_edit', 'office.docx_read', 'office.pdf_create', 'office.pdf_ocr',
    'office.pdf_read', 'office.pptx_create', 'office.pptx_read', 'office.xlsx_create',
    'office.xlsx_edit', 'office.xlsx_read',
    'media.audio_transcribe', 'media.media_audio', 'media.media_probe', 'media.video_frames',
    'novel.chapter_list', 'novel.chapter_outline', 'novel.chapter_read', 'novel.consistency_check',
))
