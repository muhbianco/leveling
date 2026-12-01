"""As rotinas de um slot juntas: as chaves, os laços e o que o painel mostra. Mercado e masmorras
dividem a mesma tela do jogo: um lock serializa os passos de tela, e a masmorra pausa o mercado
enquanto gasta chave. O cérebro (F5) roda à parte: não usa a tela, só lê o livro e o feed.

Desde 01/12 toda vaga tem a rotina de masmorras; mercado e cérebro só na vaga de MARKET_EMAILS
(`market is None` nas outras). Só uma vaga faz masmorra por vez (`DungeonTurn`)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from app.brain.runner import BrainRunner
from app.market.ledger import Ledger
from app.market.runner import MarketRunner
from app.routines.dungeons import DungeonRunner
from app.routines.flags import Flags, FlagStore
from app.routines.turn import DungeonTurn
from app.state import StateStore

CpuTier = Literal["rotina", "masmorra"]


class RoutineUnavailable(Exception):
    """Chave de mercado, lucro em ouro ou cérebro numa vaga sem mercado."""


class Routines:
    def __init__(
        self,
        flags: FlagStore,
        market: MarketRunner | None,
        dungeons: DungeonRunner,
        store: StateStore,
        brain: BrainRunner | None = None,
        *,
        slot_id: int,
        ledger: Ledger,
        turn: DungeonTurn | None = None,
    ) -> None:
        self.flags = flags
        self.market = market
        self.dungeons = dungeons
        self.brain = brain
        self.slot_id = slot_id
        self.ledger = ledger
        self._turn = turn or DungeonTurn()
        self._turn.register(slot_id, flags)
        self._store = store
        self.tasks: list[asyncio.Task[None]] = []

    @property
    def has_market(self) -> bool:
        return self.market is not None

    def start(self, on_end: Any) -> None:
        runners: list[tuple[str, Any]] = [("dungeons", self.dungeons)]
        if self.market is not None:
            runners.append(("market", self.market))
        if self.brain is not None:
            runners.append(("brain", self.brain))
        for name, runner in runners:
            task = asyncio.create_task(runner.run(), name=f"{name}-{self.slot_id}")
            task.add_done_callback(on_end)
            self.tasks.append(task)

    async def stop(self) -> None:
        self._turn.unregister(self.slot_id)
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def cpu_tier(self) -> CpuTier | None:
        """Prioridade do desenho da vaga (`app.cpuprio`), None = a de sessão. Dono, 01/12: a CPU
        vai para quem está com a masmorra ligada, mas o mercado e o cérebro dele seguem ligados
        enquanto outro jogador faz masmorra, então a vaga do mercado fica acima ("cuidado com as
        prioridades de cpu"): "rotina" na vaga do mercado (mercado ligado, ou masmorra com a vez,
        que pausa o mercado), "masmorra" na outra vaga com a vez."""
        flags = self.flags.flags
        turn = flags.dungeons and self._turn.blocked_by(self.slot_id) is None
        if self.market is not None:
            return "rotina" if flags.market or turn else None
        return "masmorra" if turn else None

    def status(self) -> dict[str, Any]:
        flags = self.flags.flags
        idle: dict[str, Any] = {"state": "", "reason": ""}  # vaga sem mercado
        payload = idle if self.market is None else self.market.status()
        payload["has_market"] = self.market is not None
        payload["flags"] = {
            "market": flags.market,
            "dungeons": flags.dungeons,
            "gold_profit": flags.gold_profit,
            "brain": flags.brain,
            "brain_auto": flags.brain_auto,
        }
        payload["dungeons"] = self.dungeons.status()
        # A vez das masmorras: só o número da instância que tem a vez, quando é outra.
        payload["dungeon_turn"] = {"blocked_by": self._turn.blocked_by(self.slot_id)}
        return payload

    def ledger_report(self) -> dict[str, Any]:
        """Leitura do livro (chamar fora do laço, em `asyncio.to_thread`)."""
        report = {} if self.market is None else self.market.ledger_report()
        report["runs"] = self.ledger.runs(15)
        report["brain"] = None if self.brain is None else self.brain.status()
        return report

    async def set_flags(
        self,
        market: bool | None,
        dungeons: bool | None,
        gold_profit: bool | None = None,
        brain: bool | None = None,
        brain_auto: bool | None = None,
    ) -> None:
        """Sobe `RoutineUnavailable` (chave só de mercado numa vaga sem ele) ou `DungeonBusy`
        (masmorra com a vez de outra vaga) sem mudar nada."""
        if self.market is None and any(
            v is not None for v in (market, gold_profit, brain, brain_auto)
        ):
            raise RoutineUnavailable
        before = self.flags.flags
        if dungeons and not before.dungeons:
            async with self._turn.claim(self.slot_id):
                after = await self._set(market, dungeons, gold_profit, brain, brain_auto)
        else:
            after = await self._set(market, dungeons, gold_profit, brain, brain_auto)
        await self._announce(before, after)

    async def _set(
        self,
        market: bool | None,
        dungeons: bool | None,
        gold_profit: bool | None,
        brain: bool | None,
        brain_auto: bool | None,
    ) -> Flags:
        return await self.flags.set(market=market, dungeons=dungeons, gold_profit=gold_profit,
                                    brain=brain, brain_auto=brain_auto)  # fmt: skip

    async def _announce(self, before: Flags, after: Flags) -> None:
        if after.market != before.market:
            await self._store.add_event(
                "mercado", "Rotina de mercado " + ("ligada" if after.market else "desligada")
            )
            if after.market and self.market is not None:
                self.market.wake()
        if after.dungeons != before.dungeons:
            await self._store.add_event(
                "masmorras", "Rotina de masmorras " + ("ligada" if after.dungeons else "desligada")
            )
        if after.gold_profit != before.gold_profit:
            await self._store.add_event(
                "mercado",
                "Lucro em ouro ligado: a sobra de cada volta fica em ouro"
                if after.gold_profit
                else "Lucro em ouro desligado: a sobra volta a comprar cristal",
            )
            if after.market and self.market is not None:
                self.market.wake()
        if after.brain != before.brain:
            await self._store.add_event(
                "cerebro", "Cérebro " + ("ligado" if after.brain else "desligado")
            )
        if self.brain is not None and (
            after.brain != before.brain or after.brain_auto != before.brain_auto
        ):
            self.brain.wake()  # sem isso, ligar só pega no próximo tick (até 60 s)
        if after.brain_auto != before.brain_auto:
            await self._store.add_event(
                "cerebro",
                "Cérebro aplica sozinho os ajustes (fim do modo conselho)"
                if after.brain_auto
                else "Cérebro em modo conselho: cada ajuste espera o seu ok",
            )

    def close(self) -> None:
        if self.market is not None:
            self.market.close()  # fecha o livro
        else:
            self.ledger.close()
