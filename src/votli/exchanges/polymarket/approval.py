"""Inspect a public Polygon approval catalog without connecting to a wallet."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from pydantic import ConfigDict, Field

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.exchanges.polymarket import data, read
from votli.exchanges.polymarket.client import get


if TYPE_CHECKING:
    from votli.core.values import Row


class CheckApproval(m.Request):
    """Read cached ERC20 allowances and ERC1155 operator flags for a Polygon funding wallet."""

    address: Address


class Contract(m.Model):
    model_config = ConfigDict(extra='ignore')

    id: str = Field(min_length=1)
    feature: str = Field(min_length=1)
    standard: Literal['ERC20', 'ERC1155']
    token: Address
    spender: Address
    approved: bool
    amount: str | None = None

    def report(self) -> Row:
        if self.standard == 'ERC1155':
            if self.amount is not None:
                raise ValueError('Unexpected operator allowance')
        elif self.amount != 'max':
            read.uint(self.amount)
        return self.model_dump(exclude_none=True)


async def inspect(req: CheckApproval) -> Row:
    reply = await get(data.HOST, '/v2/approvals', user=req.address)
    snapshot = row(reply.get('data'))
    if (
        text(snapshot.get('address')).lower() != req.address.lower()
        or type(snapshot.get('chain_id')) is not int
        or snapshot['chain_id'] != 137
    ):
        raise ValueError('Wrong wallet or Polygon network')
    checked = text(snapshot.get('checked_at'))
    if 'T' not in checked or datetime.fromisoformat(checked).utcoffset() != timedelta(0):
        raise ValueError('Expected a UTC approval timestamp')
    contracts = [Contract.model_validate(item) for item in rows(snapshot.get('contracts'))]
    pairs = {(v.token.lower(), v.spender.lower()) for v in contracts}
    if (
        not contracts
        or len(contracts) != len(pairs)
        or len({v.id for v in contracts}) != len(pairs)
    ):
        raise ValueError('Empty or ambiguous approval catalog')
    return {
        'address': req.address,
        'chainId': 137,
        'source': '/v2/approvals',
        'checkedAt': checked,
        'cacheSeconds': 20,
        'quantityUnit': 'raw',
        'contracts': [item.report() for item in contracts],
    }
