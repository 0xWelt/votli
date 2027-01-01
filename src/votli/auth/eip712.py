"""Verify an external EIP-712 signature without reading a wallet or exposing the signature."""

import json
import re
from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from votli.auth.terminal import hidden_input, require_terminal


if TYPE_CHECKING:
    from votli.core.values import Row

Address = Annotated[str, Field(pattern=r'^0x[a-fA-F0-9]{40}$')]


def signature(label: str, signer: str, typed_data: Row) -> str:
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    from eth_keys.exceptions import BadSignature
    from eth_utils.exceptions import ValidationError

    require_terminal()
    message = encode_typed_data(full_message=typed_data)
    details = json.dumps(typed_data, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
    (raw,) = hidden_input(f'{label}\n{details}', ('External EIP-712 signature',))
    if not re.fullmatch(r'(?:0x)?[a-fA-F0-9]{130}', raw):
        raise ValueError('Expected a 65-byte signature')
    try:
        address = Account.recover_message(message, signature=bytes.fromhex(raw.removeprefix('0x')))
    except BadSignature, ValidationError, ValueError, OverflowError:
        raise ValueError('Invalid external signature') from None
    if address.lower() != signer.lower():
        raise ValueError('Unexpected external signer')
    return '0x' + raw.removeprefix('0x').lower()
