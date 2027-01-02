import json
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import PRODUCTS, cli
from votli.products.derivatives.base import Derivative
from votli.products.spot.base import Spot


if TYPE_CHECKING:
    from collections.abc import Mapping


PERPETUAL_ADAPTERS = {
    k: v for k, v in PRODUCTS['usdt_perpetual'].items() if issubclass(v, Derivative)
}
SPOT_ADAPTERS = {k: v for k, v in PRODUCTS['spot'].items() if issubclass(v, Spot)}
ID = 'ANTHROPIC-USDT-SWAP'
LONG = 'trade place-order --symbol ANTUSDT --side buy --position-side long --margin-mode isolated --quantity 0.001 --order-type limit --price 100 --tp 110 --sl 90'
PRODUCT = {
    'instId': ID,
    'instType': 'SWAP',
    'instCategory': '3',
    'ctType': 'linear',
    'ctValCcy': 'ANTHROPIC',
    'ctMult': '1',
    'ctVal': '1',
    'settleCcy': 'USDT',
    'state': 'live',
    'ruleType': 'normal',
    'expTime': '',
    'minSz': '0.001',
    'lotSz': '0.001',
    'tickSz': '0.01',
    'maxMktSz': '5900',
    'maxStopSz': '5900',
    'maxLmtSz': '100000000',
}
FAKES = ('example-key', 'example-secret', 'example-passphrase')
CLIENT_ID = 'a' * 32


def reply(*rows: Mapping[str, object], code: str = '0') -> Mock:
    response = Mock(status=200)
    response.read.return_value = json.dumps({'code': code, 'data': rows}).encode()
    return response


def run(command: str = LONG, mode: str = '--submit') -> int:
    with pytest.MonkeyPatch.context() as patch:
        for stream in (sys.stdout, sys.stderr):
            patch.setattr(stream, 'isatty', sys.stdin.isatty)
        patch.setattr(sys, 'argv', ['vt', *command.split(), *mode.split()])
        return cli.main()


def success(action: str, venue: str | None, status: str = 'ok') -> dict[str, object]:
    return {
        'schemaVersion': 1,
        'ok': True,
        'venue': venue,
        'action': action,
        'status': status,
        'exitCode': 0,
        'error': None,
        'events': [],
    }
