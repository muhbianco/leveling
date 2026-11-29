from __future__ import annotations

import pytest

from app.market import wire
from app.market.wire import WireError, envelope_field, lz4_block, unwrap
from tests.market_fixtures import frame, lz4_literals, varint, wrap_batch, wrap_lz4


def test_plain_message_passes_through() -> None:
    msg = frame("market_config")
    assert unwrap(msg) == [msg]


def test_lz4_literals_and_long_literal_length() -> None:
    data = bytes(range(256)) * 3  # comprimento > 15 + 255: duas extensões
    assert lz4_block(lz4_literals(data), 0, len(data)) == data


def test_lz4_match_and_overlapping_copy() -> None:
    # "abcd" + cópia de 8 a partir de 4 atrás (sobreposta) + literal "Z" no fim.
    block = bytes([0x44]) + b"abcd" + bytes([4, 0]) + bytes([0x10]) + b"Z"
    assert lz4_block(block, 0, 13) == b"abcdabcdabcdZ"
    # Corrida de um byte só (offset 1), com comprimento estendido (15 + 4 + 6 = 25).
    run = bytes([0x1F]) + b"x" + bytes([1, 0]) + bytes([6]) + bytes([0x10]) + b"y"
    assert lz4_block(run, 0, 27) == b"x" * 26 + b"y"


@pytest.mark.parametrize(
    "block, size",
    [
        (bytes([0x44]) + b"abcd" + bytes([9, 0]), 12),  # offset além do que já saiu
        (bytes([0x44]) + b"abcd" + bytes([0, 0]), 12),  # offset zero
        (bytes([0x50]) + b"ab", 5),  # literal truncado
        (bytes([0x30]) + b"abc", 9),  # tamanho final diferente do anunciado
    ],
)
def test_lz4_rejects_malformed_blocks(block: bytes, size: int) -> None:
    with pytest.raises(WireError):
        lz4_block(block, 0, size)


def test_lz4_refuses_oversized_output() -> None:
    with pytest.raises(WireError):
        lz4_block(b"\x00", 0, wire.MAX_INFLATED + 1)


def test_batch_with_nested_lz4_and_entity_frames() -> None:
    a, b = frame("market_config"), frame("character_patch_wallet")
    entity = b"\x00\x04" + b"\x01\x02\x03"
    batch = wrap_batch(a, wrap_lz4(b), entity, wrap_batch(a))
    assert unwrap(batch) == [a, b, a]
    assert unwrap(wrap_lz4(batch)) == [a, b, a]


def test_truncated_batch_is_an_error() -> None:
    with pytest.raises(WireError):
        unwrap(b"\x00\x01" + varint(50) + b"abc")


def test_envelope_field_skips_request_id() -> None:
    assert envelope_field(frame("market_exchange_book")) == 210  # com request_id
    assert envelope_field(frame("character_patch_wallet")) == 9  # sem request_id
    assert envelope_field(b"") is None
    assert envelope_field(b"\x08\x05") is None  # só o request_id, sem mensagem
