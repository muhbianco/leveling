"""As rotinas de um slot juntas: as chaves, os laços e o que o painel mostra. Mercado e masmorras
dividem a mesma tela do jogo: um lock serializa os passos de tela, e a masmorra pausa o mercado
enquanto gasta chave. O cérebro (F5) roda à parte: não usa a tela, só lê o livro e o feed.

Desde 01/12 toda vaga tem a rotina de masmorras; mercado e cérebro só na vaga de MARKET_EMAILS
(`market is None` nas outras). Só uma vaga faz masmorra por vez (`DungeonTurn`). As cartas (20/12)
também usam a tela, como a mina: toda vaga tem a rotina. O Trono da Tormenta (01/01) idem."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import Any, Literal, NamedTuple

from app.brain.runner import BrainRunner
from app.draw import LightDraw
from app.market import currencies
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.market.materials import KEY_TARGET, STONE_KEEP_SHARE
from app.market.runner import MarketRunner
from app.routines.cards import CardRunner
from app.routines.dungeons import DungeonRunner
from app.routines.flags import RESUMABLE, Flags, FlagStore
from app.routines.mine import PORTAL_NAMES, MineRunner
from app.routines.throne import ThroneRunner
from app.routines.turn import DungeonBusy, DungeonTurn
from app.state import StateStore

logger = logging.getLogger(__name__)

CpuTier = Literal["rotina", "masmorra"]
ORE_NAMES = {"cristal": "cristal bruto", "ambar": "âmbar", "rubra": "rubra", "lunar": "lunar"}
# Como o evento chama cada chave de `RESUMABLE`.
ROUTINE_NAMES = {"market": "mercado", "materials": "chaves e pedras",
                 "dungeons": "masmorras",
                 "mine": "mina vermelha", "mine_blue": "mina azul",
                 "mine_gold": "mina com dourado", "cards": "cartas",
                 "throne": "Trono da Tormenta", "brain": "cérebro",
                 "brain_auto": "aplicar sozinho"}  # fmt: skip
_MARKET_ONLY = frozenset({"market", "materials", "brain", "brain_auto"})
_MINE_KEYS = frozenset({"mine", "mine_blue", "mine_gold"})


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


class _ThroneArgs(NamedTuple):
    """As chaves do Trono e dos talentos de um pedido (None = fica como está)."""

    on: bool | None = None
    trick: bool | None = None
    talent: int | None = None
    hunt_talent: int | None = None
    status_slot: int | None = None


class RoutineUnavailable(Exception):
    """Chave de mercado, lucro em ouro ou cérebro numa vaga sem mercado."""


class KeeperOff(Exception):
    """Ligar rotina com o keeper desligado (dono, 02/12: desligou o keeper, tudo desliga junto)."""


class CardsBusy(Exception):
    """Ligar as cartas com o herói na mina (ou na hora dela) ou numa masmorra (dono, 20/12: "não
    funciona se o heroi estiver fazendo masmorra ou mina")."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " e " + names[-1]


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
        throne: ThroneRunner | None = None,
        feed: MarketFeed | None = None,
        draw: LightDraw | None = None,
    ) -> None:
        self.flags = flags
        self.draw = draw
        self.throne = throne
        self.cards = cards
        self.feed = feed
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
        store.on_power_on(self.keeper_on)

    @property
    def has_market(self) -> bool:
        return self.market is not None

    async def keeper_off(self) -> None:
        """Dono, 02/12: "quando eu desligar o jogo, tudo precisa desligar junto". O keeper
        desligado (pelo painel, por erro ou porque a conta entrou em outro aparelho) desliga
        mercado, chaves e pedras, masmorras, mina, cartas, cérebro e o aplicar sozinho. A moeda
        do lucro (ouro ou cristal) é escolha, não rotina: fica como está. Também no boot, para o
        arquivo que ficou com rotina ligada e o keeper desligado (o de antes desta regra).

        Dono, 20/12: "quando a gente religar a flag central. é faça as flags religarem como
        estavam antes de desligar": as que estavam ligadas ficam em `resume` e `keeper_on` religa.
        Desligada de novo com tudo já desligado (só o motivo mudou) não apaga a lista."""
        before = self.flags.flags
        on = [key for key in RESUMABLE if getattr(before, key)]
        names = [ROUTINE_NAMES[key] for key in on]
        try:
            # Sempre pelo lock das chaves, mesmo com tudo desligado na leitura acima: uma rotina
            # sendo gravada como ligada agora termina antes, e esta desliga depois. Sem mudança, o
            # FlagStore não grava.
            await self.flags.set(market=False, dungeons=False, brain=False, brain_auto=False,
                                 mine=False, mine_blue=False, mine_gold=False,
                                 cards=False, materials=False, throne=False,
                                 resume=on if on else None)  # fmt: skip
        except OSError as exc:
            # Sem gravar, as chaves seguem ligadas na memória; nada roda com o jogo fechado.
            logger.warning("slot %s: routines not switched off: %s", self.slot_id,
                           type(exc).__name__)  # fmt: skip
            return
        if not names:
            return
        if self.brain is not None:
            self.brain.wake()
        await self._store.add_event("desligado", "Rotinas desligadas junto com o keeper: "
                                    f"{_listed(names)} (voltam quando ele religar)")  # fmt: skip

    async def keeper_on(self) -> None:
        """O keeper religou: as rotinas que ele desligou voltam como estavam (`resume`). A masmorra
        com a vez de outra vaga fica desligada (uma vaga por vez); o resto volta."""
        resume = self.flags.flags.resume
        if not resume:
            return
        want = {k for k in resume if not (
            (k in _MARKET_ONLY and self.market is None)
            or (k in _MINE_KEYS and self.mine is None)
            or (k == "cards" and self.cards is None)
            or (k == "throne" and self.throne is None)
        )}  # fmt: skip
        before = self.flags.flags
        left: list[str] = []

        def on(key: str) -> bool | None:
            return True if key in want else None

        try:
            if "dungeons" in want:
                try:
                    async with self._turn.claim(self.slot_id):
                        await self.flags.set(dungeons=True)
                except DungeonBusy as exc:
                    left.append(f"masmorras (a vez é da instância {exc.holder})")
            after = await self.flags.set(
                market=on("market"), materials=on("materials"), mine=on("mine"),
                mine_blue=on("mine_blue"), mine_gold=on("mine_gold"), cards=on("cards"),
                throne=on("throne"), brain=on("brain"), brain_auto=on("brain_auto"), resume=(),
            )  # fmt: skip
        except OSError as exc:
            logger.warning("slot %s: routines not switched back on: %s", self.slot_id,
                           type(exc).__name__)  # fmt: skip
            return
        back = [ROUTINE_NAMES[k] for k in RESUMABLE if getattr(after, k) and not getattr(before, k)]
        if back:
            await self._store.add_event("ligado", "Rotinas religadas como estavam: "
                                        f"{_listed(back)}")  # fmt: skip
        if left:
            await self._store.add_event("ligado", f"Ficou desligada: {_listed(left)}")
        await self._announce(before, after, quiet=True)

    def _refuse_if_off(self, switching_on: bool) -> None:
        if switching_on and not self._store.power.desired_on:
            raise KeeperOff

    def start(self, on_end: Any) -> None:
        runners: list[tuple[str, Any]] = [("dungeons", self.dungeons)]
        if self.mine is not None:
            runners.append(("mine", self.mine))
        if self.cards is not None:
            runners.append(("cards", self.cards))
        if self.throne is not None:
            runners.append(("throne", self.throne))
        if self.market is not None:
            runners.append(("market", self.market))
        if self.brain is not None:
            runners.append(("brain", self.brain))
        if self.draw is not None:
            runners.append(("draw", self.draw))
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
        # No Trono (01/01) o desvio é de décimos de segundo: o mesmo.
        mining = mining or (self.throne is not None and self.throne.pause_reason() is not None)
        if self.market is not None:
            return "rotina" if flags.market or turn or mining else None
        return "masmorra" if turn or mining else None

    def status(self) -> dict[str, Any]:
        flags = self.flags.flags
        idle: dict[str, Any] = {"state": "", "reason": ""}  # vaga sem mercado
        payload = idle if self.market is None else self.market.status()
        payload["has_market"] = self.market is not None
        if self.market is None and self.feed is not None:
            # Cartão de Moedas em toda vaga (dono, 21/12): o que o jogo desta vaga mandou. Sem
            # robô aqui, toda ordem no mercado é "à mão".
            payload["currencies"] = currencies.snapshot(self.feed.view, time.time())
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
            "materials": flags.materials,
            "throne": flags.throne,
            "throne_trick": flags.throne_trick,
            "throne_talent": flags.throne_talent,
            "hunt_talent": flags.hunt_talent,
            "status_slot": flags.status_slot,
            "light_draw": flags.light_draw,
            "resume": list(flags.resume),
        }
        payload["dungeons"] = self.dungeons.status()
        payload["mine"] = None if self.mine is None else self.mine.status()
        payload["cards"] = None if self.cards is None else self.cards.status()
        payload["throne"] = None if self.throne is None else self.throne.status()
        payload["draw"] = None if self.draw is None else self.draw.status()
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
        materials: bool | None = None,
        throne: bool | None = None,
        throne_trick: bool | None = None,
        throne_talent: int | None = None,
        hunt_talent: int | None = None,
        status_slot: int | None = None,
        light_draw: bool | None = None,
    ) -> None:
        """Sobe `RoutineUnavailable` (chave só de mercado numa vaga sem ele, ou a mina sem a
        rotina), `KeeperOff` (ligar rotina com o keeper desligado), `DungeonBusy` (masmorra com
        a vez de outra vaga), `CardsBusy` (cartas com o herói na mina ou numa masmorra) ou
        `MineLeaveAsk` (desligar a chave do bilhete em andamento sem `confirm_leave`) sem mudar
        nada. Desligar rotina, escolher a moeda do lucro, a hora da
        mina, os minérios, quantos dourados (e onde), o modo na Praça, a Fornalha e o desenho
        econômico valem sempre.

        Dono, 19/12: "O keeper nunca sai de uma mineração. Se a flag for desligada durante a
        mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de mineração". Com
        `confirm_leave`, a mina sai do bilhete e o resto dele se perde."""
        if self.market is None and any(
            v is not None for v in (market, gold_profit, brain, brain_auto, materials)
        ):
            raise RoutineUnavailable
        mine_args = _MineArgs(mine, mine_hour, mine_blue, mine_prio, mine_gold, mine_gold_count,
                              mine_gold_portal, mine_hostile, mine_boss)  # fmt: skip
        if self.mine is None and any(v is not None for v in mine_args):
            raise RoutineUnavailable
        card_args = (cards, cards_target)
        if self.cards is None and any(v is not None for v in card_args):
            raise RoutineUnavailable
        throne_args = _ThroneArgs(throne, throne_trick, throne_talent, hunt_talent, status_slot)
        if self.throne is None and any(v is not None for v in throne_args):
            raise RoutineUnavailable
        if self.draw is None and light_draw is not None:
            raise RoutineUnavailable
        switching_on = any(v is True for v in (market, dungeons, brain, brain_auto, mine,
                                               mine_blue, mine_gold, cards, materials,
                                               throne))  # fmt: skip
        self._refuse_if_off(switching_on)
        before = self.flags.flags
        if cards is True and not before.cards and self.cards is not None:
            busy = self.cards.start_refusal()
            if busy is not None:
                raise CardsBusy(busy)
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
                                        mine_args, card_args, materials, throne_args,
                                        light_draw)  # fmt: skip
        else:
            after = await self._set(market, dungeons, gold_profit, brain, brain_auto, mine_args,
                                    card_args, materials, throne_args, light_draw)  # fmt: skip
        await self._announce(before, after)

    async def mine_now(self) -> None:
        """'Minerar agora' do painel. Sobe `RoutineUnavailable` (vaga sem a rotina da mina),
        `KeeperOff` ou `MineRefused` (com o motivo) sem mudar nada."""
        if self.mine is None:
            raise RoutineUnavailable
        self._refuse_if_off(True)
        await self.mine.request_now()

    async def throne_now(self) -> None:
        """'Lutar agora' do Trono. Sobe `RoutineUnavailable`, `KeeperOff` ou `ThroneRefused` (com
        o motivo) sem mudar nada."""
        if self.throne is None:
            raise RoutineUnavailable
        self._refuse_if_off(True)
        await self.throne.request_now()

    async def _set(
        self,
        market: bool | None,
        dungeons: bool | None,
        gold_profit: bool | None,
        brain: bool | None,
        brain_auto: bool | None,
        mine: _MineArgs | None = None,
        cards: tuple[bool | None, str | None] = (None, None),
        materials: bool | None = None,
        throne: _ThroneArgs | None = None,
        light_draw: bool | None = None,
    ) -> Flags:
        # De novo depois da vez das masmorras (que espera): o keeper pode ter desligado nesse meio.
        # Desligando depois daqui, `keeper_off` entra no lock das chaves atrás desta gravação.
        m = mine or _MineArgs()
        t = throne or _ThroneArgs()
        self._refuse_if_off(any(v is True for v in (market, dungeons, brain, brain_auto, m.red,
                                                    m.blue, m.gold, cards[0], materials,
                                                    t.on)))  # fmt: skip
        return await self.flags.set(market=market, dungeons=dungeons, gold_profit=gold_profit,
                                    brain=brain, brain_auto=brain_auto, mine=m.red,
                                    mine_hour=m.hour, mine_blue=m.blue, mine_prio=m.prio,
                                    mine_gold=m.gold, mine_gold_count=m.gold_count,
                                    mine_gold_portal=m.gold_portal,
                                    mine_hostile=m.hostile, mine_boss=m.boss,
                                    cards=cards[0], cards_target=cards[1],
                                    materials=materials, throne=t.on, throne_trick=t.trick,
                                    throne_talent=t.talent, hunt_talent=t.hunt_talent,
                                    status_slot=t.status_slot,
                                    light_draw=light_draw)  # fmt: skip

    async def _announce(self, before: Flags, after: Flags, *, quiet: bool = False) -> None:
        """Os eventos de cada chave que mudou e o acordar das rotinas. `quiet` (a volta do keeper)
        só acorda: o evento "religadas como estavam" já disse o que voltou."""
        if quiet:
            if self.market is not None and (after.market or after.materials):
                self.market.wake()
            if self.cards is not None and after.cards:
                self.cards.wake()
            if self.throne is not None and after.throne:
                self.throne.wake()
            if self.brain is not None and after.brain:
                self.brain.wake()
            return
        if after.market != before.market:
            await self._store.add_event(
                "mercado", "Rotina de mercado " + ("ligada" if after.market else "desligada")
            )
            if after.market and self.market is not None:
                self.market.wake()
        if after.materials != before.materials:
            await self._store.add_event(
                "mercado",
                f"Chaves e pedras ligada: chaves até {KEY_TARGET} e Pedra à venda (fica "
                f"{STONE_KEEP_SHARE:.0%} na bolsa)"
                if after.materials
                else "Chaves e pedras desligada",
            )
            if after.materials and self.market is not None:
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
        if after.cards != before.cards and after.cards:
            await self._store.add_event(
                "cartas",
                "Cartas: começou a subir "
                + (f"a carta de {after.cards_target}" if after.cards_target
                   else "a carta de ATK mais perto de subir")
                + " (a chave desliga sozinha no fim)",
            )  # fmt: skip
        elif after.cards != before.cards:
            # Desligou no painel (o fim sozinho grava direto na chave, com o evento dele).
            await self._store.add_event("cartas", "Cartas: desligada no painel")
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
        if after.throne != before.throne:
            await self._store.add_event(
                "trono",
                "Trono da Tormenta ligado: a luta do dia de cada chefe que eu conheço, sozinho"
                if after.throne
                else "Trono da Tormenta desligado (a luta no meio termina, e as peças voltam)",
            )
            if self.throne is not None:
                self.throne.wake(switched_on=after.throne)
        if after.throne_trick != before.throne_trick:
            await self._store.add_event(
                "trono",
                "Trono: com o truque das peças (entra sem elas e veste no meio da luta)"
                if after.throne_trick
                else "Trono: luta comum, com as peças do começo ao fim",
            )
        builds = ("throne_talent", "hunt_talent", "status_slot")
        if any(getattr(after, k) != getattr(before, k) for k in builds):
            name = {0: "não troco", 1: "1", 2: "2"}
            await self._store.add_event(
                "trono",
                f"Talentos: no Trono, {name[after.throne_talent]}; na caçada, "
                f"{name[after.hunt_talent]}. Status: {name[after.status_slot]}",
            )
        if after.light_draw != before.light_draw:
            await self._store.add_event(
                "tela",
                "Desenho econômico ligado: com ninguém na tela remota, o jogo desenha menos"
                if after.light_draw
                else "Desenho econômico desligado: o jogo desenha tudo",
            )
            if self.draw is not None:
                self.draw.wake()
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
