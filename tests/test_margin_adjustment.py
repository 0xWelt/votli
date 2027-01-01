import json

import pytest

from tests.fixtures import bybit as by
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run


def command(v: str, one_way: bool = False, direction: str = 'add') -> str:
    flag = ' --position-mode one-way' if one_way else ''
    return f'--venue {v} account adjust-isolated-margin --symbol {SYMBOLS[v]} --position-side short --direction {direction} --amount 1.25{flag}'


def snapshots(v: str, one_way: bool, balance: str, scope: str = 'isolated') -> list[object]:
    sym = SYMBOLS[v]
    if v == 'okx':
        return [
            {'code': '0', 'data': [{'posMode': 'net_mode' if one_way else 'long_short_mode'}]},
            {
                'code': '0',
                'data': [
                    {
                        'instId': sym,
                        'mgnMode': scope,
                        'posSide': 'net' if one_way else 'short',
                        'pos': '-1' if one_way else '1',
                        'margin': balance,
                    }
                ],
            },
        ]
    if v == 'binance':
        return [
            {'dualSidePosition': not one_way},
            [{'symbol': sym, 'marginType': scope.upper()}],
            [
                {
                    'symbol': sym,
                    'marginAsset': 'USDT',
                    'positionAmt': '-1',
                    'positionSide': 'BOTH' if one_way else 'SHORT',
                    'isolatedWallet': balance,
                }
            ],
        ]
    if v == 'gate':
        pos = {
            'contract': sym,
            'pos_margin_mode': scope,
            'mode': 'single' if one_way else 'dual_short',
            'size': '-1',
            'margin': balance,
            'leverage': '3',
        }
        return [
            {'position_mode': 'single' if one_way else 'dual', 'currency': 'USDT'},
            pos if one_way else [pos],
        ]
    if v == 'bybit':
        return [
            by.reply(
                {'marginMode': 'ISOLATED_MARGIN' if scope == 'isolated' else 'REGULAR_MARGIN'}
            ),
            by.page(by.POSITION | {'positionIM': balance, 'positionIdx': 0 if one_way else 2}),
        ]
    return [
        {
            'code': '00000',
            'data': [
                {
                    'symbol': sym,
                    'marginCoin': 'USDT',
                    'posMode': 'one_way_mode' if one_way else 'hedge_mode',
                    'holdSide': 'short',
                    'marginMode': scope,
                    'total': '1',
                    'marginSize': balance,
                }
            ],
        }
    ]


def ack(v: str, one_way: bool, direction: str) -> object:
    sym = SYMBOLS[v]
    return {
        'okx': {
            'code': '0',
            'data': [
                {
                    'instId': sym,
                    'amt': '1.25',
                    'type': direction,
                    'posSide': 'net' if one_way else 'short',
                }
            ],
        },
        'binance': {'code': 200, 'type': 1 if direction == 'add' else 2, 'amount': 1.25},
        'gate': {'contract': sym, 'mode': 'single'}
        if one_way
        else [{'contract': sym, 'mode': 'dual_short'}],
        'bitget': {'code': '00000', 'data': ''},
        'bybit': by.reply({'symbol': sym, 'positionIdx': 0 if one_way else 2}),
    }[v]


@pytest.mark.parametrize('v', list(SYMBOLS))
@pytest.mark.parametrize('one_way', [False, True])
@pytest.mark.parametrize('direction', ['add', 'reduce'])
def test_signed_adjustment(
    v: str,
    one_way: bool,
    direction: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = public(monkeypatch, v)
    cmd = command(v, one_way, direction)
    assert run(cmd, '') == 0
    assert not api.calls
    assert json.loads(capsys.readouterr().out)['currency'] == 'USDT'
    api.login()
    after = '11.25' if direction == 'add' else '8.75'
    api.reply(
        *snapshots(v, one_way, '10'), ack(v, one_way, direction), *snapshots(v, one_way, after)
    )
    assert run(cmd) == 0
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert not api.queue
    assert 'fake-' not in out.out + out.err
    assert result['verified']
    assert result['current']['margin'] == after
    assert result['status'] == 'accepted'
    assert 'get-positions' in result['lookup']
    writes = [i for i, r in enumerate(api.calls) if r[0] == 'POST']
    assert len(writes) == 1
    idx = writes[0]
    delta = '1.25' if direction == 'add' else '-1.25'
    url = api.calls[idx][1]
    if v == 'okx':
        assert url.endswith('/account/position/margin-balance')
        assert api.body(idx) == {
            'instId': SYMBOLS[v],
            'amt': '1.25',
            'type': direction,
            'posSide': 'net' if one_way else 'short',
        }
    if v == 'binance':
        assert '/fapi/v1/positionMargin?' in url
        assert api.params(idx)['type'] == ['1' if direction == 'add' else '2']
        assert api.params(idx)['positionSide'] == ['BOTH' if one_way else 'SHORT']
        assert api.params(idx)['amount'] == ['1.25']
    if v == 'bybit':
        assert url.endswith('/position/add-margin')
        assert api.body(idx)['margin'] == delta
        assert api.body(idx)['positionIdx'] == (0 if one_way else 2)
    if v == 'gate':
        assert ('/dual_comp/' in url) is not one_way
        assert api.params(idx) == {'change': [delta]} | (
            {} if one_way else {'dual_side': ['dual_short']}
        )
    if v == 'bitget':
        assert url.endswith('/account/set-margin')
        assert api.body(idx)['amount'] == delta
        assert api.body(idx)['holdSide'] == 'short'


@pytest.mark.parametrize('v', list(SYMBOLS))
@pytest.mark.parametrize('case', ['timeout', 'mismatch', 'cross', 'too_large', 'wrong_side'])
def test_guard(
    v: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, v)
    api.login()
    account = snapshots(
        v, True, '1' if case == 'too_large' else '10', 'cross' if case == 'cross' else 'isolated'
    )
    api.reply(*account)
    if case == 'timeout':
        api.reply(TimeoutError())
    if case == 'mismatch':
        api.reply(ack(v, True, 'reduce'), *snapshots(v, True, '7.1'))
    cmd = command(v, True, 'reduce')
    sent = case in ('timeout', 'mismatch')
    code = run(
        cmd.replace('--position-side short', '--position-side long')
        if case == 'wrong_side'
        else cmd
    )
    assert code == (6 if sent else 1)
    assert sum(i[0] == 'POST' for i in api.calls) == int(sent)
    if sent:
        assert json.loads(capsys.readouterr().out)['status'] == 'unknown'


def test_precision(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    assert run(command('bybit').replace('1.25', '0.00001'), '') != 0
    assert not api.calls
