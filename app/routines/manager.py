"""As rotinas de um slot juntas: as duas chaves, os dois laços e o que o painel mostra. Mercado e
masmorras dividem a mesma tela do jogo: um lock serializa os passos de tela, e a masmorra pausa o
mercado enquanto gasta chave."""

from __future__ import annotations

import asyncio
from typing import Any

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
    ) -> None:
        self.flags = flags
        self.market = market
        self.dungeons = dungeons
        self._store = store
        self.tasks: list[asyncio.Task[None]] = []

    def start(self, slot_id: int, on_end: Any) -> None:
        for name, runner in (("market", self.market), ("dungeons", self.dungeons)):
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
        }
        payload["dungeons"] = self.dungeons.status()
        return payload

    def ledger_report(self) -> dict[str, Any]:
        report = self.market.ledger_report()
        report["runs"] = self.market.ledger.runs(15)
        return report

    async def set_flags(
        self, market: bool | None, dungeons: bool | None, gold_profit: bool | None = None
    ) -> None:
        before = self.flags.flags
        after = await self.flags.set(market=market, dungeons=dungeons, gold_profit=gold_profit)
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

    def close(self) -> None:
        self.market.close()
