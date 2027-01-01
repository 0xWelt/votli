"""Interactive login and local credential status, independent of trading sessions."""

import sys
from typing import TYPE_CHECKING

from votli import ALL_VENUES
from votli.auth import profiles
from votli.auth.terminal import require_terminal
from votli.cli.protocol import fail
from votli.core.errors import UnsupportedError
from votli.core.events import emit


if TYPE_CHECKING:
    from votli.cli.protocol import Response

LOGIN_VENUES = tuple(name for name in ALL_VENUES if name in profiles.FIELDS)


def choose_venue(action: str) -> str:
    sys.stderr.write(f'选择交易所 ({action})\n')
    choices = {}
    for index, name in enumerate(LOGIN_VENUES, 1):
        label = {'okx': 'OKX', 'kucoin': 'KuCoin', 'mexc': 'MEXC', 'htx': 'HTX'}.get(
            name, name.title()
        )
        sys.stderr.write(f'  {index}. {label}\n')
        choices[str(index)] = name
        choices[name] = name
    sys.stderr.write('输入编号或名称，回车取消 > ')
    sys.stderr.flush()
    choice = input().strip().lower()
    if not choice:
        raise ValueError('已取消，未更改配置')
    if choice not in choices:
        fail('无效的交易所选择，未更改配置')
    return choices[choice]


def authentication(response: Response, action: str) -> int:
    venue = response.venue
    if venue is not None and venue not in LOGIN_VENUES:
        raise UnsupportedError('No local credential profile', capability='credentials')
    if action == 'status':
        configured = profiles.configured()
        if venue is None:
            emit(
                action=action,
                venues={
                    name: 'configured' if name in configured else 'not_configured'
                    for name in LOGIN_VENUES
                },
                verified=False,
            )
            return 0
        status = 'configured' if venue in configured else 'not_configured'
    else:
        require_terminal()
        if venue is None:
            venue = choose_venue(action)
            response.venue = venue
        if action == 'logout':
            status = 'removed' if profiles.logout(venue) else 'not_configured'
        else:
            sys.stderr.write('将在 ~/.votli/config.toml 明文保存并更新所选交易所凭据（0600）。\n')
            if venue == 'coinbase':
                sys.stderr.write('使用 CDP 的 ECDSA 密钥，将 PEM 换行写作字面量 \\n。\n')
            profiles.save(venue, lambda: profiles.prompt(venue, venue))
            status = 'saved'
    emit(action=action, venue=venue, status=status, verified=False)
    return 0
