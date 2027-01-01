"""ForecastEx via an existing IBKR Web API brokerage session."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.cex.rest import Call, credential, decimal_string, row


if TYPE_CHECKING:
    from votli.cex.common import Row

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
