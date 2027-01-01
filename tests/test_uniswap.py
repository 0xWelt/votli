"""Intercept every keyed request, including route discovery."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


PREFIX = '--venue uniswap --product swap '
WALLET = '0x' + '1' * 40
TOKEN = '0x' + '2' * 40
OUTPUT = '0x' + '3' * 40
NEXT = '0x' + '4' * 40
NATIVE = '0x' + '0' * 40
URL = 'https://trade-api.gateway.uniswap.org/v1/'
TERMS = f' --swapper {WALLET} --token-in {TOKEN} --token-out {OUTPUT} --chain-id 1 --amount 1201000000000000000 --slippage 0.25 --trade-type exact-input'
QUOTE = PREFIX + 'market get-quote' + TERMS
INPUT = {'amount': '1201000000000000000', 'token': TOKEN}
OUT = {
    'amount': '2000000000000000000',
    'token': OUTPUT,
    'recipient': WALLET,
    'minimumAmount': '1995000000000000000',
}
POOL = {
    'type': 'v3-pool',
    'tokenIn': {'address': TOKEN, 'chainId': 1},
    'tokenOut': {'address': OUTPUT, 'chainId': 1},
    'fee': '500',
}
DATA: Row = {
    'chainId': 1,
    'swapper': WALLET,
    'input': INPUT,
    'output': OUT,
    'route': [[POOL]],
    'quoteId': 'native-q',
    'tradeType': 'EXACT_INPUT',
    'slippage': 0.25,
}
NATIVE_QUOTE = {'requestId': 'req1', 'routing': 'CLASSIC', 'quote': DATA, 'permitData': None}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'uniswap', 'trade-api.gateway.uniswap.org')
    api.login()
    return api


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_discovery(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run('--venue uniswap capabilities', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'swap'
    assert not result['venues']['uniswap']['broadcast']
    assert not api.calls
    api.reply(
        {
            'requestId': 'req1',
            'chains': [
                {
                    'chainId': 1,
                    'chainName': 'Ethereum',
                    'actions': ['SWAP'],
                    'protocols': ['V2', 'V3', 'V4', 'UniswapX'],
                },
                {'chainId': 501000101},
            ],
        },
        {
            'requestId': 'req2',
            'tokens': [{'address': TOKEN, 'symbol': 'TOK', 'chainId': 1, 'decimals': 18}],
        },
    )
    assert run(PREFIX + 'market get-supported-chains', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'chainId': 1, 'chainName': 'Ethereum', 'protocols': ['V2', 'V3', 'V4']}
    ]
    assert run(PREFIX + 'market get-tokens --chain-id 1', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['decimals'] == 18
    assert api.params()['chainId'] == ['1']


def test_exact_quote(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    raw = json.dumps(NATIVE_QUOTE).replace(
        '"fee": "500"', '"fee": "500", "priceImpact": 0.123456789012345678901'
    )
    api.reply(transport.Response(200, raw.encode()))
    assert run(QUOTE, '') == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert not result['submitted']
    assert result['routes'] == [['v3-pool']]
    assert result['recipient'] == WALLET
    assert result['amountIn'] == INPUT['amount']
    assert result['minimumAmount'] == OUT['minimumAmount']
    assert '0.123456789012345678901' in result['quoteJson']
    method, url, headers, body = api.calls[0]
    assert url == URL + 'quote'
    assert method == 'POST'
    assert headers['x-api-key'] == 'fake-key'
    assert 'fake-key' not in output.out + output.err
    assert headers['x-universal-router-version'] == '2.1.2'
    assert headers['x-permit2-disabled'] == 'true'
    assert json.loads(body) == {
        'swapper': WALLET,
        'tokenIn': TOKEN,
        'tokenOut': OUTPUT,
        'tokenInChainId': 1,
        'tokenOutChainId': 1,
        'amount': INPUT['amount'],
        'type': 'EXACT_INPUT',
        'slippageTolerance': 0.25,
        'routingPreference': 'BEST_PRICE',
        'protocols': ['V2', 'V3', 'V4'],
        'recipient': WALLET,
    }


def test_python_exact_output(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(NATIVE_QUOTE | {'quote': DATA | {'tradeType': 'EXACT_OUTPUT'}})

    async def check() -> None:
        async with create_exchange('uniswap', product='swap') as ex:
            result = await ex.market.get_quote(
                chain_id=1,
                swapper=WALLET,
                token_in=TOKEN,
                token_out=OUTPUT,
                amount=OUT['amount'],
                slippage='0.25',
                trade_type='exact-output',
                protocol='v3',
            )
            assert result.final['amountOut'] == OUT['amount']

    asyncio.run(check())
    assert api.body()['protocols'] == ['V3']


@pytest.mark.parametrize(
    'update',
    [
        {'chainId': 10},
        {'tradeType': 'EXACT_OUTPUT'},
        {'swapper': NEXT},
        {'slippage': 0.3},
        {'input': INPUT | {'amount': '120'}},
        {'output': OUT | {'recipient': NEXT}},
        {'route': []},
        {'route': [[POOL, POOL]]},
        {'route': [[POOL | {'tokenIn': {'address': TOKEN, 'chainId': 2}}]]},
        {'txFailureReasons': ['error']},
        {'aggregatedOutputs': [{'recipient': NEXT, 'token': OUTPUT, 'amount': '100'}]},
    ],
)
def test_quote_identity(api: Wire, update: Row) -> None:
    api.reply(NATIVE_QUOTE | {'quote': DATA | update})
    assert run(QUOTE, '') == 1
    assert len(api.calls) == 1


def test_native_route_requires_explicit_wrapped_token(api: Wire) -> None:
    reply = NATIVE_QUOTE | {'quote': DATA | {'input': INPUT | {'token': NATIVE}}}
    api.reply(reply, reply)
    assert run(QUOTE.replace(TOKEN, NATIVE), '') == 1
    assert run(QUOTE.replace(TOKEN, NATIVE) + ' --wrapped-native ' + TOKEN, '') == 0


@pytest.mark.parametrize(
    'update',
    [
        {'routing': 'BRIDGE'},
        {'routing': 'DUTCH_V3'},
        {'permitData': {}},
        {'quote': DATA | {'route': [[POOL | {'type': 'illegal'}]]}},
    ],
)
def test_no_fallback(api: Wire, update: Row) -> None:
    api.reply(NATIVE_QUOTE | update)
    assert run(QUOTE, '') == 3
    assert len(api.calls) == 1


def test_no_private_request_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'uniswap', 'trade-api.gateway.uniswap.org')
    assert run(QUOTE, '') == 1
    assert 'login' in capsys.readouterr().out
    assert run(QUOTE.replace('--chain-id 1', '--chain-id 501000101'), '') == 3
    for bad in [
        QUOTE.replace(OUTPUT, TOKEN),
        QUOTE.replace(INPUT['amount'], '-1'),
        QUOTE.replace('0.25', '101'),
    ]:
        with pytest.raises(SystemExit) as exc:
            run(bad, '')
        assert exc.value.code == 2
    assert not api.calls
