"""用本地 ffprobe 查看授权音视频的时长、轨道和编解码信息；缺少程序明确报错，不分析画面或转写语音的声明入口。"""


from genesisai.core.tools import Access, Job, ToolContext, tool
from genesisai.core.extensions.tools.office.contracts import PathArgument, HashArgument
from genesisai.core.extensions.tools.media.contracts import MediaProbe


@tool(
    category='media',
    routes=('media', 'video', 'audio', '视频', '音频'),
    access=Access('read', 'authorized'),
    execution=Job()
)
def media_probe(ctx: ToolContext, *,
    path: PathArgument,
    expected_sha256: HashArgument = None
) -> MediaProbe:
    """用本地 ffprobe 查看授权音视频的时长、轨道和编解码信息；缺少程序明确报错，不分析画面或转写语音。"""
    arguments = {key: value for key, value in locals().items() if key != "ctx" and value is not None}
    from .service import Service
    return Service().execute(ctx, arguments)


TOOL = media_probe
