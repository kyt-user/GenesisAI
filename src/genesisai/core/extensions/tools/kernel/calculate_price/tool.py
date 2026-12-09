"""内核工具的单一声明；业务服务只负责准备和执行。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from genesisai.core.tools import Access, Availability, Foreground, Job, JsonValue, Output, Param, ToolContext, tool
from genesisai.core.tools.declaration import execute_service, prepare_service


@dataclass(frozen=True)
class Operandsitem:
    """结构化输入，字段由声明统一校验。"""
    type: Annotated[Literal['money', 'quantity', 'rate'], Param('参数 operandsItemType')]
    value: Annotated[str, Param('参数 operandsItemValue', min_length=1, max_length=120)]
    source_ref: Annotated[str, Param('当前会话已读src_引用；user表示当前用户原消息', min_length=1, max_length=64)]
    quote: Annotated[str, Param('逐字原文；数量必须带明确数量/单位，汇率须如1 USD = 7.2 CNY', min_length=1, max_length=2000)]
    currency: Annotated[str, Param('参数 operandsItemCurrency', min_length=3, max_length=3)] | None = None
    from_currency: Annotated[str, Param('参数 operandsItemFrom_Currency', min_length=3, max_length=3)] | None = None
    to_currency: Annotated[str, Param('参数 operandsItemTo_Currency', min_length=3, max_length=3)] | None = None


def prepare(ctx, args):
    """在本次工作进程内准备服务与冻结预览。"""
    from .implementation import Implementation
    return prepare_service(ctx, args, Implementation)


def observe(args, payload):
    """保留业务服务产生的资源和验证观察。"""
    from .implementation import Implementation
    callback = getattr(Implementation, 'observe', None)
    return callback(args, payload) if callback is not None else []


@tool(category='kernel', routes=('web', 'price', 'calculate', '价格'),
      access=Access('read', 'authorized', network_boundary='public', mutates_state=False),
      execution=Foreground(timeout_seconds=30), prepare=prepare, observe=observe,
      availability=Availability(platforms=('win32', 'linux', 'darwin'), dependencies=(), extra=None),
      output=Output(max_chars=300000), history_lookup=False,
      launches_service=False, awaits_input=False,
      completion_field=None, requires_acceptance=False)
def calculate_price(ctx: ToolContext, *,
    operation: Annotated[Literal['sum', 'multiply', 'convert'], Param('操作类型')],
    operands: Annotated[list[Annotated[Operandsitem, Param('参数 operandsItem')]], Param('有来源的计算操作数', min_items=1, max_items=100)],
    decimal_places: Annotated[int, Param('参数 decimal_places', ge=0, le=8)] = 2
) -> dict[str, JsonValue]:
    '用Decimal计算有证据费用合计、数量乘单价或汇率换算；每个操作数绑定已读source_ref和逐字quote，或user当前消息给定值；返回公式、舍入与派生来源引用，用户假设不能称为核实市场报价'
    return execute_service(ctx, {'operation': operation, 'operands': operands, 'decimal_places': decimal_places})


TOOL = calculate_price
