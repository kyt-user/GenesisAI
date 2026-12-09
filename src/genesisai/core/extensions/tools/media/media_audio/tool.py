"""用本地 ffmpeg 按时间范围提取音轨为单声道16kHz WAV新文件；沿 next_seconds 继续，不具备语音转写能力的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Job, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.media.contracts import MediaAudio


def prepare(ctx, arguments):
    """冻结实际读写路径与版本，供授权和执行前核对。"""
    from .service import Service
    return Service().prepare(ctx, arguments)


@tool(
    category='media',
    routes=('audio', '音频', 'media', 'video'),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare
)
def media_audio(ctx: ToolContext, *,
    path: PathArgument,
    output: Annotated[str, Param('输出目录内的新 WAV 路径', min_length=1, max_length=2000)],
    start_seconds: Annotated[float, Param('片段起始秒数', ge=0, unit='秒')] = 0,
    duration_seconds: Annotated[float, Param('片段时长上限', ge=.01, le=600, unit='秒')] = 30,
    expected_sha256: HashArgument = None
) -> MediaAudio:
    """用本地 ffmpeg 按时间范围提取音轨为单声道16kHz WAV新文件；沿 next_seconds 继续，不具备语音转写能力。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = media_audio
