"""Keyed Uniswap Trading API without wallet custody."""

from typing import TYPE_CHECKING

from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry
from votli.core.transport import Network
from votli.dex.uniswap import client, quote, swap
from votli.products.native import Native


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core import models as m
    from votli.core.values import Row


OPERATIONS: Registry = {}


class Features(BaseFeatures):
    network_family: str = 'evm'
    protocols: tuple[str, ...] = quote.AMM
    routing: tuple[str, ...] = ('CLASSIC',)
    router_version: str = client.ROUTER
    amount_unit: str = 'raw'
    cross_chain: bool = False
    permit2: bool = False
    broadcast: bool = False
    wallet_approval: bool = False
    unsigned_swap: bool = True


class Market(Module):
    _registry = OPERATIONS
    get_supported_chains = Operation(quote.GetSupportedChains)
    get_tokens = Operation(quote.GetTokens)
    get_quote = Operation(quote.GetQuote)


class Account(Module):
    _registry = OPERATIONS
    check_approval = Operation(swap.CheckApproval)


class Trade(Module):
    _registry = OPERATIONS
    create_swap = Operation(swap.CreateSwap)
    get_swap = Operation(swap.GetSwap)


class Uniswap(Native):
    name = 'uniswap'
    product = 'swap'
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(
            {
                quote.GetSupportedChains,
                quote.GetTokens,
                quote.GetQuote,
                swap.CheckApproval,
                swap.CreateSwap,
                swap.GetSwap,
            }
        ),
        public_reads=frozenset(),
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.HOST}), account=cls.name)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, quote.GetSupportedChains):
            return await quote.chains()
        if isinstance(req, quote.GetTokens):
            return await quote.tokens(req)
        if isinstance(req, swap.CheckApproval):
            return await swap.approval(req)
        if isinstance(req, swap.GetSwap):
            return await swap.status(req)
        if isinstance(req, swap.CreateSwap):
            return await swap.build(req)
        if isinstance(req, quote.GetQuote):
            return await quote.get_quote(req)
        raise ValueError('Unexpected Uniswap operation')
