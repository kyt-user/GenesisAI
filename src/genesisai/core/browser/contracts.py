"""浏览器操作使用明确动作类型，页面观察保留版本和坐标。"""
from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import JsonValue, Param

BrowserId = Annotated[str, Param('已授权浏览器实例编号，来自 browser_tabs', pattern='^browser_[a-zA-Z0-9_-]{16,80}$')]
TabId = Annotated[int, Param('已授权标签页编号，来自 browser_tabs', ge=0)]
PageVersion = Annotated[str, Param('最近一次观察的页面版本；变化后必须重新观察', min_length=1, max_length=200)]
ElementId = Annotated[str, Param('同一页面版本观察到的元素编号，不能猜测', min_length=1, max_length=100)]


@dataclass(frozen=True)
class Navigate:
    operation: Literal['navigate']
    url: Annotated[str, Param('同一已授权来源的 HTTP/HTTPS 网址', min_length=1, max_length=8000)]


@dataclass(frozen=True)
class Click:
    operation: Literal['click']
    element_id: ElementId


@dataclass(frozen=True)
class Hover:
    operation: Literal['hover']
    element_id: ElementId


@dataclass(frozen=True)
class TypeText:
    operation: Literal['type']
    element_id: ElementId
    text: Annotated[str, Param('输入普通文本，不支持向密码框填入凭据', max_length=10000)]
    clear: Annotated[bool, Param('先清空当前普通输入框')] = False


@dataclass(frozen=True)
class Scroll:
    operation: Literal['scroll']
    delta_y: Annotated[float, Param('垂直滚动距离，CSS 像素', ge=-10000, le=10000)]
    delta_x: Annotated[float, Param('水平滚动距离，CSS 像素', ge=-10000, le=10000)] = 0


@dataclass(frozen=True)
class Key:
    operation: Literal['key']
    key: Annotated[Literal['Enter', 'Tab', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
                           'Backspace', 'Delete', 'Home', 'End', 'PageUp', 'PageDown', 'Space'], Param('允许的单个交互按键')]
    shift: Annotated[bool, Param('同时按下 Shift')] = False


@dataclass(frozen=True)
class Viewport:
    operation: Literal['viewport']
    width: Annotated[int, Param('目标视口宽度，CSS 像素', ge=200, le=3840)]
    height: Annotated[int, Param('目标视口高度，CSS 像素', ge=200, le=2160)]
    device_pixel_ratio: Annotated[float, Param('设备像素比', ge=.5, le=3)] = 1


@dataclass(frozen=True)
class Release:
    operation: Literal['release']


Action = Annotated[Navigate | Click | Hover | TypeText | Scroll | Key | Viewport | Release,
                   Param('有限浏览器动作；每个动作只允许自身声明字段', discriminator='operation')]


@dataclass(frozen=True)
class Clip:
    x: Annotated[float, Param('裁剪左上角相对页面的 CSS 横坐标', ge=0)]
    y: Annotated[float, Param('裁剪左上角相对页面的 CSS 纵坐标', ge=0)]
    width: Annotated[float, Param('视口内裁剪宽度，CSS 像素', ge=1, le=3840)]
    height: Annotated[float, Param('视口内裁剪高度，CSS 像素', ge=1, le=2160)]


@dataclass(frozen=True)
class AuthorizedTab:
    browser_id: str
    browser_version: str
    tab_id: int
    origin: str
    url: str
    title: str


@dataclass(frozen=True)
class BrowserTabs:
    connected_browsers: int
    tabs: list[AuthorizedTab]
    authorization_required: bool


@dataclass(frozen=True)
class Bounds:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class Element:
    element_id: str
    role: str
    name: str
    bounds: Bounds
    tag: str
    input_type: str | None = None
    dom_id: str | None = None
    classes: list[str] | None = None


@dataclass(frozen=True)
class Observation:
    browser_id: str
    tab_id: int
    page_version: str
    url: str
    title: str
    observed_at: str
    viewport: dict[str, JsonValue]
    scroll: dict[str, JsonValue]
    elements: list[Element]
    text: str
    elements_truncated: bool
    visual_check: str
    images: list[dict[str, JsonValue]]
    untrusted_content: Literal[True]
    code_evidence: dict[str, JsonValue]
    source_refs: list[str]
    observation_ref: str
    ready_state: Literal['loading', 'interactive', 'complete'] | None = None
    screenshot: dict[str, JsonValue] | None = None
    action_result: dict[str, JsonValue] | None = None
    inspection: dict[str, JsonValue] | None = None
    diagnostics: dict[str, JsonValue] | None = None


@dataclass(frozen=True)
class Released:
    released: Literal[True]
    browser_id: str
    tab_id: int
