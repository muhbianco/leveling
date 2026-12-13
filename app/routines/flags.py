"""Chaves liga/desliga das rotinas do slot (mercado, masmorras, mina, lucro em ouro e o
cérebro), gravadas em /data/slots/<n>/routines.json (600). Começam desligadas: ligar é sempre do
dono, pelo painel."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from app.state import utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

# Os minérios da mina, na ordem do painel (as sub-chaves).
ORES = ("cristal", "ambar", "rubra", "lunar")


@dataclass(frozen=True, slots=True)
class Flags:
    market: bool = False
    dungeons: bool = False
    # Lucro em ouro (30/11, dono: "o script do keeper lucra em diamante, vamos lucrar em ouro agora
    # pra equilibrar"): a sobra de cada volta fica em ouro, sem compra nova de cristal.
    gold_profit: bool = False
    # Cérebro (F5, 01/12): o Claude pela API, só por gatilho. `brain_auto` desligado = modo
    # conselho (o ajuste espera o ok do dono no painel); a regra de janela vale sempre.
    brain: bool = False
    brain_auto: bool = False
    changed_at: str = ""
    # Quando a chave de masmorras foi ligada por último (01/12, dono: "somente 1 slot faz masmorra
    # por vez, a chave que ligar primeiro bloqueia o outro slot"): decide quem tem a vez.
    dungeons_at: str = ""
    # Mina vermelha (08/12, dono: "um toogle que vai fazer os portais vermelho de madrugada, onde
    # tem menos players. as 4 da manha por exemplo"): uma viagem por dia, a partir de `mine_hour`
    # (hora de Brasília, 0 a 23).
    mine: bool = False
    mine_hour: int = 4
    # Portal azul (13/12, dono: "criar toogle pra fazer o portal azul tbm"): na mesma viagem, depois
    # dos bilhetes vermelhos. `mine` segue sendo a chave do portal vermelho.
    mine_blue: bool = False
    # O que minerar (13/12, dono: "sub toogles pra escolher qual minerio focar: cristal bruto,
    # ambar, rubro, lunar"). As coloridas vão na ordem rubra, lunar, âmbar; o cristal enche as
    # esperas.
    mine_ores: tuple[str, ...] = ORES


def _ores(value: object) -> tuple[str, ...]:
    """Os minérios ligados, na ordem do painel; nenhum válido (arquivo antigo, lista vazia) volta
    para todos."""
    if not isinstance(value, (list, tuple)):
        return ORES
    picked = tuple(ore for ore in ORES if ore in value)
    return picked or ORES


def _hour(value: object) -> int:
    """Hora de 0 a 23; o resto (arquivo antigo, valor estranho) volta para as 4 da manhã."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 23:
        return 4
    return value


class FlagStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()
        self.flags = Flags()

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.warning("routines file unreadable, all off: %s", type(exc).__name__)
            return
        if isinstance(raw, dict):
            self.flags = Flags(
                market=raw.get("market") is True,
                dungeons=raw.get("dungeons") is True,
                gold_profit=raw.get("gold_profit") is True,
                brain=raw.get("brain") is True,
                brain_auto=raw.get("brain_auto") is True,
                changed_at=str(raw.get("changed_at", "")),
                dungeons_at=str(raw.get("dungeons_at", "")),
                mine=raw.get("mine") is True,
                mine_hour=_hour(raw.get("mine_hour")),
                mine_blue=raw.get("mine_blue") is True,
                mine_ores=_ores(raw.get("mine_ores")),
            )

    async def set(
        self,
        market: bool | None = None,
        dungeons: bool | None = None,
        gold_profit: bool | None = None,
        brain: bool | None = None,
        brain_auto: bool | None = None,
        mine: bool | None = None,
        mine_hour: int | None = None,
        mine_blue: bool | None = None,
        mine_ores: Sequence[str] | None = None,
    ) -> Flags:
        async with self._lock:
            current = self.flags
            updated = replace(
                current,
                market=current.market if market is None else market,
                dungeons=current.dungeons if dungeons is None else dungeons,
                gold_profit=current.gold_profit if gold_profit is None else gold_profit,
                brain=current.brain if brain is None else brain,
                brain_auto=current.brain_auto if brain_auto is None else brain_auto,
                mine=current.mine if mine is None else mine,
                mine_hour=current.mine_hour if mine_hour is None else _hour(mine_hour),
                mine_blue=current.mine_blue if mine_blue is None else mine_blue,
                mine_ores=current.mine_ores if mine_ores is None else _ores(mine_ores),
            )
            if updated != current:
                now = utcnow_iso()
                updated = replace(updated, changed_at=now)
                if updated.dungeons and not current.dungeons:
                    updated = replace(updated, dungeons_at=now)
                await asyncio.to_thread(write_json_atomic, self._path, asdict(updated))
                self.flags = updated
            return self.flags
