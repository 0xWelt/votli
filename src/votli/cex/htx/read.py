"""USDT-M V5 signed reads. Keep native IDs, position side and margin mode."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.common import number
from votli.cex.fees import rate, rates, schedule
from votli.cex.htx.client import Client, envelope
from votli.cex.htx.market import DELIVERY_TYPES
from votli.cex.rest import decimal_string, fields, one, recent_limit, row, rows, text
from votli.cex.runtime import UnsupportedError, order_id
from votli.cex.settings import Settings, margin, mode, order_margin, state


if TYPE_CHECKING:
    from votli.cex.common import Row

ORDER = 'contract_code contract_type order_id client_order_id side position_side margin_mode volume trade_volume type state price time_in_force trade_avg_price reduce_only tp_trigger_price sl_trigger_price tp_type sl_type tp_order_price sl_order_price tp_trigger_price_type sl_trigger_price_type created_time updated_time'
POSITION = 'contract_code position_side direction margin_mode volume available lever_rate contract_type margin_currency open_avg_price liquidation_price profit_unreal mark_price updated_time'
FILL = 'contract_code trade_id order_id client_order_id side position_side margin_mode trade_price trade_volume trade_fee fee_currency profit created_time role'
ALGO = (
    ORDER
    + ' algo_id algo_client_order_id trigger_price trigger_price_type callback_rate activation_price active_price order_price_type actual_volume actual_price actual_time relation_order_id'
)


async def permissions() -> Row:
    # This is a key-wide read on the account API, never a futures eligibility check.
    api = Client(spot=True)
    item = one(rows(await api.get('/v2/user/api-key', accessKey=api.key)))
    if item.get('accessKey') != api.key or item.get('status') not in ('normal', 'expired'):
        raise ValueError('Unexpected HTX key status')
    active = item['status'] == 'normal'
    flags = {name.strip() for name in text(item.get('permission')).split(',')}
    return {
        'authenticated': True,
        'scope': 'api_key',
        'active': active,
        'canRead': active and 'readOnly' in flags,
        'canTrade': active and 'trade' in flags,
        'productEligibilityVerified': False,
    }


async def linear_read(route: str, symbol: str, **params: object) -> object:
    business = 'futures' if '-USDT-' in symbol else 'swap'
    status, reply = await Client().request(
        '/linear-swap-api/v1/swap_' + route,
        {'contract_code': symbol, 'business_type': business, **params},
    )
    return envelope(status, reply, v5=False).get('data')


def linear_item(items: object, symbol: str) -> Row:
    item = one(rows(items))
    dated = '-USDT-' in symbol
    pair = symbol.rsplit('-', 1)[0] if dated else symbol
    if (
        item.get('contract_code') != symbol
        or item.get('pair', pair) != pair
        or item.get('symbol') != pair.removesuffix('-USDT')
        or item.get('business_type') != ('futures' if dated else 'swap')
        or item.get('contract_type') not in (DELIVERY_TYPES if dated else ('swap',))
    ):
        raise ValueError('Unexpected HTX linear fee or limit contract')
    return item


PRICE_TYPES = (
    'limit',
    'fok',
    'ioc',
    *(
        kind + suffix
        for kind in ('opponent', 'lightning', 'optimal_5', 'optimal_10', 'optimal_20')
        for suffix in ('', '_ioc', '_fok')
    ),
)


async def max_size(req: m.GetMaxOrderSize) -> Row:
    kind = text(req.order_price_type)
    data = row(await linear_read('order_limit', req.symbol, order_price_type=kind))
    if data.get('order_price_type') != kind:
        raise ValueError('Unexpected HTX order price type')
    item = linear_item(data.get('list'), req.symbol)
    return {
        'scope': 'single_order',
        'orderPriceType': kind,
        'maxOpen': format(number(decimal_string(item.get('open_limit'))), 'f'),
        'maxClose': format(number(decimal_string(item.get('close_limit'))), 'f'),
        'remainingCapacityVerified': False,
        'warning': 'Native ceilings per order. Verify available funds and position limits separately.',
    }


async def fees(symbol: str, *, spot: bool) -> Row:
    if spot:
        raise ValueError('Expected a linear contract')
    item = linear_item(await linear_read('fee', symbol), symbol)
    if item.get('fee_asset') != 'USDT':
        raise ValueError('Unexpected HTX fee currency')
    detail = {'feeAsset': 'USDT'}
    if item.get('rpi_fee_rate') not in ('', None):
        detail['rpiFeeRate'] = rate(item['rpi_fee_rate'])
    if '-USDT-' in symbol:
        detail['deliveryFeeRate'] = rate(item.get('delivery_fee'))
    return schedule(
        symbol,
        [
            rates(item.get(k + '_maker_fee'), item.get(k + '_taker_fee')) | {'effect': k}
            for k in ('open', 'close')
        ],
        **detail,
    )


def client_id(value: str) -> str:
    if int(order_id(value)) > 9223372036854775807:
        raise ValueError('HTX client ID out of range')
    return value


async def active_mode(api: Client) -> str:
    data = row(await api.get('/v5/position/mode'))
    return mode(data.get('position_mode'), 'dual_side', 'single_side')


async def scoped(api: Client, path: str, symbol: str, **params: object) -> list[Row]:
    items = rows(await api.get('/v5/' + path, contract_code=symbol, **params))
    allowed = DELIVERY_TYPES if '-USDT-' in symbol else ('swap',)
    if any(
        i.get('contract_code') != symbol
        or ('contract_type' in i and i['contract_type'] not in allowed)
        for i in items
    ):
        raise ValueError('Unexpected HTX contract')
    return items


class NativeSettings(Settings):
    position_product = 'USDT-M'

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await active_mode(Client())}

    async def margin_info(self, symbol: str) -> Row:
        items = await scoped(Client(), 'trade/position/opens', symbol)
        return order_margin(
            {margin(i.get('margin_mode')) for i in items if number(decimal_string(i.get('volume')))}
        )

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        api = Client()
        selected = await active_mode(api)
        items = await scoped(api, 'position/lever', symbol, margin_mode=margin_mode)

        def side(which: str) -> object:
            key = 'both' if selected == 'one-way' else which
            return one(
                [
                    i
                    for i in items
                    if i.get('margin_mode') == margin_mode and i.get('position_side') == key
                ]
            ).get('lever_rate')

        return state(selected, margin_mode, side('long'), side('short'))


async def detail(api: Client, symbol: str, oid: str | None, client: str | None = None) -> Row:
    params = {'order_id': oid} if oid else {'client_order_id': client}
    item = row(await api.get('/v5/trade/order', contract_code=symbol, **params))
    if (
        item.get('contract_code') != symbol
        or (oid and str(item.get('order_id')) != oid)
        or (client and str(item.get('client_order_id')) != client)
    ):
        raise ValueError('Mismatched HTX order')
    return item


def kind(req: m.GetAlgoOrder | m.CancelAlgoOrder) -> str:
    if req.trigger:
        return 'trigger'
    return 'trailing_stop' if req.trailing else text(req.algo_type)


async def strategy(api: Client, req: m.GetAlgoOrder | m.CancelAlgoOrder) -> Row:
    family = kind(req)
    if isinstance(req, m.GetAlgoOrder) and req.algo_client_id:
        by = {'algo_client_order_id': req.algo_client_id}
    else:
        by = {'algo_id': text(req.algo_id)}
    response = await api.get('/v5/algo/order', type=family, **by)
    item = one(rows(response)) if isinstance(response, list) else row(response)
    if (
        item.get('contract_code') != req.symbol
        or item.get('contract_type', 'swap') != 'swap'
        or item.get('type') != family
        or item.get('state') not in ('active', 'cancelled', 'effective', 'failed')
        or any(str(item.get(k)) != v for k, v in by.items())
    ):
        raise ValueError('Mismatched HTX strategy')
    return fields(item, ALGO) | {'algoId': order_id(str(item.get('algo_id')))}


async def stops(api: Client, req: m.GetOpenAlgoOrders) -> Row:
    limit = recent_limit(req.limit, 100)
    kinds = (
        ['trailing_stop'] if req.trailing else ['trigger'] if req.trigger else ['tp', 'sl', 'tpsl']
    )
    result = []
    for kind in kinds:
        data = await scoped(api, 'algo/order/opens', req.symbol, type=kind, limit=limit)
        if len(data) > limit or any(i.get('type') != kind for i in data):
            raise ValueError('HTX algo scope mismatch')
        result.extend(fields(i, ALGO) for i in data)
    return {'scope': kinds, 'data': result[:limit], 'possiblyTruncated': len(result) >= limit}


async def query(api: Client, req: m.ReadRequest) -> Row:
    if isinstance(req, m.GetBalance):
        data = row(await api.get('/v5/account/balance'))
        return {
            'data': [
                fields(
                    i,
                    'currency equity available isolated_available profit_unreal initial_margin maintenance_margin',
                )
                for i in rows(data.get('details'))
            ]
        }
    if isinstance(req, m.GetPositions):
        return {
            'data': [
                fields(i, POSITION) for i in await scoped(api, 'trade/position/opens', req.symbol)
            ]
        }
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if isinstance(req, m.GetOpenAlgoOrders):
        return await stops(api, req)
    if isinstance(req, m.GetAlgoOrder):
        return {'data': [await strategy(api, req)], 'scope': kind(req)}
    if not isinstance(req, (m.GetOpenOrders, m.GetFills)):
        raise UnsupportedError(req.operation)
    limit = recent_limit(req.limit, 100)
    fills = isinstance(req, m.GetFills)
    items = await scoped(
        api, 'trade/order/details' if fills else 'trade/order/opens', req.symbol, limit=limit
    )
    if len(items) > limit:
        raise ValueError('Unexpected HTX page size')
    return {
        'data': [fields(i, FILL if fills else ORDER) for i in items],
        'possiblyTruncated': len(items) == limit,
    }
