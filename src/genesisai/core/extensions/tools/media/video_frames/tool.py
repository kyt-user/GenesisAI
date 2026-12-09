"""用本地 ffmpeg 按时间抽取视频帧到新 PNG 文件；每批最多16张，沿 next_seconds 继续，生成后可用 read_image 查看；不代表已看完整视频的声明入口。"""
from typing import Annotated

from genesisai.core.tools import Access, Job, Param, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.media.contracts import VideoFrames


def prepare(ctx, arguments):
    """冻结实际读写路径与版本，供授权和执行前核对。"""
    from .service import Service
    return Service().prepare(ctx, arguments)


@tool(
    category='media',
    routes=('video', '视频', 'media'),
    access=Access('write', 'output'),
    execution=Job(),
    prepare=prepare
)
def video_frames(ctx: ToolContext, *,
    path: PathArgument,
    output_prefix: Annotated[str, Param('输出目录内的 PNG 路径前缀；追加 -0000.png 等编号', min_length=1, max_length=1900)],
    start_seconds: Annotated[float, Param('片段起始秒数', ge=0, unit='秒')] = 0,
    interval_seconds: Annotated[float, Param('相邻抽样帧间隔', ge=.01, unit='秒')] = 1,
    count: Annotated[int, Param('最多抽样帧数', ge=1, le=16)] = 1,
    expected_sha256: HashArgument = None
) -> VideoFrames:
    """用本地 ffmpeg 按时间抽取视频帧到新 PNG 文件；每批最多16张，沿 next_seconds 继续，生成后可用 read_image 查看；不代表已看完整视频。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = video_frames
