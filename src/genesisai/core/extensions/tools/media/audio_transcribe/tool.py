"""用本地 faster-whisper CPU int8 按时间片转写授权音频；需预装speech依赖及GENESISAI_WHISPER_MODEL本地模型目录，不下载模型、不调用云服务；沿next续读，识别文字需核对原音的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Availability, Job, Output, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.media.contracts import Transcript


@tool(
    category='media',
    routes=('audio', 'speech', 'transcribe', '转写', '语音'),
    access=Access('read', 'authorized'),
    execution=Job(),
    availability=Availability(dependencies=('faster_whisper', 'numpy'), extra='speech'),
    output=Output(max_chars=300000)
)
def audio_transcribe(ctx: ToolContext, *,
    path: PathArgument,
    start_seconds: Annotated[float, Param('片段起始秒数', ge=0, unit='秒')] = 0,
    duration_seconds: Annotated[float, Param('本次转写片段时长上限', ge=.01, le=600, unit='秒')] = 60,
    segment_offset: Annotated[int, Param('当前片段中的识别单元偏移', ge=0)] = 0,
    text_offset: Annotated[int, Param('当前识别单元内的字符偏移', ge=0)] = 0,
    max_chars: Annotated[int, Param('本页正文字符预算', ge=1, le=200000)] = 16000,
    language: Annotated[str | None, Param('识别语言代码；省略时自动识别', min_length=2, max_length=10)] = None,
    expected_sha256: HashArgument = None
) -> Transcript:
    """用本地 faster-whisper CPU int8 按时间片转写授权音频；需预装speech依赖及GENESISAI_WHISPER_MODEL本地模型目录，不下载模型、不调用云服务；沿next续读，识别文字需核对原音。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = audio_transcribe
