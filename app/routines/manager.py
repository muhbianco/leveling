"""As rotinas de um slot juntas: as chaves, os laços e o que o painel mostra. Mercado e masmorras
dividem a mesma tela do jogo: um lock serializa os passos de tela, e a masmorra pausa o mercado
enquanto gasta chave. O cérebro (F5) roda à parte: não usa a tela, só lê o livro e o feed.

Desde 01/12 toda vaga tem a rotina de masmorras; mercado e cérebro só na vaga de MARKET_EMAILS
(`market is None` nas outras). Só uma vaga faz masmorra por vez (`DungeonTurn`). As cartas (20/12)
também usam a tela, como a mina: toda vaga tem a rotina."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any, Literal, NamedTuple

from app.brain.runner import BrainRunner
from app.market.ledger import Ledger
from app.market.runner import MarketRunner
from app.routines.cards import CardRunner
from app.routines.dungeons import DungeonRunner
from app.routines.flags import Flags, FlagStore
from app.routines.mine import PORTAL_NAMES, MineRunner
from app.routines.turn import DungeonTurn
from app.state import StateStore

logger = logging.getLogger(__name__)

CpuTier = Literal["rotina", "masmorra"]
ORE_NAMES = {"cristal": "cristal bruto", "ambar": "âmbar", "rubra": "rubra", "lunar": "lunar"}


class _MineArgs(NamedTuple):
    """As chaves da mina de um pedido (None = fica como está)."""

    red: bool | None = None
    hour: int | None = None
    blue: bool | None = None
    prio: Sequence[str] | None = None
    gold: bool | None = None
    gold_count: int | None = None
    gold_portal: str | None = None
    hostile: bool | None = None
    boss: bool | None = None


class RoutineUnavailable(Exception):
    """Chave de mercado, lucro em ouro ou cérebro numa vaga sem mercado."""


class KeeperOff(Exception):
    """Ligar rotina com o keeper desligado (dono, 02/12: desligou o keeper, tudo desliga junto)."""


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
        mine: MineRunner | None = None,
        cards: CardRunner | None = None,
    ) -> None:
        self.flags = flags
        self.cards = cards
        self.market = market
        self.dungeons = dungeons
        self.mine = mine
        self.brain = brain
        self.slot_id = slot_id
        self.ledger = ledger
        self._turn = turn or DungeonTurn()
        self._turn.register(slot_id, flags)
        self._store = store
        self.tasks: list[asyncio.Task[None]] = []
        store.on_power_off(self.keeper_off)

    @property
    def has_market(self) -> bool:
        return self.market is not None

    async def keeper_off(self) -> None:
        """Dono, 02/12: "quando eu desligar o jogo, tudo precisa desligar junto". O keeper
        desligado (pelo painel, por erro ou porque a conta entrou em outro aparelho) desliga
        mercado, masmorras, cérebro e o aplicar sozinho; religar cada um é do dono. A moeda do
        lucro (ouro ou cristal) é escolha, não rotina: fica como está. Também no boot, para o
        arquivo que ficou com rotina ligada e o keeper desligado (o de antes desta regra)."""
        before = self.flags.flags
        names = [name for name, on in (("mercado", before.market), ("masmorras", before.dungeons),
                                       ("mina vermelha", before.mine),
                                       ("mina azul", before.mine_blue),
                                       ("mina com dourado", before.mine_gold),
                                       ("cartas", before.cards),
                                       ("cérebro", before.brain),
                                       ("aplicar sozinho", before.brain_auto)) if on]  # fmt: skip
        try:
            # Sempre pelo lock das chaves, mesmo com tudo desligado na leitura acima: uma rotina
            # sendo gravada como ligada agora termina antes, e esta desliga depois. Sem mudança, o
            # FlagStore não grava.
            await self.flags.set(market=False, dungeons=False, brain=False, brain_auto=False,
                                 mine=False, mine_blue=False, mine_gold=False,
                                 cards=False)  # fmt: skip
        except OSError as exc:
            # Sem gravar, as chaves seguem ligadas na memória; nada roda com o jogo fechado.
            logger.warning("slot %s: routines not switched off: %s", self.slot_id,
                           type(exc).__name__)  # fmt: skip
            return
        if not names:
            return
        if self.brain is not None:
            self.brain.wake()
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " e " + names[-1]
        await self._store.add_event("desligado", f"Rotinas desligadas junto com o keeper: {listed}")

    def _refuse_if_off(self, switching_on: bool) -> None:
        if switching_on and not self._store.power.desired_on:
            raise KeeperOff

    def start(self, on_end: Any) -> None:
        runners: list[tuple[str, Any]] = [("dungeons", self.dungeons)]
        if self.mine is not None:
            runners.append(("mine", self.mine))
        if self.cards is not None:
            runners.append(("cards", self.cards))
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
        # Na mina vermelha (08/12) o passo de cada segundo precisa do jogo desenhando: a vaga sobe
        # como na masmorra enquanto o herói está lá.
        mining = self.mine is not None and self.mine.active
        if self.market is not None:
            return "rotina" if flags.market or turn or mining else None
        return "masmorra" if turn or mining else None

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
            "mine": flags.mine,
            "mine_hour": flags.mine_hour,
            "mine_blue": flags.mine_blue,
            "mine_prio": list(flags.mine_prio),
            "mine_gold": flags.mine_gold,
            "mine_gold_count": flags.mine_gold_count,
            "mine_gold_portal": flags.mine_gold_portal,
            "mine_hostile": flags.mine_hostile,
            "mine_boss": flags.mine_boss,
            "cards": flags.cards,
            "cards_target": flags.cards_target,
        }
        payload["dungeons"] = self.dungeons.status()
        payload["mine"] = None if self.mine is None else self.mine.status()
        payload["cards"] = None if self.cards is None else self.cards.status()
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
        mine: bool | None = None,
        mine_hour: int | None = None,
        mine_blue: bool | None = None,
        mine_prio: Sequence[str] | None = None,
        mine_gold: bool | None = None,
        mine_gold_count: int | None = None,
        mine_gold_portal: str | None = None,
        mine_hostile: bool | None = None,
        mine_boss: bool | None = None,
        confirm_leave: bool = False,
        cards: bool | None = None,
        cards_target: str | None = None,
    ) -> None:
        """Sobe `RoutineUnavailable` (chave só de mercado numa vaga sem ele, ou a mina sem a
        rotina), `KeeperOff` (ligar rotina com o keeper desligado), `DungeonBusy` (masmorra com
        a vez de outra vaga) ou `MineLeaveAsk` (desligar a chave do bilhete em andamento sem
        `confirm_leave`) sem mudar nada. Desligar rotina, escolher a moeda do lucro, a hora da
        mina, os minérios, quantos dourados (e onde), o modo na Praça e a Fornalha valem sempre.

        Dono, 19/12: "O keeper nunca sai de uma mineração. Se a flag for desligada durante a
        mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de mineração". Com
        `confirm_leave`, a mina sai do bilhete e o resto dele se perde."""
        if self.market is None and any(
            v is not None for v in (market, gold_profit, brain, brain_auto)
        ):
            raise RoutineUnavailable
        mine_args = _MineArgs(mine, mine_hour, mine_blue, mine_prio, mine_gold, mine_gold_count,
                              mine_gold_portal, mine_hostile, mine_boss)  # fmt: skip
        if self.mine is None and any(v is not None for v in mine_args):
            raise RoutineUnavailable
        card_args = (cards, cards_target)
        if self.cards is None and any(v is not None for v in card_args):
            raise RoutineUnavailable
        switching_on = any(v is True for v in (market, dungeons, brain, brain_auto, mine,
                                               mine_blue, mine_gold, cards))  # fmt: skip
        self._refuse_if_off(switching_on)
        before = self.flags.flags
        live = self.mine.live_flag() if self.mine is not None else None
        turning_off = {"mine": mine is False and before.mine,
                       "mine_blue": mine_blue is False and before.mine_blue,
                       "mine_gold": mine_gold is False and before.mine_gold}  # fmt: skip
        if self.mine is not None and live is not None and turning_off.get(live):
            if not confirm_leave:
                raise self.mine.leave_ask()
            # Antes da chave: a mina vê a chave desligada já com a saída confirmada.
            self.mine.allow_leave()
        if dungeons and not before.dungeons:
            async with self._turn.claim(self.slot_id):
                after = await self._set(market, dungeons, gold_profit, brain, brain_auto,
                                        mine_args, card_args)  # fmt: skip
        else:
            after = await self._set(market, dungeons, gold_profit, brain, brain_auto, mine_args,
                                    card_args)  # fmt: skip
        await self._announce(before, after)

    async def mine_now(self) -> None:
        """'Minerar agora' do painel. Sobe `RoutineUnavailable` (vaga sem a rotina da mina),
        `KeeperOff` ou `MineRefused` (com o motivo) sem mudar nada."""
        if self.mine is None:
            raise RoutineUnavailable
        self._refuse_if_off(True)
        await self.mine.request_now()

    async def _set(
        self,
        market: bool | None,
        dungeons: bool | None,
        gold_profit: bool | None,
        brain: bool | None,
        brain_auto: bool | None,
        mine: _MineArgs | None = None,
        cards: tuple[bool | None, str | None] = (None, None),
    ) -> Flags:
        # De novo depois da vez das masmorras (que espera): o keeper pode ter desligado nesse meio.
        # Desligando depois daqui, `keeper_off` entra no lock das chaves atrás desta gravação.
        m = mine or _MineArgs()
        self._refuse_if_off(any(v is True for v in (market, dungeons, brain, brain_auto, m.red,
                                                    m.blue, m.gold, cards[0])))  # fmt: skip
        return await self.flags.set(market=market, dungeons=dungeons, gold_profit=gold_profit,
                                    brain=brain, brain_auto=brain_auto, mine=m.red,
                                    mine_hour=m.hour, mine_blue=m.blue, mine_prio=m.prio,
                                    mine_gold=m.gold, mine_gold_count=m.gold_count,
                                    mine_gold_portal=m.gold_portal,
                                    mine_hostile=m.hostile, mine_boss=m.boss,
                                    cards=cards[0], cards_target=cards[1])  # fmt: skip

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
        mining = after.mine or after.mine_blue
        if (after.mine, after.mine_blue) != (before.mine, before.mine_blue) or (
            mining and after.mine_hour != before.mine_hour
        ):
            on = [
                name for name, lit in (("vermelho", after.mine), ("azul", after.mine_blue)) if lit
            ]
            portals = " e ".join(on)
            await self._store.add_event(
                "mina",
                f"Mina ligada (portal {portals}): viagem às {after.mine_hour:02d}:00"
                if mining
                else "Mina desligada",
            )
        gold = (after.mine_gold, after.mine_gold_count, after.mine_gold_portal)
        if gold != (before.mine_gold, before.mine_gold_count, before.mine_gold_portal):
            where = PORTAL_NAMES.get(after.mine_gold_portal, after.mine_gold_portal)
            await self._store.add_event(
                "mina",
                f"Mina com dourado ligada: {after.mine_gold_count} por dia no portal {where}, "
                "depois dos bilhetes do dia das chaves ligadas (sem dourado, compra com "
                "diamante)"
                if after.mine_gold
                else "Mina com dourado desligada",
            )
        if after.mine_hostile != before.mine_hostile:
            await self._store.add_event(
                "mina",
                "Mina vermelha no Hostil" if after.mine_hostile else "Mina vermelha no Pacífico",
            )
        if after.mine_boss != before.mine_boss:
            await self._store.add_event(
                "mina",
                "Mina vermelha: luta com a Fornalha Viva quando ela acordar (segue o banner, "
                "desvia dos golpes, pega os sacos)"
                if after.mine_boss
                else "Mina vermelha: sem luta com a Fornalha (os veios perto dela ficam de lado)",
            )
        if after.cards != before.cards:
            await self._store.add_event(
                "cartas",
                "Rotina de cartas ligada: "
                + (f"sobe a carta de {after.cards_target}" if after.cards_target
                   else "sobe a carta de ATK mais perto de subir")
                if after.cards
                else "Rotina de cartas desligada",
            )  # fmt: skip
        elif after.cards_target != before.cards_target:
            await self._store.add_event(
                "cartas",
                f"Cartas: a sombra escolhida agora é {after.cards_target}"
                if after.cards_target
                else "Cartas: sem escolha, sobe a carta de ATK mais perto de subir",
            )
        if self.cards is not None and (after.cards, after.cards_target) != (
            before.cards,
            before.cards_target,
        ):
            self.cards.wake()
        if after.mine_prio != before.mine_prio:
            prio = " · ".join(f"{i} {ORE_NAMES[o]}" for i, o in enumerate(after.mine_prio, 1))
            await self._store.add_event("mina", f"Mina: prioridade dos minérios: {prio}")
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
