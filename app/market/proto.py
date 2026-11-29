"""Esquema do protocolo do jogo, lido do bundle que a própria página baixa
(`/assets/proto-gen-*.js`).

O cliente embute cada `.proto` como um `FileDescriptorProto` em base64 dentro de uma string de
template. Ler o esquema da versão que está no ar (em vez de guardar uma cópia) faz o keeper seguir
as atualizações do jogo sozinho; se a extração falhar, o mercado fica sem esquema e não age.

Só decodifica (`ServerMessage`). O keeper nunca monta mensagem do cliente.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Sequence
from typing import Any

from google.protobuf import descriptor_pb2, descriptor_pool, json_format, message_factory
from google.protobuf.message import DecodeError, Message

# Strings de template longas só com base64: os descritores. O nome da função que as recebe muda a
# cada build do cliente (minificação), então o padrão não depende dele.
BLOB_RE = re.compile(r"`([A-Za-z0-9+/]{100,}={0,2})`")
PROTO_PREFIX = "leveling/v1/"
SERVER_MESSAGE = "leveling.v1.ServerMessage"


class SchemaError(Exception):
    """Bundle sem os descritores esperados (o jogo mudou o formato)."""


def descriptors_from_bundle(js: str) -> list[descriptor_pb2.FileDescriptorProto]:
    files: list[descriptor_pb2.FileDescriptorProto] = []
    for match in BLOB_RE.finditer(js):
        text = match.group(1)
        try:
            # O cliente grava sem o `=` de preenchimento (visto em 29/11).
            raw = base64.b64decode(text + "=" * (-len(text) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        fd = descriptor_pb2.FileDescriptorProto()
        try:
            fd.ParseFromString(raw)
        except DecodeError:
            continue
        if fd.name.startswith(PROTO_PREFIX):
            files.append(fd)
    return files


class Schema:
    def __init__(self, files: Sequence[descriptor_pb2.FileDescriptorProto]) -> None:
        if not files:
            raise SchemaError("nenhum descritor leveling/v1")
        pool = descriptor_pool.DescriptorPool()
        _add_in_dependency_order(pool, files)
        try:
            server = pool.FindMessageTypeByName(SERVER_MESSAGE)
        except KeyError as exc:
            raise SchemaError("sem ServerMessage") from exc
        self._server_cls: type[Message] = message_factory.GetMessageClass(server)
        digest = hashlib.sha256()
        for fd in sorted(files, key=lambda f: f.name):
            digest.update(fd.SerializeToString(deterministic=True))
        # Identifica a versão do esquema no painel e nos eventos.
        self.version = digest.hexdigest()[:12]
        self.files = len(files)

    @property
    def server_class(self) -> type[Message]:
        """Classe do `ServerMessage` (os testes montam mensagens com ela)."""
        return self._server_cls

    @classmethod
    def from_bundle(cls, js: str) -> Schema:
        return cls(descriptors_from_bundle(js))

    @classmethod
    def from_file_set(cls, data: bytes) -> Schema:
        file_set = descriptor_pb2.FileDescriptorSet()
        file_set.ParseFromString(data)
        return cls(list(file_set.file))

    def decode_server(self, data: bytes) -> dict[str, Any]:
        """`ServerMessage` como dict (nomes de campo do .proto; inteiros de 64 bits viram string,
        enums viram o nome). Sobe `DecodeError` se os bytes não forem uma mensagem válida."""
        msg = self._server_cls()
        msg.ParseFromString(data)
        result: dict[str, Any] = json_format.MessageToDict(msg, preserving_proto_field_name=True)
        return result


def file_set_bytes(files: Sequence[descriptor_pb2.FileDescriptorProto]) -> bytes:
    """Os descritores num `FileDescriptorSet` (fixture de teste e ferramenta de laboratório)."""
    file_set = descriptor_pb2.FileDescriptorSet()
    file_set.file.extend(files)
    return file_set.SerializeToString(deterministic=True)


def _add_in_dependency_order(
    pool: descriptor_pool.DescriptorPool, files: Sequence[descriptor_pb2.FileDescriptorProto]
) -> None:
    pending = {fd.name: fd for fd in files}
    added: set[str] = set()
    while pending:
        ready = [fd for fd in pending.values() if all(d in added for d in fd.dependency)]
        if not ready:
            missing = sorted({d for fd in pending.values() for d in fd.dependency} - added)
            raise SchemaError(f"dependências ausentes: {', '.join(missing[:5])}")
        for fd in ready:
            pool.Add(fd)
            added.add(fd.name)
            del pending[fd.name]
