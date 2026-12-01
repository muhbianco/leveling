"""A vez das masmorras entre as vagas: uma por vez (dono, 01/12).

"somente 1 slot faz masmorra por vez, a chave que ligar primeiro, bloqueia o outro slot." A vez é
de quem está com a chave de masmorras ligada há mais tempo (`Flags.dungeons_at`; empate, a vaga de
número menor). Não há posse separada para soltar: a chave desligada (pelo painel ou pela própria
rotina, quando as chaves do jogo acabam) já libera a vez.

Duas barreiras: o painel recusa ligar com a vez de outra vaga (`claim`, sob um lock, para dois
cliques ao mesmo tempo não ligarem as duas), e a rotina confere `blocked_by` antes de qualquer
clique (caso duas chaves fiquem ligadas, como em arquivos antigos).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.routines.flags import FlagStore


class DungeonBusy(Exception):
    """Ligar a masmorra com a vez de outra vaga."""

    def __init__(self, holder: int) -> None:
        super().__init__(f"masmorra ligada na instância {holder}")
        self.holder = holder


class DungeonTurn:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._slots: dict[int, FlagStore] = {}

    def register(self, slot_id: int, flags: FlagStore) -> None:
        self._slots[slot_id] = flags

    def unregister(self, slot_id: int) -> None:
        self._slots.pop(slot_id, None)

    def holder(self) -> int | None:
        """A vaga com a vez: a chave ligada há mais tempo."""
        on = [(f.flags.dungeons_at, slot) for slot, f in self._slots.items() if f.flags.dungeons]
        return min(on)[1] if on else None

    def blocked_by(self, slot_id: int) -> int | None:
        """A vaga que tem a vez, quando não é `slot_id`."""
        holder = self.holder()
        return None if holder in (None, slot_id) else holder

    @asynccontextmanager
    async def claim(self, slot_id: int) -> AsyncIterator[None]:
        """Para ligar a chave de `slot_id`: sobe `DungeonBusy` se a vez é de outra vaga. A chave
        tem de ser gravada dentro do bloco."""
        async with self._lock:
            other = self.blocked_by(slot_id)
            if other is not None:
                raise DungeonBusy(other)
            yield
