"""Help follows the selected adapter without touching a live account."""

import pytest

from tests.helpers import run


def help_text(capsys: pytest.CaptureFixture[str], command: str) -> str:
    with pytest.raises(SystemExit) as result:
        run(command + ' --help', '')
    assert result.value.code == 0
    return ' '.join(capsys.readouterr().out.split())


@pytest.mark.parametrize(
    ('command', 'expected'),
    [
        (
            '--venue okx trade place-batch-orders',
            ('--unit <contract>', '每批 2 至 20 笔', 'REST 提交', '--wait 仅限 auto'),
        ),
        ('--venue bybit trade place-batch-algo-orders', ('--unit <base>', '每批 2 至 10 笔')),
        (
            '--venue gate --product spot trade amend-batch-orders',
            ('每批 2 至 5 笔', 'ID PRICE TOTAL'),
        ),
        ('--venue binance --product spot trade cancel-order', ('仅支持单笔撤单',)),
        ('--venue htx trade place-batch-orders', ('至少 2 笔，上限未公布',)),
        ('--venue kalshi --product prediction trade place-batch-orders', ('上限由账户决定',)),
        (
            '--venue polymarket --product prediction trade place-batch-orders',
            ('每批 2 至 15 笔', '限价单 share，市价买入 quote，市价卖出 share'),
        ),
        (
            '--venue bitget --product spot trade place-order',
            ('限价单 base，市价买入 quote，市价卖出 base',),
        ),
        ('--venue binance market get-candles', ('1m|3m|5m', '最多 1500 条')),
    ],
)
def test_command_limits(
    command: str, expected: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    help_output = help_text(capsys, command)
    assert '--transport auto|rest。' in help_output
    for value in expected:
        assert value in help_output


def test_book_transport_depths(capsys: pytest.CaptureFixture[str]) -> None:
    snapshot = help_text(capsys, '--venue gate market get-order-book')
    assert '--transport auto|rest|ws' in snapshot
    assert '1500 ms' in snapshot
    assert '仅限 50 档' in snapshot
    assert 'REST 每侧最多 100 档' in snapshot
    assert '400' not in snapshot
    stream = help_text(capsys, '--venue gate market watch-order-book')
    assert '--transport auto|ws' in stream
    assert '--limit <50|400>' in stream
    assert 'REST' not in stream
    other = help_text(capsys, '--venue binance market get-order-book')
    assert 'REST 每侧可选 5|10|20|50|100|500|1000 档' in other
    assert '仅限 5|10|20 档' in other
