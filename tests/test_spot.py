"""Product routing, native cash amounts and intercepted requests across five venues."""

import asyncio
import inspect
import json
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import UnsupportedError, create_exchange
from votli.core import models as m
from votli.core.capabilities import OrderFeatures
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.spot import models as spot
from votli.products.spot.base import OPERATIONS, Spot

from tests.fixtures import spot as fx
from tests.fixtures.public import SYMBOLS as SWAPS
from tests.helpers import PERPETUAL_ADAPTERS, SPOT_ADAPTERS, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


@pytest.fixture(params=list(fx.SYMBOLS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    v = request.param
    monkeypatch.setattr(SPOT_ADAPTERS[v], 'new_id', staticmethod(lambda: fx.NATIVE[v]))
    return Wire(monkeypatch, v, fx.ORIGINS[v])


def test_api_surface(api: Wire, wire: Mock) -> None:
    v = api.venue
    spot_ex = create_exchange(v, product='spot')
    assert isinstance(spot_ex, Spot)
    assert isinstance(create_exchange(v), PERPETUAL_ADAPTERS[v])
    assert not isinstance(spot_ex, PERPETUAL_ADAPTERS[v])
    for group, ops in OPERATIONS.items():
        module = getattr(spot_ex, group)
        assert {key for key in dir(module) if not key.startswith('_')} == set(ops)
        for key, model in ops.items():
            assert set(inspect.signature(getattr(module, key)).parameters) == set(
                model.model_fields
            )

    async def preview() -> None:
        async with spot_ex:
            msg = await spot_ex.trade.place_order(
                symbol=fx.SYMBOLS[v],
                price=Decimal(100),
                quantity='0.5',
                side='sell',
                unit='base',
                order_type='limit',
            )
            assert msg.final['product'] == 'spot'
            assert msg.final['quantityUnit'] == 'base'
            with pytest.raises(UnsupportedError):
                await spot_ex.execute(m.GetPositions(symbol=fx.SYMBOLS[v]))
            with pytest.raises(UnsupportedError):
                await spot_ex.execute(m.GetBalance())

    asyncio.run(preview())
    wire.credentials.assert_not_called()
    assert not api.calls


def test_spot_capabilities(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert run(f'--product=spot --venue={v} capabilities', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert info['product'] == 'spot'
    assert 'defaultPositionMode' not in info
    data = info['venues'][v]
    assert data['scope'] == 'cash'
    assert data['marketBuyUnits'] == (['quote'] if v in ('gate', 'bitget') else ['base', 'quote'])
    assert data['marketSellUnits'] == (['base'] if v in ('gate', 'bitget') else ['base', 'quote'])
    assert data['limitUnits'] == ['base']
    assert 'positionModes' not in data
    capabilities = SPOT_ADAPTERS[v].capabilities
    assert isinstance(capabilities, OrderFeatures)
    assert not isinstance(capabilities, DerivativeCapabilities)
    assert {'position_modes', 'funding_history_limit', 'leverage_write_modes'}.isdisjoint(
        type(capabilities).model_fields
    )
    assert capabilities.describe().keys() == capabilities.model_dump().keys() | {
        'scope',
        'unit_required_for_quantity',
    }
    for group, ops in data['commands'].items():
        for verb, op in ops.items():
            model = OPERATIONS[group].get(verb.replace('-', '_'))
            assert op['supported'] == (model in SPOT_ADAPTERS[v].capabilities.operations)
    if not data['commands']['trade']['get-fill-history']['supported']:
        assert run(fx.prefix(v) + 'trade get-fill-history --symbol ' + fx.SYMBOLS[v], '') == 3
    assert not api.calls


def test_public(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    spec = fx.product(v)
    sym = fx.SYMBOLS[v]
    api.reply(spec, fx.catalog(v, fx.SPECS[v], single=False), spec, fx.tick(v), spec, fx.bars(v))
    cmd = fx.prefix(v) + 'market '
    assert run(cmd + 'get-instrument --symbol ' + sym, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['symbol'] == sym
    assert result['product'] == 'spot'
    assert result['base'] == 'BTC'
    assert 'settle' not in result
    assert 'contract_size' not in result
    assert run(cmd + 'get-instruments --base btc --search bt', '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 1
    assert run(cmd + 'get-ticker --symbol ' + sym, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['lastPrice'] == '100'
    assert run(cmd + 'get-candles --interval 1h --limit 1 --symbol ' + sym, '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['quoteUnit'] == 'USDT'
    assert output['baseUnit'] == 'BTC'
    bar = output['data'][0]
    assert (bar['volume'], bar['quoteVolume'], bar['open'], bar['close']) == (
        '3',
        '302',
        '100',
        '101',
    )
    assert not api.queue
    for method, url, headers, _ in api.calls:
        assert method == 'GET'
        assert not any('key' in h.lower() for h in headers)
        assert '/fapi/' not in url
        assert '/futures/' not in url
        assert '/mix/' not in url


def test_account_and_orders(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    api.reply(
        fx.balance(v),
        fx.listing(v, fx.record(v)),
        fx.listing(v, fx.record(v), detail=True),
        fx.fills(v),
    )
    assert run(fx.prefix(v) + 'account get-balance --asset BTC', '') == 0
    out = capsys.readouterr()
    assert 'sensitive' not in out.out + out.err
    assert json.loads(out.out)['data'][0]['asset'].upper() == 'BTC'
    for action in ('get-open-orders', 'get-order --client-id ' + fx.NATIVE[v], 'get-fills'):
        assert run(fx.prefix(v) + f'trade {action} --symbol {fx.SYMBOLS[v]}', '') == 0
        out = capsys.readouterr()
        assert 'sensitive' not in out.out + out.err
        record = json.loads(out.out)['data'][0]
        assert record['ordId'] == '123'
        assert record['quantityUnit'] == 'base'
        if action == 'get-fills':
            if v in ('bybit', 'gate'):
                assert json.loads(out.out)['fundingModeVerified'] is False
            if v == 'gate':
                assert 'account' not in api.params()
            assert record['sz'] == '0.25'
        else:
            assert record['state'] == 'live'
    assert not api.queue
    for method, url, headers, _ in api.calls:
        assert method == 'GET'
        assert any('key' in h.lower() for h in headers)
        assert '/fapi/' not in url
        assert '/futures/' not in url
        assert '/mix/' not in url


def verify_wire(api: Wire, *, cancel: bool = False) -> None:
    v = api.venue
    method, url, _, _ = api.calls[-1]
    path = urlsplit(url).path
    assert sum(i[0] != 'GET' for i in api.calls) == 1
    if v == 'binance':
        assert method == ('DELETE' if cancel else 'POST')
        assert path == '/api/v3/order'
        assert api.params()['symbol'] == ['BTCUSDT']
        assert 'positionSide' not in api.params()
        if not cancel:
            assert api.params()['quantity'] == ['0.5']
            assert api.params()['timeInForce'] == ['GTC']
        return
    if v == 'gate' and cancel:
        assert method == 'DELETE'
        assert path.endswith('/spot/orders/123')
        assert api.params() == {'currency_pair': ['BTC_USDT'], 'account': ['spot']}
        return
    assert method == 'POST'
    data = api.body()
    assert (
        not {
            'positionIdx',
            'posSide',
            'productType',
            'marginCoin',
            'reduceOnly',
            'positionSide',
            'leverage',
        }
        & data.keys()
    )
    if v == 'okx':
        assert path.endswith('/trade/cancel-order' if cancel else '/trade/order')
        assert data['instId'] == 'BTC-USDT'
        if not cancel:
            assert data['tdMode'] == 'cash'
    elif v == 'gate':
        assert path.endswith('/spot/orders')
        assert data['account'] == 'spot'
        assert data['currency_pair'] == 'BTC_USDT'
    elif v == 'bitget':
        assert path.endswith('/spot/trade/cancel-order' if cancel else '/spot/trade/place-order')
        assert data['symbol'] == 'BTCUSDT'
    else:
        assert path.endswith('/v5/order/cancel' if cancel else '/v5/order/create')
        assert data['category'] == 'spot'
        if not cancel:
            assert data['isLeverage'] == 0


@pytest.mark.parametrize('case', ['placed', 'timeout', 'crossed', 'cancel', 'cancel-timeout'])
def test_write(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    cmd = fx.place(v)
    cancel = case.startswith('cancel')
    api.reply(fx.product(v))
    if cancel:
        cmd = fx.prefix(v) + f'trade cancel-order --symbol {fx.SYMBOLS[v]} --order-ids 123'
        api.reply(fx.listing(v, fx.record(v), detail=True))
    unknown = 'timeout' in case or case == 'crossed'
    api.reply(
        TimeoutError()
        if 'timeout' in case
        else fx.ack(v, client='other' if case == 'crossed' else None, cancel=cancel)
    )
    assert run(cmd) == (6 if unknown else 0)
    output = capsys.readouterr()
    assert 'fake-' not in output.out + output.err
    assert 'sensitive' not in output.out
    result = json.loads(output.out)
    assert result['status'] == ('unknown' if unknown else 'accepted')
    assert result['events'][0]['product'] == 'spot'
    assert result['events'][0]['status'] == 'preview'
    assert '--product spot' in result['lookup']
    verify_wire(api, cancel=cancel)
    api.reply(fx.listing(v, fx.record(v), detail=True))
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert not api.queue


@pytest.mark.parametrize(
    'change',
    [
        '--position-side long',
        '--unit contract',
        '--margin-mode cross',
        '--reduce-only',
        '--tp-pct 5',
        '--time-in-force gtc --post-only',
    ],
)
def test_no_derivatives(api: Wire, change: str) -> None:
    with pytest.raises(SystemExit):
        run(fx.place(api.venue) + ' ' + change)
    assert not api.calls


@pytest.mark.parametrize(
    'cmd',
    [
        'account get-positions',
        'trade close-position',
        'trade place-trigger-order',
        'market get-mark-price',
        'account set-leverage',
    ],
)
def test_no_unsupported_operation(api: Wire, cmd: str) -> None:
    assert run(fx.prefix(api.venue) + cmd + ' --symbol ' + fx.SYMBOLS[api.venue]) == 3
    assert not api.calls


def market_cmd(v: str, side: str, unit: str) -> str:
    size = '20' if unit == 'quote' else '0.5'
    return (
        fx.prefix(v)
        + f'trade place-order --symbol {fx.SYMBOLS[v]} --side {side} --order-type market --quantity {size} --unit {unit}'
    )


@pytest.mark.parametrize(
    ('side', 'unit'), [('buy', 'quote'), ('sell', 'base'), ('buy', 'base'), ('sell', 'quote')]
)
def test_market_units(api: Wire, side: str, unit: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    cmd = market_cmd(v, side, unit)
    restricted = v in ('gate', 'bitget')
    if restricted and (unit == 'quote') != (side == 'buy'):
        assert run(cmd) == 3
        assert not api.calls
        return
    assert run(cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert not api.calls
    assert data['quantityUnit'] == unit
    order = data['order']
    size = '20' if unit == 'quote' else '0.5'
    if v == 'okx':
        assert order['tgtCcy'] == unit + '_ccy'
        assert order['sz'] == size
        assert order['banAmend'] is True
    elif v == 'bybit':
        assert order['marketUnit'] == unit + 'Coin'
        assert order['qty'] == size
    elif v == 'binance':
        assert order['quoteOrderQty' if unit == 'quote' else 'quantity'] == size
        assert ('quantity' in order) != ('quoteOrderQty' in order)
    elif v == 'gate':
        assert order['amount'] == size
        assert order['time_in_force'] == 'ioc'
    else:
        assert order['size'] == size
        assert 'force' not in order
    api.reply(fx.product(v))
    assert run(cmd, '--check') == 0
    assert len(api.calls) == 1
    assert api.calls[0][0] == 'GET'


@pytest.mark.parametrize('policy', ['gtc', 'ioc', 'fok', 'post-only'])
def test_limit_policy(api: Wire, policy: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    option = ' --post-only' if policy == 'post-only' else ' --time-in-force ' + policy
    assert run(fx.place(v) + option, '') == 0
    order = json.loads(capsys.readouterr().out)['order']
    maker = policy == 'post-only'
    if v == 'okx':
        assert order['ordType'] == (
            'post_only' if maker else 'limit' if policy == 'gtc' else policy
        )
    elif v == 'binance':
        assert order['type'] == ('LIMIT_MAKER' if maker else 'LIMIT')
        assert order.get('timeInForce') == (None if maker else policy.upper())
    elif v == 'bitget':
        assert order['force'] == ('post_only' if maker else policy)
    elif v == 'bybit':
        assert order['timeInForce'] == ('PostOnly' if maker else policy.upper())
    else:
        assert order['time_in_force'] == ('poc' if maker else policy)
    assert not api.calls


@pytest.mark.parametrize('change', ['price 100.001', 'quantity 0.0001'])
def test_off_grid_stops_before_login(api: Wire, change: str, wire: Mock) -> None:
    v = api.venue
    api.reply(fx.product(v))
    cmd = fx.place(v).replace('price 100' if change.startswith('price') else 'quantity 0.5', change)
    assert run(cmd) == 1
    assert len(api.calls) == 1
    assert api.calls[0][0] == 'GET'
    wire.credentials.assert_not_called()


def test_invalid_scope(api: Wire) -> None:
    v = api.venue
    for cmd in (
        fx.place(v).replace('--unit base', ''),
        fx.prefix(v) + 'logout',
        fx.prefix(v) + '--product spot capabilities',
        fx.place(v) + ' --product usdt_perpetual',
        fx.place(v).replace('spot', 'futures'),
        fx.place(v).replace('100', '-10'),
    ):
        with pytest.raises(SystemExit, match='2'):
            run(cmd, '')
    assert run(fx.place(v).replace('base', 'quote')) == 3
    limit = SPOT_ADAPTERS[v].capabilities.cancel_limit
    assert limit is not None
    over_limit = ' '.join(str(k + 1) for k in range(limit + 1))
    assert (
        run(fx.prefix(v) + f'trade cancel-order --symbol {fx.SYMBOLS[v]} --order-ids {over_limit}')
        == 3
    )
    assert not api.calls


def test_foreign_order_not_canceled(api: Wire) -> None:
    v = api.venue
    api.login()
    other = fx.record(v) | {'instId': 'WRONG', 'symbol': 'WRONG', 'currency_pair': 'WRONG'}
    api.reply(fx.product(v), fx.listing(v, other, detail=True))
    assert run(fx.prefix(v) + f'trade cancel-order --symbol {fx.SYMBOLS[v]} --order-ids 123') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_catalog_identity(api: Wire) -> None:
    v = api.venue
    bad = fx.SPECS[v] | {
        'base': 'OTHER',
        'baseCoin': 'OTHER',
        'baseCcy': 'OTHER',
        'baseAsset': 'OTHER',
    }
    api.reply(fx.catalog(v, bad), fx.catalog(v, fx.SPECS[v], fx.SPECS[v], single=False))
    assert run(fx.place(v), '--check') == 1
    assert run(fx.prefix(v) + 'market get-instruments', '') == 1
    assert all(c[0] == 'GET' for c in api.calls)
    assert not api.queue


def test_bitget_mixed_case(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'bitget', fx.ORIGINS['bitget'])
    pair = fx.SPECS['bitget'] | {'symbol': 'RDEMOUSDT', 'baseCoin': 'rDEMO'}
    api.reply(fx.catalog('bitget', pair))
    assert run(fx.prefix('bitget') + 'market get-instruments --base rdemo', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['base'] == 'rDEMO'


def test_python_product_isolation(api: Wire) -> None:
    v = api.venue

    async def preview() -> None:
        async with create_exchange(v, product='spot') as cash, create_exchange(v) as swap:
            assert isinstance(cash, Spot)
            api.reply(fx.product(v))
            config = await cash.market.get_instrument(fx.SYMBOLS[v])
            assert config.product == 'spot'
            with pytest.raises(UnsupportedError):
                await swap.execute(
                    spot.PlaceOrder(
                        symbol=SWAPS[v],
                        order_type='market',
                        side='buy',
                        quantity='20',
                        unit='quote',
                    )
                )

    asyncio.run(preview())
    assert len(api.calls) == 1


def verify_signature(api: Wire) -> None:
    import base64
    import hashlib
    import hmac

    method, url, headers, body = api.calls[-1]
    parts = urlsplit(url)
    if api.venue == 'binance':
        data, sign = parts.query.split('&signature=')
        assert headers['X-MBX-APIKEY'] == 'fake-key'
        assert hmac.digest(b'fake-secret', data.encode(), 'sha256').hex() == sign
    elif api.venue == 'gate':
        assert 'X-Gate-Size-Decimal' not in headers
        message = '\n'.join(
            [
                method,
                parts.path,
                parts.query,
                hashlib.sha512(body).hexdigest(),
                headers['Timestamp'],
            ]
        )
        assert headers['SIGN'] == hmac.digest(b'fake-secret', message.encode(), 'sha512').hex()
    elif api.venue == 'bybit':
        signed = (headers['X-BAPI-TIMESTAMP'] + 'fake-key5000').encode() + body
        assert headers['X-BAPI-SIGN'] == hmac.digest(b'fake-secret', signed, 'sha256').hex()
    else:
        head = 'OK-ACCESS-' if api.venue == 'okx' else 'ACCESS-'
        signed = (headers[head + 'TIMESTAMP'] + method + parts.path).encode() + body
        assert (
            headers[head + 'SIGN']
            == base64.b64encode(hmac.digest(b'fake-secret', signed, 'sha256')).decode()
        )


def test_market_write(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    if v == 'gate':
        ack = fx.record(v) | {
            'amount': '20',
            'type': 'market',
            'time_in_force': 'ioc',
            'price': '0',
        }
    elif v == 'binance':
        ack = fx.record(v) | {
            'origQuoteOrderQty': '20',
            'type': 'MARKET',
            'price': '0',
            'origQty': '0',
        }
    else:
        ack = fx.ack(v)
    api.login()
    api.reply(fx.product(v), ack)
    assert run(market_cmd(v, 'buy', 'quote')) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'accepted'
    assert result['quantityUnit'] == 'quote'
    order = result['events'][0]['order']
    if v == 'binance':
        params = api.params()
        assert 'quantity' not in params
        assert params['quoteOrderQty'] == ['20']
        params.pop('timestamp')
        params.pop('signature')
        assert params == {k: [v] for k, v in order.items()}
    else:
        assert api.body() == order
    verify_signature(api)
    assert [c[0] for c in api.calls] == ['GET', 'POST']


@pytest.mark.parametrize('case', ['blank', 'mixed'])
def test_cancel_response(api: Wire, case: str) -> None:
    v = api.venue
    api.login()
    other: dict[str, object] = {
        'orderId': '124',
        'ordId': '124',
        'id': '124',
        'symbol': 'OTHER',
        'currency_pair': 'OTHER',
        'instId': 'OTHER',
    }
    api.reply(
        fx.product(v),
        fx.listing(v, fx.record(v), detail=True),
        {} if case == 'blank' else fx.listing(v, other, detail=True),
    )
    assert run(fx.prefix(v) + f'trade cancel-order --symbol {fx.SYMBOLS[v]} --order-ids 123') == 6
    verify_wire(api, cancel=True)


def test_no_credentials_during_previews(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object) -> None:
        pytest.fail('Credential access in a public check')

    v = api.venue
    monkeypatch.setattr(SPOT_ADAPTERS[v], 'authorize', forbidden)
    api.reply(fx.product(v))
    assert run(fx.place(v), '--check') == 0
    assert run(fx.place(v), '') == 0
    assert not api.queue
    assert len(api.calls) == 1


def test_quote_order_base_fill(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    values = {
        'okx': {'tgtCcy': 'quote_ccy', 'ordType': 'market', 'sz': '20', 'accFillSz': '0.2'},
        'binance': {
            'type': 'MARKET',
            'origQuoteOrderQty': '20',
            'origQty': '0.2',
            'executedQty': '0.2',
        },
        'gate': {'type': 'market', 'amount': '20', 'filled_amount': '0.2'},
        'bitget': {'orderType': 'market', 'size': '20', 'baseVolume': '0.2'},
        'bybit': {
            'orderType': 'Market',
            'qty': '20',
            'marketUnit': 'quoteCoin',
            'cumExecQty': '0.2',
        },
    }
    api.reply(fx.listing(v, fx.record(v) | values[v], detail=True))
    assert run(fx.prefix(v) + f'trade get-order --symbol {fx.SYMBOLS[v]} --order-id 123', '') == 0
    order = json.loads(capsys.readouterr().out)['data'][0]
    assert (order['quantityUnit'], order['sz']) == ('quote', '20')
    assert (order['fillUnit'], order['accFillSz']) == ('base', '0.2')


def test_missing_id(api: Wire) -> None:
    v = api.venue
    api.login()
    item = fx.record(v)
    for field in ('ordId', 'orderId', 'id'):
        item.pop(field, None)
    api.reply(fx.listing(v, item))
    assert run(fx.prefix(v) + f'trade get-open-orders --symbol {fx.SYMBOLS[v]}', '') == 1
    assert not api.queue
