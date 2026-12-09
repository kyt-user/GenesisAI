"""工程文本中的标识符、路径与代码不得被识别为价格声明。"""
import pytest

from genesisai.agent.recovery import RecoveryMixin
from genesisai.shared.prices import mask_noise, price_claims, verify_operand

# 真实会话中出现过的工程类回答，曾被价格门禁误拦。
ENGINEERING_ANSWER = (
    '今天新增待办 4 个：todo/2026-12-08-scheduled-tasks.md、'
    'todo/2026-12-08-local-runtime-and-interfaces.md、'
    'todo/2026-12-08-browser-extension.md；扩展 ID 为 '
    'odlomjlbamekndcpllcnffbgeohgkmjh，版本 1.26.1021.11019。'
    '命中的实现文件是 src/genesisai/agent/recovery.py 第 508 行。'
)


@pytest.mark.parametrize('text', [
    ENGINEERING_ANSWER,
    '同时修改 docs/README.md、todo/README.md、todo/2026-11-09-next-stage-goals.md 三个入口。',
    '版本提交 d357cc40a5e42f10d6d7c7209abf7b068f27dece772bbfe52d6f28b3c7a91f9b。',
    '代码块示例：\n```python\namount = "USD 12.50"\n```\n以上仅为示例。',
    '合计条数：3 改 + 6 新增，测试 30 项通过。',
])
def test_engineering_text_is_not_price_claim(text):
    """工程类文本不产生价格声明。"""
    assert price_claims(text) == set()
    assert RecoveryMixin._price_claims(text) == set()


def test_mask_noise_keeps_offsets():
    """遮蔽后文本长度不变，便于按原文偏移回看上下文。"""
    text = '版本 1.26.1021.11019 位于 src/x.py'
    assert len(mask_noise(text)) == len(text)


@pytest.mark.parametrize('text,expected', [
    ('售价 USD 12.50。', {('USD', '12.5')}),
    ('价格 4999 元', {('CNY', '4999')}),
    ('费用合计 CNY 4,999.00', {('CNY', '4999')}),
    ('9 USD 和人民币10元', {('USD', '9'), ('CNY', '10')}),
])
def test_real_prices_survive_masking(text, expected):
    """真实报价形态仍能被抽取。"""
    assert price_claims(text) == expected


def test_recovery_accepts_engineering_answer():
    """工程类回答不进入价格修复流程。"""
    assert RecoveryMixin()._unsupported_price_claims(ENGINEERING_ANSWER) == []


@pytest.mark.parametrize('text', [
    'UID-03 元素检查',
    '新增 3 元素',
    'UID-03 元素检查与 UID-04 元素检查',
    '示例：\n```python\namount = "USD 12.50"\n```\n以上仅为示例。',
])
def test_numbering_and_word_units_are_not_prices(text):
    """工程编号与"元素"等普通词不得被当成金额单位。"""
    assert price_claims(text) == set()
    assert RecoveryMixin()._unsupported_price_claims(text) == []


@pytest.mark.parametrize('text,expected', [
    ('价格4999元', {('CNY', '4999')}),
    ('10元起', {('CNY', '10')}),
    ('每月10元', {('CNY', '10')}),
    ('价格为 `10元`。', {('CNY', '10')}),
    ('优惠价 **10元**。', {('CNY', '10')}),
    ('价格为 `USD 999`。', {('USD', '999')}),
    ('[官网](https://example.com)，售价USD 999。', {('USD', '999')}),
])
def test_common_price_layouts_are_detected(text, expected):
    """反引号与链接排版属于常见报价格式，必须参与识别。"""
    assert price_claims(text) == expected


def test_markdown_link_price_is_unsupported_without_source():
    """链接后的报价仍需来源支持，不能因排版被放过。"""
    assert RecoveryMixin()._unsupported_price_claims('[官网](https://example.com)，售价USD 999。')


def test_verify_operand_accepts_backtick_quote():
    """带排版的证据文本仍可作为计算操作数。"""
    item = {'type': 'money', 'currency': 'USD', 'value': '999', 'quote': '官方售价 `USD 999`'}
    assert str(verify_operand(item)) == '999'
