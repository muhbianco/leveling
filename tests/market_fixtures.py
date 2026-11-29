"""Fixtures do mercado: o esquema do jogo e mensagens reais capturadas no laboratório de 29/11/2026
(tests/fixtures/market, geradas a partir do bundle e dos quadros; ver docs/mercado/lab)."""

from __future__ import annotations

import base64
import gzip
import json
from functools import cache
from pathlib import Path
from typing import Any

from google.protobuf import json_format

from app.market.proto import Schema

FIXTURES = Path(__file__).parent / "fixtures" / "market"


@cache
def schema() -> Schema:
    return Schema.from_file_set(gzip.decompress((FIXTURES / "leveling_v1.binpb.gz").read_bytes()))


@cache
def _frames() -> dict[str, str]:
    data: dict[str, str] = json.loads((FIXTURES / "frames.json").read_text(encoding="utf-8"))
    return data


def frame(name: str) -> bytes:
    """Uma `ServerMessage` real (já fora do envelope wire_v2)."""
    return base64.b64decode(_frames()[name])


def decoded(name: str) -> dict[str, Any]:
    return schema().decode_server(frame(name))


def encode(message: dict[str, Any]) -> bytes:
    """Monta uma `ServerMessage` a partir de um dict com os nomes do .proto."""
    msg = schema().server_class()
    json_format.ParseDict(message, msg)
    return msg.SerializeToString()


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def lz4_literals(data: bytes) -> bytes:
    """Bloco LZ4 só com literais (válido: a última sequência termina em literal)."""
    length = len(data)
    if length < 15:
        return bytes([length << 4]) + data
    rest = length - 15
    ext = bytearray()
    while rest >= 255:
        ext.append(255)
        rest -= 255
    ext.append(rest)
    return bytes([0xF0]) + bytes(ext) + data


def wrap_lz4(message: bytes) -> bytes:
    return b"\x00\x03" + varint(len(message)) + lz4_literals(message)


def wrap_batch(*parts: bytes) -> bytes:
    return b"\x00\x01" + b"".join(varint(len(p)) + p for p in parts)
