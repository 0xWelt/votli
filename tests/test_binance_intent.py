"""Unsupported intents must stop before REST imports, credentials or even public requests."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.binance import client as api

from tests.fixtures.binance import product, quote
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from tests.fixtures.binance import Exchange

BIN = '--venue binance '
SHORT = 'BTCUSDT --position-side short --margin-mode cross '
SIZED = SHORT + '--unit base --quantity 0.002 '
LIMIT = 'trade place-order --side sell --order-type limit --symbol ' + SIZED + '--price 95000'
MARKET = 'trade place-order --side sell --symbol ' + SIZED + '--order-type market'
PROTECT = 'trade place-algo-order --symbol ' + SIZED
BATCH = (
    'trade place-batch-orders --side sell --symbol '
    + SHORT
    + '--unit base --order 92500 0.002 --order 94000 0.003'
)
LADDER = (
    'trade place-ladder --side sell --symbol '
    + SIZED
    + '--start 90000 --end 91000 --count 2 --tp 85000 --sl 93000'
)
AMEND_ALGO = 'trade amend-algo-order --symbol ' + SIZED + '--algo-id 123 --sl 94000 --sl-type mark'


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    def block(*_a: object, **_k: object) -> None:
        pytest.fail('must not initialize REST for a local request')

    monkeypatch.setattr(api.transport, 'send', block)
    wire.credentials.side_effect = AssertionError('unexpected prompt')
    wire.connect.side_effect = AssertionError('wrong venue')


@pytest.mark.usefixtures('local')
@pytest.mark.parametrize('mode', ['', '--check', '--submit'])
@pytest.mark.parametrize(
    'cmd',
    [
        'trade place-order --side sell --order-type limit --symbol '
        + SIZED
        + '--price 95000 --tp 80000 --sl 100000',
        MARKET + ' --sl 100000',
        MARKET + ' --tp-pct 5 10 --sl-pct 10 --tp-quantities 0.001 0.001 --trigger-type last',
        LIMIT + ' --tp-pct 5',
        LIMIT + ' --tp-quantities 0.002',
        LIMIT + ' --trigger-type mark',
        'trade place-batch-orders --side sell --symbol '
        + SHORT
        + '--unit base --order 92000 1 89000 95000 --order 91000 2 89000 95000',
        BATCH + ' 89000 97000',
        BATCH + ' --order 95000 1' * 4,
        PROTECT + '--tp 87000 --sl 92000',
        'trade cancel-order --symbol BTCUSDT --order-ids 1 2 3 4 5 6 7 8 9 10 11',
        LADDER,
        AMEND_ALGO,
    ],
)
def test_native_only(cmd: str, mode: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BIN + cmd, mode) == 3
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == 'not_sent'
    assert data['supported'] is False
    assert '不支持' in data['warning']
    assert 'order' not in data


@pytest.mark.usefixtures('local')
@pytest.mark.parametrize(
    ('cmd', 'subset'),
    [
        (
            LIMIT,
            {
                'ordType': 'limit',
                'side': 'sell',
                'px': '95000',
                'sz': '0.002',
                'timeInForce': 'GTC',
            },
        ),
        (
            MARKET.replace('short', 'long').replace('sell', 'buy'),
            {'ordType': 'market', 'side': 'buy', 'posSide': 'long'},
        ),
        (
            'trade place-order --side buy --symbol ' + SIZED + '--order-type market',
            {'side': 'buy', 'posSide': 'short'},
        ),
        (
            'trade place-order --side sell --order-type limit --symbol '
            + SIZED.replace('short', 'long')
            + '--price 98300.0100',
            {'side': 'sell', 'px': '98300.01'},
        ),
        ('trade cancel-order --symbol BTCUSDT --order-ids 123', {'ordId': '123'}),
        ('trade cancel-algo-order --symbol BTCUSDT --algo-id 123', {'algoId': '123'}),
        (
            'trade amend-order --symbol BTCUSDT --order-id 222 --price 99910.0 --unit base --quantity 0.005',
            {'ordId': '222', 'newPx': '99910', 'newSz': '0.005'},
        ),
        (
            PROTECT + '--sl 95000 --sl-type mark',
            {'side': 'buy', 'nativeType': 'STOP_MARKET', 'slTriggerPxType': 'mark'},
        ),
        (
            PROTECT + '--tp 85000',
            {'side': 'buy', 'nativeType': 'TAKE_PROFIT_MARKET', 'tpTriggerPxType': 'last'},
        ),
    ],
)
def test_offline(cmd: str, subset: dict[str, str], capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BIN + cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == 'preview'
    assert data['environment'] == 'offline'
    assert data['sizeUnit'] == 'BTC'
    assert not data['productChecked']
    assert subset.items() <= data['order'].items()
    assert 'reduceOnly' not in data['order']
    assert 'attachAlgoOrds' not in data['order']
    if data.get('effect') == 'open':
        assert '无附带' in data['warning']


@pytest.mark.usefixtures('local')
def test_multiple(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BIN + BATCH, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['count'] == 2
    assert data['totalSz'] == '0.005'
    assert len({row['clOrdId'] for row in data['orders']}) == 2
    assert (
        run(BIN + 'trade cancel-order --symbol BTCUSDT --order-ids 1 2 3 4 5 6 7 8 9 10', '') == 0
    )
    assert len(json.loads(capsys.readouterr().out)['orders']) == 10


@pytest.mark.usefixtures('local')
@pytest.mark.parametrize(
    'cmd',
    [
        LIMIT.replace('0.002', '0'),
        MARKET.replace('0.002', '0.0000000000000000001'),
    ],
)
def test_invalid_quantity(cmd: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(BIN + cmd, '--check')
    assert exc.value.code == 2


@pytest.mark.usefixtures('local')
@pytest.mark.parametrize(
    'cmd',
    [
        LIMIT.replace('95000', '1e9'),
        PROTECT + '--sl 0',
        PROTECT + '--sl 1 --tp-type mark',
        PROTECT,
        'trade cancel-order --symbol BTCUSDT --order-ids 1 1',
        'trade amend-order --symbol BTCUSDT --order-id 1',
    ],
)
def test_invalid(cmd: str) -> None:
    assert run(BIN + cmd, '--check') == 1


@pytest.mark.usefixtures('local')
def test_okx_rejects_binance_unit_and_flags() -> None:
    with pytest.raises(SystemExit):
        run(LIMIT.replace('BTCUSDT', 'BTC-USDT-SWAP'), '')


@pytest.mark.parametrize(
    ('cmd', 'field', 'price', 'ok'),
    [
        (MARKET, 'markPrice', '90000', True),
        (MARKET, 'markPrice', '10000', False),
        (PROTECT + '--sl 91000 --sl-type mark', 'markPrice', '90000', True),
        (PROTECT + '--sl 90000 --sl-type mark', 'markPrice', '90000', False),
        (PROTECT + '--tp 89000', 'price', '90000', True),
        (PROTECT + '--sl 89000', 'price', '90000', False),
        (PROTECT.replace('short', 'long') + '--sl 91000', 'price', '90000', False),
        (PROTECT.replace('short', 'long') + '--tp 91000', 'price', '90000', True),
    ],
)
def test_public_reference(
    cmd: str, field: str, price: str, *, ok: bool, exchange: Exchange, wire: Mock
) -> None:
    exchange.respond({'symbols': [product()]}, quote(**{field: price}))
    assert run(BIN + cmd, '--check') == (0 if ok else 1)
    assert exchange.keys == [None, None]
    assert exchange.calls[1][1] == (
        '/fapi/v1/premiumIndex' if field == 'markPrice' else '/fapi/v2/ticker/price'
    )
    wire.credentials.assert_not_called()


def filters(*extra: dict[str, object]) -> list[dict]:
    defaults = product()['filters']
    assert isinstance(defaults, list)
    return [*defaults, *extra]


@pytest.mark.parametrize(
    ('cmd', 'overrides', 'expected'),
    [
        (LIMIT, {}, 0),
        (BATCH, {}, 0),
        (
            'trade amend-order --symbol BTCUSDT --order-id 123 --unit base --quantity 0.005',
            {},
            0,
        ),
        (LIMIT.replace('95000', '95000.01'), {'pricePrecision': 10}, 1),
        (BATCH.replace('0.003', '0.0035'), {'quantityPrecision': 10}, 1),
        (LIMIT.replace('95000', '2000001'), {}, 1),
        (LIMIT.replace('95000', '1000'), {}, 1),
        (LIMIT, {'timeInForce': ['IOC']}, 3),
        (LIMIT, {'orderTypes': ['MARKET']}, 3),
        (LIMIT, {'filters': filters(filters()[0])}, 1),
        (LIMIT, {'filters': filters()[:-1]}, 1),
        (
            LIMIT,
            {
                'filters': filters(
                    {'filterType': 'POSITION_RISK_CONTROL', 'positionControlSide': 'SHORT'}
                )
            },
            3,
        ),
        (
            LIMIT,
            {
                'filters': filters(
                    {'filterType': 'POSITION_RISK_CONTROL', 'positionControlSide': 'LONG'}
                )
            },
            0,
        ),
        (
            'trade place-order --side buy --symbol ' + SIZED + '--order-type market',
            {
                'filters': filters(
                    {'filterType': 'POSITION_RISK_CONTROL', 'positionControlSide': 'BOTH'}
                )
            },
            0,
        ),
        (
            'trade place-order --side buy --symbol ' + SIZED + '--order-type market',
            {'filters': filters()[:2] + filters()[3:]},
            3,
        ),
        (
            'trade place-order --side buy --symbol '
            + SIZED.replace('0.002', '121')
            + '--order-type market',
            {},
            1,
        ),
        ('trade cancel-order --symbol BTCUSDT --order-ids 1 2', {'filters': []}, 0),
        ('trade cancel-algo-order --symbol BTCUSDT --algo-id 1', {'orderTypes': []}, 0),
    ],
)
def test_filters(
    cmd: str, overrides: dict[str, object], expected: int, exchange: Exchange, wire: Mock
) -> None:
    exchange.respond({'symbols': [product('BTCUSDT', **overrides)]})
    assert run(BIN + cmd, '--check') == expected
    assert exchange.keys == [None]
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('side', 'price', 'ok'),
    [
        ('long', '92700', True),
        ('long', '92700.1', False),
        ('short', '87300', True),
        ('short', '87299.9', False),
    ],
)
def test_price_bands(side: str, price: str, *, ok: bool, exchange: Exchange) -> None:
    exchange.respond(
        {
            'symbols': [
                product(
                    filters=filters(
                        {
                            'filterType': 'PERCENT_PRICE',
                            'multiplierUp': '1.03',
                            'multiplierDown': '0.97',
                        }
                    )
                )
            ]
        },
        quote(markPrice='90000'),
    )
    assert run(
        BIN
        + LIMIT.replace('short', side)
        .replace('sell', 'buy' if side == 'long' else 'sell')
        .replace('95000', price),
        '--check',
    ) == (0 if ok else 1)
    assert exchange.keys == [None, None]


@pytest.mark.parametrize('command', [MARKET, LIMIT, BATCH, LIMIT.replace('BTCUSDT', 'OPENAIUSDT')])
def test_unprotected_preview(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BIN + command, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['attachedProtection'] == ['none'] * data['count']
