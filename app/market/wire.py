"""Envelope `wire_v2` dos quadros que o servidor do jogo manda (lido do cliente em 29/11/2026).

- primeiro byte diferente de zero: o quadro é um `ServerMessage` protobuf cru (protobuf nunca começa
  com o byte 0, que seria o campo 0);
- `00 03`: bloco LZ4 cru (varint do tamanho descomprimido + dados), que pode conter outro envelope;
- `00 01`: lote de subquadros, cada um com prefixo varint de tamanho;
- `00 xx` (outros): estado de entidades num formato binário próprio, que o mercado não usa.

Espelha `sj`/`Die` do bundle do cliente. Sem dependência nativa: são poucas linhas, e os quadros que
interessam (book, minhas vendas, histórico) têm uma dezena de KB.
"""

from __future__ import annotations

# Teto do que um bloco LZ4 pode inflar: o maior quadro visto no laboratório (book) tinha 11 KB.
MAX_INFLATED = 8 * 1024 * 1024
MAX_DEPTH = 4
KIND_BATCH = 1
KIND_LZ4 = 3
WIRE_VARINT = 0
WIRE_LEN = 2
REQUEST_ID_FIELD = 1


class WireError(ValueError):
    """Quadro truncado ou malformado."""


def read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    """(valor, posição seguinte). Até 10 bytes, como um varint de 64 bits."""
    result = 0
    shift = 0
    for _ in range(10):
        if pos >= len(buf):
            raise WireError("varint truncado")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
    raise WireError("varint longo demais")


def lz4_block(src: bytes, pos: int, size: int) -> bytes:
    """Bloco LZ4 cru (sem cabeçalho de frame), a partir de `pos`, com `size` bytes de saída."""
    if size > MAX_INFLATED:
        raise WireError("lz4 grande demais")
    out = bytearray()
    i, end = pos, len(src)
    while i < end:
        token = src[i]
        i += 1
        literal = token >> 4
        if literal == 15:
            literal, i = _extended_length(src, i, literal)
        if i + literal > end or len(out) + literal > size:
            raise WireError("lz4: literal estoura")
        out += src[i : i + literal]
        i += literal
        if i >= end:
            break  # o último bloco termina em literal
        if i + 2 > end:
            raise WireError("lz4: offset truncado")
        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0 or offset > len(out):
            raise WireError("lz4: offset inválido")
        length = (token & 15) + 4
        if token & 15 == 15:
            length, i = _extended_length(src, i, length)
        if len(out) + length > size:
            raise WireError("lz4: cópia estoura")
        start = len(out) - offset
        if offset >= length:
            out += out[start : start + length]
        else:
            # Cópia sobreposta: repete os últimos `offset` bytes até completar.
            period = bytes(out[start:])
            out += (period * (length // offset + 1))[:length]
    if len(out) != size:
        raise WireError(f"lz4: tamanho {len(out)} != {size}")
    return bytes(out)


def _extended_length(src: bytes, i: int, value: int) -> tuple[int, int]:
    while True:
        if i >= len(src):
            raise WireError("lz4: comprimento truncado")
        byte = src[i]
        i += 1
        value += byte
        if byte != 255:
            return value, i


def unwrap(frame: bytes, depth: int = 0) -> list[bytes]:
    """As mensagens `ServerMessage` dentro de um quadro (zero, uma ou várias)."""
    if depth > MAX_DEPTH:
        raise WireError("envelope aninhado demais")
    if len(frame) < 2 or frame[0] != 0:
        return [frame]
    kind = frame[1]
    if kind == KIND_LZ4:
        size, pos = read_varint(frame, 2)
        return unwrap(lz4_block(frame, pos, size), depth + 1)
    if kind == KIND_BATCH:
        out: list[bytes] = []
        pos = 2
        while pos < len(frame):
            length, pos = read_varint(frame, pos)
            if pos + length > len(frame):
                raise WireError("lote truncado")
            out.extend(unwrap(frame[pos : pos + length], depth + 1))
            pos += length
        return out
    return []


def envelope_field(message: bytes) -> int | None:
    """Número do campo do `ServerMessage` que vem na mensagem (pula o `request_id`, campo 1).
    None se não for um campo de mensagem (o que interessa ao mercado é sempre submensagem)."""
    try:
        tag, pos = read_varint(message, 0)
        if tag >> 3 == REQUEST_ID_FIELD and tag & 7 == WIRE_VARINT:
            _, pos = read_varint(message, pos)
            tag, pos = read_varint(message, pos)
    except WireError:
        return None
    if tag & 7 != WIRE_LEN:
        return None
    return tag >> 3
