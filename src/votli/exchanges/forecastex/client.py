"""ForecastEx via an existing IBKR Web API brokerage session."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.rest import Call, decimal_string, row, text


if TYPE_CHECKING:
    from votli.core.values import Row

HOST = 'api.ibkr.com'
ORIGIN = 'https://' + HOST
PREFIX = '/v1/api'
VENUE = 'FORECASTX'


def identifier(raw: object) -> str:
    value = decimal_string(raw)
    if (
        not value.isascii()
        or not value.isdigit()
        or len(value) > 19
        or value.startswith('0')
        or int(value) >= 1 << 63
    ):
        raise ValueError('Expected a positive decimal IBKR ID')
    return value


@dataclass(frozen=True, repr=False)
class Session:
    bearer: str

    @classmethod
    def load(cls) -> Session:
        (bearer,) = credential('forecastex')
        return cls(bearer)

    def headers(self, _method: str, _path: str, _query: str, _body: bytes) -> dict[str, str]:
        return {
            'Authorization': 'Bearer ' + self.bearer,
            'User-Agent': 'Votli/IBKR (Python)',
            'Content-Type': 'application/json',
        }

    async def read(self, call: Call) -> object:
        status, data = await call.send(ORIGIN, self.headers)
        if status != 200 or (isinstance(data, dict) and data.get('error')):
            raise ValueError('IBKR request failed. Check the SSO session and permissions.')
        return data

    async def get(self, path: str, **query: object) -> object:
        return await self.read(Call(PREFIX + path, query))

    async def forecast(self, resource: str, **query: object) -> Row:
        return row(await self.get('/forecast/' + resource, **query))

    async def brokerage(self, account: str | None = None) -> Row:
        status = row(
            await self.read(Call(PREFIX + '/iserver/auth/status', method='POST', payload={}))
        )
        if (
            status.get('authenticated') is not True
            or status.get('competing') is not False
            or status.get('connected') is not True
            or status.get('fail')
        ):
            raise ValueError('An active, non-competing IBKR brokerage session is required')
        data = row(await self.get('/iserver/accounts'))
        selected = text(data.get('selectedAccount'))
        accounts = data.get('accounts')
        if (
            not isinstance(accounts, list)
            or accounts.count(selected) != 1
            or (account is not None and selected != account)
        ):
            raise ValueError('Selected IBKR account does not match. Votli cannot switch it.')
        flags = row(data.get('allowFeatures'))
        props = row(row(data.get('acctProps')).get(selected))
        result: Row = {
            'account': selected,
            'isPaper': data.get('isPaper'),
            'allowCustomerTime': props.get('allowCustomerTime'),
        }
        for flag in ('allowEventTrading', 'allowEventContract', 'showGFIS'):
            result[flag] = flags.get(flag)
        if any(type(v) is not bool and v is not None for k, v in result.items() if k != 'account'):
            raise ValueError('Invalid brokerage flags')
        return result
