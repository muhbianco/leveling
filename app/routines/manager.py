"""As rotinas de um slot juntas: as chaves, os laços e o que o painel mostra. Mercado e masmorras
dividem a mesma tela do jogo: um lock serializa os passos de tela, e a masmorra pausa o mercado
enquanto gasta chave. O cérebro (F5) roda à parte: não usa a tela, só lê o livro e o feed."""

from __future__ import annotations

import asyncio
from typing import Any

from app.brain.runner import BrainRunner
from app.market.runner import MarketRunner
from app.routines.dungeons import DungeonRunner
from app.routines.flags import FlagStore
from app.state import StateStore


class Routines:
    def __init__(
        self,
        flags: FlagStore,
        market: MarketRunner,
        dungeons: DungeonRunner,
        store: StateStore,
        brain: BrainRunner | None = None,
    ) -> None:
        self.flags = flags
        self.market = market
        self.dungeons = dungeons
        self.brain = brain
        self._store = store
        self.tasks: list[asyncio.Task[None]] = []

    def start(self, slot_id: int, on_end: Any) -> None:
        runners: list[tuple[str, Any]] = [("market", self.market), ("dungeons", self.dungeons)]
        if self.brain is not None:
            runners.append(("brain", self.brain))
        for name, runner in runners:
            task = asyncio.create_task(runner.run(), name=f"{name}-{slot_id}")
            task.add_done_callback(on_end)
            self.tasks.append(task)

    async def stop(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def status(self) -> dict[str, Any]:
        payload = self.market.status()
        flags = self.flags.flags
        payload["flags"] = {
            "market": flags.market,
            "dungeons": flags.dungeons,
            "gold_profit": flags.gold_profit,
            "brain": flags.brain,
            "brain_auto": flags.brain_auto,
        }
        payload["dungeons"] = self.dungeons.status()
        return payload

    def ledger_report(self) -> dict[str, Any]:
        """Leitura do livro (chamar fora do laço, em `asyncio.to_thread`)."""
        report = self.market.ledger_report()
        report["runs"] = self.market.ledger.runs(15)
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
        before = self.flags.flags
        after = await self.flags.set(market=market, dungeons=dungeons, gold_profit=gold_profit,
                                     brain=brain, brain_auto=brain_auto)  # fmt: skip
        if after.market != before.market:
            await self._store.add_event(
                "mercado", "Rotina de mercado " + ("ligada" if after.market else "desligada")
            )
            if after.market:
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
            if after.market:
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
        self.market.close()
