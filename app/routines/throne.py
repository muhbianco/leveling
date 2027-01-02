"""Rotina do Trono da Tormenta: o prêmio do dia de cada chefe conhecido, sozinho.

Dono, 01/01: "pega tudo que vc aprendeu e vamos criar um patch pro keeper. é ele quem vai fazer
esse boss. vamos usar todo esses truques aprendemos aqui". A parte da página (a luta, as peças, os
talentos) está em `throne_ui`, com o que foi medido; aqui fica a viagem:

1. Com a chave ligada e o prêmio do dia pendente (o jogo renova à meia-noite; quem diz se já foi é
   a tela do Trono), sai da caçada e guarda de onde saiu.
2. Status e árvore de talentos do chefe (dono: "pra hunt uso talento tree 1. pra esse boss, vamos
   usar talento tree 2. status é sempre o 2"). A troca só vale na cidade inicial.
3. Com o truque (dono: "sempre com esse truque"), anota as peças no arquivo ANTES de tirar, tira
   todas e entra. Sem os golpes do Arqueiro, ou com o truque desligado no painel, luta vestido.
4. A luta é do script da página; o keeper só olha. Perder não gasta nada: tenta de novo, e a última
   tentativa é sem as peças até o fim (dono: "coloca isso como fallback do keeper").
5. Veste as mesmas peças, uma a uma conferidas, volta os talentos da caçada e volta para ela. Sem
   ganhar em nenhuma tentativa, desiste e desliga a própria chave (dono: "se fizer algumas tentivas
   e nao conseguir, o keeper precisa desistir. volta pra hunt e toogle desliga auto").

As peças são o que não pode dar errado: a lista fica no arquivo até a última conferência, e
qualquer caminho (queda do jogo, reinício do keeper, chave desligada no meio) passa por vestir de
volta antes de mais nada. Nunca responde AFK.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.reasons import explain
from app.routines.dungeon_ui import DungeonUI, HudState, HuntSpot, Result, spot_tab
from app.routines.flags import FlagStore
from app.routines.mine import brt_now
from app.routines.throne_ui import (
    KNOWN_BOSSES,
    SLOT_STATUS,
    SLOT_TALENTS,
    BossCard,
    FightView,
    Piece,
    ThroneUI,
    can_trick,
    read_piece,
)
from app.state import StateStore, utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

FLAG_OFF = "chave Trono da Tormenta desligada"
ASKED = "luta pedida agora no painel"
AFK = "o jogo perguntou se está aí (AFK): o robô não responde"
VICTORY, DEFEAT = "vitória", "derrota"
GEAR_MISSING = "faltou vestir uma peça"
LOST_SIGHT = "a luta sumiu da tela"
STALLED = "a contagem parou (alguém entrou no grupo, que nasce aberto)"
SWITCHED_OFF = "chave desligada no painel"
OTHERS_IN_GROUP = ("há outros jogadores no seu grupo do Trono, e eu só luto sozinho: "
                   "saia dele na tela do Trono, e eu começo")  # fmt: skip
HERO_BARE = "o herói está sem uma peça de combate"
# Finais em que outra tentativa em seguida não muda nada.
STOP_CAUSES = frozenset({AFK, GEAR_MISSING, LOST_SIGHT})
GATE_CHECK_S = 30.0
GROUP_CHECK_S = 5 * 60.0
# Prêmio já ganho e gente no grupo aberto: relê a tela de tempos em tempos, para o aviso do painel
# sumir quando o dono sair dele.
CROWD_CHECK_S = 30 * 60.0
# O jogo renova o prêmio à meia-noite (Brasília); uns minutos de folga para a tela virar também.
RENEW_SLACK_S = 5 * 60.0
# "Lutar agora" vale por este tempo (as masmorras ou a mina podem estar terminando).
NOW_S = 30 * 60.0
# Uma luta por plano, nesta ordem; perdidas todas, a rotina desiste e desliga a chave. O truque que
# não fecha já segue a luta comum, vestido, na mesma tentativa.
PLANS = ("truque", "truque", "pelado")
MAX_TRIES = len(PLANS)
# A viagem que acabou sem derrota (o jogo caiu, peça que não voltou): de novo daqui a pouco, e no
# limite também desiste.
RETRY_S = 10 * 60.0
MAX_TRIPS = 4
# O jogo leva ~12 s do botão à arena (contagem de 10 s no meio).
ENTER_WAIT_S = 75.0
# Um estranho no grupo para a contagem: sai dele e começa outro, até tantas vezes. O botão volta a
# "Começar" por um instante também quando ela acaba bem, daí esperar que ele fique.
ENTER_TRIES = 3
STALLED_S = 4.0
# O relógio da luta é de 11 min; as mecânicas param o relógio.
FIGHT_MAX_S = 20 * 60.0
# A arena sumiu sem a tela do fim (o jogo caiu e voltou na cidade).
GONE_S = 20.0
POLL_S = 0.5
# Com a hel1 cheia, um pedido à página pode estourar (30 s) no meio da luta. O script segue jogando
# sozinho; só tantos seguidos dizem que a tela se foi.
WATCH_MISSES = 4
# A viagem interrompida com o herói no Trono ou sem as peças: volta a ela logo.
RESUME_S = 2.0
LEAVE_CONFIRM_S = 15.0
RETURN_CONFIRM_S = 20.0
# Peça que não voltou: tenta de novo a cada tanto (as primeiras logo: a tela pode só ter demorado)
# e avisa. Depois de tantas, um lugar que o dono já ocupou com outra peça sai da conta.
GEAR_RETRY_S = 10 * 60.0
GEAR_SOON_S = 60.0
GEAR_SOON_TRIES = 2
GEAR_ROUNDS = 3
MAX_GEAR_TRIES = 6
# A volta para a caçada: tantas vezes, e depois é com o dono.
MAX_BACK_TRIES = 3
BACK_RETRY_S = 10.0
# Os acessórios da Mineração: sem um deles o herói caça; sem uma peça de combate, não.
ACCESSORIES = frozenset({"COLAR", "ANEL", "BRINCO"})
MEC_NAMES = {"mare": "Maré Alta", "perolas": "Pérola do Abismo", "valvulas": "Válvulas do Salão",
             "folego": "Último Fôlego", "tentaculos": "Tentáculos do Salão",
             "selo": "Selo da Tormenta", "disparo": "Disparo de Interrupção",
             "defesa": "Defesa Absoluta", "ponto": "Ponto Vulnerável", "ruptura": "Ruptura Arcana",
             "purificacao": "Purificação Divina", "investida": "Investida do Trovão",
             "tambor": "Tambor do Trovão", "fogueiras": "Fogueiras do Coliseu",
             "correntes": "Correntes da Fera", "tourada": "Tourada",
             "rochas": "Pedras da Arquibancada", "penas": "Penas do Vendaval",
             "rosa": "Rosa dos Ventos", "aneis": "Voo dos Anéis", "miragem": "Miragem da Rainha",
             "balanca": "Ilha na Balança", "circuito": "Circuito do Cristal",
             "polaridade": "Polaridade", "corda": "Corda de Raio", "encaixe": "Disco Partido",
             "pares": "Pares de Pedra"}  # fmt: skip
# Os golpes, como o jogo os chama (os do Tauron ele não nomeia: vai o nome de dentro dele).
BLOW_NAMES = {"arpao": "Arpão da Âncora", "cauda": "Giro da Cauda", "bolha": "Prisão de Bolha",
              "jato": "Jato de Água", "redemoinho": "Redemoinho do Mar",
              "chuva": "Chuva de Bolhas", "onda": "Onda Gigante", "estocada": "Estocada Tripla",
              "meialua": "Meia-Lua de Vento", "lancaceu": "Lança do Céu",
              "rasante": "Voo Rasante", "penas": "Penas de Ouro", "olho": "Olho do Furacão",
              "aguias": "Águias de Vento", "cortes": "Cortes Cruzados",
              "casulo": "Casulo de Asas", "punho": "Punho Foguete", "palmas": "Palma de Trovão",
              "espinhos": "Espinhos de Pedra", "raio": "Raio do Cristal", "maos": "Mãos de Pedra",
              "cerca": "Cerca Elétrica", "orbita": "Pedras em Órbita", "bola": "Bola de Pedra",
              "chao": "Chão Elétrico"}  # fmt: skip
PHASES = {"nu": "sem as peças, até o primeiro dano", "espera": "sem as peças, só desviando",
          "pronto": "esperando os golpes voltarem da recarga",
          "vestir": "vestindo as peças", "estouro": "gastando os golpes",
          "final": "gastando os golpes", "cozinha": "batendo sem as peças",
          "normal": "luta comum"}  # fmt: skip


class ThroneRefused(Exception):
    """'Lutar agora' recusado: o motivo vai para o painel."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class ThroneStatus:
    state: str = "parado"
    reason: str = ""
    since: str = ""
    phase: str = ""
    boss: str = ""
    hp: int = 0
    max_hp: int = 0
    mecs: list[dict[str, Any]] = field(default_factory=list)
    stage: str = ""
    return_to: str = ""
    missing: list[str] = field(default_factory=list)  # peças que ainda não voltaram
    account: str = ""


def day_of(ts: float) -> str:
    """O dia do prêmio: vira à meia-noite de Brasília, com a folga."""
    return brt_now(ts - RENEW_SLACK_S).date().isoformat()


def next_boss(cards: list[BossCard], skip: Sequence[str] = ()) -> tuple[str | None, str]:
    """O chefe conhecido com prêmio hoje, na ordem da tela, ou por que não há. `skip`: os de que a
    rotina já desistiu hoje."""
    done = False
    for card in cards:
        name = next((n for n in KNOWN_BOSSES if n in card.text), None)
        if name is None or name in skip:
            continue
        if card.done:
            done = True
        elif not card.dark:
            return name, ""
    if done and skip:
        return None, f"o prêmio de hoje já foi (do {', '.join(skip)}, desisti por hoje)"
    return None, "o prêmio de hoje já foi" if done else "nenhum chefe que eu conheça na tela"


def fight_text(view: FightView, seconds: float) -> str:
    good = sum(1 for m in view.mecs if m.get("ok"))
    took = f"{int(seconds // 60)}:{int(seconds % 60):02d}"
    falls = view.stats.get("downs", 0)
    blows = Counter(BLOW_NAMES.get(b, b.capitalize()) for b in view.blows if b)
    why = ", ".join(f"{n}x {b}" if n > 1 else b for b, n in blows.items())
    return (f"{took}, {good} de {len(view.mecs)} mecânicas certas, "
            f"{falls} {'queda' if falls == 1 else 'quedas'}"
            f"{f' ({why})' if why else ''}")  # fmt: skip


class ThroneRunner:
    def __init__(
        self,
        settings: Settings,
        browser: Any,
        slot: Any,
        store: StateStore,
        feed: MarketFeed,
        flags: FlagStore,
        ui_lock: asyncio.Lock,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        path: Path | None = None,
        listed_hunter: bool = True,
        account: Callable[[], str] | None = None,
        busy_with: Callable[[], str | None] = lambda: None,
    ) -> None:
        self._settings = settings
        self._slot = slot
        self._store = store
        self._feed = feed
        self._flags = flags
        self._ui_lock = ui_lock
        self._clock = clock
        self._sleep = sleep
        self._path = path
        self._listed_hunter = listed_hunter
        self._account = account
        self._busy_with = busy_with
        self._ui = ThroneUI(browser)
        self._hunt = DungeonUI(browser)
        self.state = ThroneStatus()
        self.active = False
        self._loaded = False
        self._wake = asyncio.Event()
        self._last_event = ""
        # O dia de cada conta do jogo: {"day", "done", "tries", "trips", "next_at", "last"}.
        self._days: dict[str, dict[str, Any]] = {}
        self._now_until: float | None = None
        self._restart = False
        # Por que a rotina desligou a própria chave (o painel mostra até alguém ligar de novo).
        self._gave_up = ""
        self._spot: HuntSpot | None = None
        # A viagem em andamento (sobrevive a reinício): a conta dela e o que falta desfazer.
        self._trip_account: str | None = None
        self._pieces: list[Piece] = []  # tiradas e ainda não conferidas de volta
        self._talents_back = 0  # a árvore do chefe está ativa: o número da que volta (0 = nenhuma)
        self._our_group = False  # o grupo de agora é nosso: sair dele no fim (fica aberto na lista)
        self._fought = False  # a tentativa chegou à arena (não entrar não conta como derrota)
        self._plan = ""  # o plano da luta de agora, até o script dela estar na página
        self._back_tries = 0  # voltas para a caçada que não deram certo nesta viagem
        self._undo_tries = 0  # vezes que a volta (peças, talentos, grupo) começou
        self._crowd_at = 0.0  # quando reler a tela, com gente no grupo do dono
        self._cause = ""  # como a viagem acabou, para os avisos da volta
        self._gear_tries = 0
        self._gear_at = 0.0

    # --- para as outras rotinas

    def pause_reason(self) -> str | None:
        """Para o mercado e a prioridade do desenho: a viagem inteira, também no instante em que um
        pedido estourou no meio da luta (o `active` cai até a retomada)."""
        if self.active or (self._trip_account is not None and self._base_gate() is None):
            return "pausado: o herói está no Trono da Tormenta"
        return None

    def busy_reason(self) -> str | None:
        """A mina, as masmorras e as cartas esperam, também com peça de combate por vestir: levar o
        herói sem a arma gastaria a chave ou o bilhete à toa."""
        if self.active:
            return "o herói está no Trono da Tormenta"
        if self._base_gate() is not None:
            return None
        if self._trip_account is not None:
            return "o Trono da Tormenta está terminando a viagem"
        return HERO_BARE if self._bare() else None

    def _bare(self) -> bool:
        return any(p.slot not in ACCESSORIES for p in self._pieces)

    async def request_now(self) -> None:
        """'Lutar agora' do painel. Sobe `ThroneRefused` com o motivo."""
        await self._load()
        reason = self._now_refusal()
        if reason is not None:
            raise ThroneRefused(reason)
        self._now_until = self._clock() + NOW_S
        self._fresh_day()
        await self._write()
        await self._event("Trono: luta pedida agora no painel")
        self._wake.set()

    def _now_refusal(self) -> str | None:
        if self.active or self._trip_account is not None:
            return "a luta já está em andamento"
        if not self._flags.flags.throne:
            return "ligue a chave Trono da Tormenta primeiro"
        gate = self._base_gate()
        if gate is not None:
            return gate
        day = self._day()
        if day["done"] and not day["skip"]:
            return f"{day['why'] or 'o prêmio de hoje já foi'}; renova à meia-noite"
        return None

    def _fresh_day(self) -> None:
        """Pedido do dono (a chave ligada de novo ou "Lutar agora"): as tentativas recomeçam, também
        com os chefes de que a rotina tinha desistido. Quem diz o que já foi é a tela do Trono."""
        self._day().update(done=False, why="", skip=[], tries=0, trips=0, next_at=0.0)

    def wake(self, switched_on: bool = False) -> None:
        """`switched_on`: o dono ligou a chave agora, e as tentativas do dia recomeçam."""
        self._restart = self._restart or switched_on
        self._wake.set()

    # --- o laço

    async def run(self) -> None:
        while True:
            self._wake.clear()
            delay = await self.tick()
            nap = asyncio.ensure_future(self._sleep(delay))
            wake = asyncio.ensure_future(self._wake.wait())
            try:
                await asyncio.wait({nap, wake}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                nap.cancel()
                wake.cancel()

    async def tick(self) -> float:
        await self._load()
        await self._sync_account()
        gate = self._base_gate()
        if gate is not None:
            self.active = False
            await self._set("parado", gate)
            return GATE_CHECK_S
        try:
            if self._trip_account is not None:
                # Viagem nossa pela metade (o jogo caiu, o keeper reiniciou): termina antes de
                # tudo, com a chave ligada ou não. As peças primeiro.
                return await self._resume()
            if self._pieces:
                return await self._late_gear()
            if not self._flags.flags.throne:
                await self._set("parado", self._gave_up or FLAG_OFF)
                return GATE_CHECK_S
            self._gave_up = ""
            if self._restart:
                self._restart = False
                self._fresh_day()
            wait = self._wait_reason()
            if wait is not None:
                await self._set("esperando", wait)
                return GATE_CHECK_S
            busy = self._busy_with()
            if busy is not None:
                await self._set("esperando", f"{busy}; o Trono espera")
                return GATE_CHECK_S
            return await self._trip()
        except (PlaywrightError, TimeoutError, OSError) as exc:
            # OSError: o disco cheio não pode matar a rotina com o herói sem as peças.
            self.active = False
            await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
            return RESUME_S if self._trip_account is not None else GATE_CHECK_S

    def _base_gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "rotinas desligadas no servidor (MARKET_MODE=off)"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        if self._listed_hunter:
            hunter = self._feed.view.hunter
            if hunter is None:
                return "esperando o jogo dizer qual é o caçador"
            if hunter.casefold() not in self._settings.market_user_set:
                return f"o caçador {hunter} não está liberado"
        return None

    def _asked(self) -> bool:
        return self._now_until is not None and self._clock() < self._now_until

    def _day(self) -> dict[str, Any]:
        """O dia da conta de agora; a virada zera as tentativas e guarda a última luta."""
        today = day_of(self._clock())
        entry = self._days.get(self.state.account)
        if entry is None or entry.get("day") != today:
            was = entry or {}
            entry = {"day": today, "done": False, "tries": 0, "trips": 0, "next_at": 0.0,
                     "won": False, "skip": [], "last": was.get("last") or {},
                     "road": was.get("road") or {}}  # fmt: skip
            self._days[self.state.account] = entry
        return entry

    def _wait_reason(self) -> str | None:
        day = self._day()
        if day["done"]:
            crowd = day["road"].get("members", 0)
            if (crowd or not day["road"]) and self._clock() >= self._crowd_at:
                return None  # só para ler a tela de novo
            why = f"{day.get('why') or 'o prêmio de hoje já foi'}; renova à meia-noite"
            return f"{why}. {crowd_text(crowd)}" if crowd else why
        if self._asked():
            return None
        if self._clock() < day["next_at"]:
            at = brt_now(day["next_at"])
            return f"não ganhei ainda; tento de novo às {at:%H:%M}"
        return None

    # --- a viagem

    async def _trip(self) -> float:
        async with self._ui_lock:
            hud = await self._hunt.state()
            here = await self._ui.state()
            if not hud.afk and not here.afk and not here.in_throne:
                await self._clear()
                hud = await self._hunt.state()
        if hud.afk or here.afk:
            await self._set("parado", AFK)
            return GATE_CHECK_S
        if here.in_throne:
            await self._set("esperando", "o herói já está no Trono (não fui eu que entrei)")
            return GATE_CHECK_S
        if hud.in_mine or hud.in_arena or hud.in_dungeon:
            await self._set("esperando", "o herói está ocupado (mina, masmorra ou Coliseu)")
            return GATE_CHECK_S
        if hud.modals:
            await self._set("parado", f"modal aberto no jogo: {'; '.join(hud.modals)}")
            return GATE_CHECK_S
        if self._day()["trips"] >= MAX_TRIPS:
            # Viagens que nem chegaram ao fim (o jogo caindo no meio de todas).
            await self._give_up("a viagem não terminou", self._day())
            return 1.0
        # Marcada antes de tentar: com o prêmio já ganho, uma tela que não abre não é reaberta a
        # cada 30 s até a meia-noite.
        self._crowd_at = self._clock() + CROWD_CHECK_S
        # Antes de tirar o herói da caçada: o jogo diz se ainda há prêmio hoje.
        async with self._ui_lock:
            opened, cards, stage, members = await self._ui.read_panel()
        if not opened.ok:
            if not self._day()["done"]:
                await self._set("erro", f"tela do Trono: {explain(opened.why)}")
            return GATE_CHECK_S
        day = self._day()
        crowd = members if members > 1 and not self._our_group else 0
        day["road"] = {"day": day["day"], "at": utcnow_iso(), "members": crowd, "bosses": [
            {"name": c.name, "stage": c.stage, "won": c.won, "total": c.total, "done": c.done,
             "dark": c.dark} for c in cards]}  # fmt: skip
        boss, why = next_boss(cards, day["skip"])
        if boss is None:
            self._now_until = None
            told = day["done"]
            day.update(done=True, why=why)
            await self._write()
            if not told:
                await self._event(f"Trono: {why}")
            await self._set("esperando", self._wait_reason() or why)
            return GATE_CHECK_S
        if day["done"]:
            # A releitura achou prêmio (num grupo alheio o jogo fecha os outros chefes): é dia de
            # luta.
            day.update(done=False, why="")
        if crowd:
            # O grupo é do dono (ou ficou aberto de uma luta dele, e entrou gente): sem tirar o
            # herói da caçada à toa, nem contar como tentativa.
            await self._set("esperando", OTHERS_IN_GROUP)
            return GROUP_CHECK_S
        # A tela do Trono levou segundos: as masmorras podem ter pego o herói nesse meio.
        busy = self._busy_with()
        if busy is not None:
            await self._set("esperando", f"{busy}; o Trono espera")
            return GATE_CHECK_S
        self.active = True
        self._back_tries, self._undo_tries, self._cause = 0, 0, ""
        self.state.boss, self.state.stage = boss, stage
        self._trip_account = self.state.account
        self._now_until = None
        self._day()["trips"] += 1
        if hud.in_hunt and not await self._leave_hunt():
            self.active = False
            self._day()["next_at"] = self._clock() + GATE_CHECK_S * 10
            if self._spot is None:
                self._trip_account = None
            self._cause = "não consegui sair da caçada"
            await self._write()
            return GATE_CHECK_S if self._spot is None else BACK_RETRY_S
        await self._write()
        await self._ready()
        won, cause = False, "sem luta"
        day = self._day()
        while day["tries"] < MAX_TRIES:
            self._fought = False
            won, cause = await self._fight_once(boss, day["tries"])
            # Não entrar (um estranho no grupo, o jogo recusou) não é derrota: tentar de novo já dá
            # no mesmo, e a viagem conta (`MAX_TRIPS`).
            if won or not self._fought or cause in STOP_CAUSES:
                break
            day["tries"] += 1
            await self._write()
            if not self._flags.flags.throne:
                # Desligada no meio: a luta terminou, e não há outra (é o que o painel diz).
                cause = SWITCHED_OFF
                break
        return await self._finish(won, cause)

    async def _clear(self) -> None:
        """Fecha o que o jogo abriu por cima (o aviso do evento depois de recarregar, a ficha de
        uma sombra): com uma janela na frente a bolsa e o painel do Trono não abrem."""
        closed = [*(await self._ui.clear()).detail]
        closed += (await self._hunt.close_modals(esc=self._slot.viewers == 0)).detail
        if closed:
            await self._event(f"Trono: janelas do jogo: {'; '.join(closed)}")

    async def _leave_hunt(self) -> bool:
        async with self._ui_lock:
            found, spot = await self._hunt.hunt_spot()
            await self._hunt.close_panel()
            if spot is None:
                logger.info("throne: current hunt not in the atlas (%s)", found.why)
                spot = HuntSpot("", "", "")
            await self._save_spot(spot)
            await self._set("rodando", f"saindo da {spot.where} para o Trono")
            left = await self._hunt.leave()
        tried = left.ok or left.why == "sem_sair"
        if not tried or not await self._wait_hud(lambda s: not s.in_hunt, LEAVE_CONFIRM_S):
            if not left.ok:  # com o clique aceito ele pode sair daqui a pouco: a volta fica
                await self._save_spot(None)
            await self._set("erro", "não consegui sair da caçada: "
                            + explain(left.why or "continua nela"))  # fmt: skip
            return False
        await self._event(f"Trono: saí da {spot.where} para a luta do dia; volto no fim")
        await self._sleep(2.0)
        return True

    async def _ready(self) -> None:
        """O Status e a árvore de talentos do chefe. Sem troca (fora de Seul, slot vazio) a luta
        segue com os de agora, e o aviso diz."""
        flags = self._flags.flags
        await self._slot_to(SLOT_STATUS, flags.status_slot)
        if not flags.throne_talent:
            return
        # Sem a árvore da caçada escolhida no painel, volta a que estava ativa.
        back = flags.hunt_talent
        for _ in range(3):
            if back:
                break
            async with self._ui_lock:
                back = await self._ui.active_slot(SLOT_TALENTS)
        if not back:
            # Trocar sem saber para onde voltar deixaria o herói caçando com a árvore do chefe.
            await self._event("Trono: não vi qual árvore de talentos está ativa; luto com ela")
            return
        if back != flags.throne_talent:
            # Gravado antes do clique: uma queda entre os dois não deixa o herói na árvore errada.
            self._talents_back = back
            await self._write()
        await self._slot_to(SLOT_TALENTS, flags.throne_talent)

    async def _slot_to(self, kind: str, want: int) -> bool:
        if not want:
            return True
        async with self._ui_lock:
            done = await self._ui.slot(kind, want)
        name = f"árvore de talentos {want}" if kind == SLOT_TALENTS else f"Status {want}"
        if not done.ok:
            said = f" ({done.detail[0]})" if done.detail else ""
            await self._event(f"Trono: não troquei para a {name}: {explain(done.why)}{said}")
        elif done.why == "trocou":
            await self._event(f"Trono: {name} ativa" if kind == SLOT_TALENTS
                              else f"Trono: {name} ativo")  # fmt: skip
        return done.ok

    async def _fight_once(self, boss: str, tries: int) -> tuple[bool, str]:
        """Uma luta, no plano da vez. Devolve se ganhou e como acabou."""
        self.state.mecs, self.state.hp, self.state.max_hp = [], 0, 0
        plan = PLANS[min(tries, len(PLANS) - 1)] if self._flags.flags.throne_trick else "normal"
        if plan != "normal":
            async with self._ui_lock:
                skills = (await self._ui.state()).skills
            if not can_trick(skills):
                plan = "normal"
                if tries == 0:
                    await self._event("Trono: sem os golpes do Arqueiro na barra, a luta é a comum")
        if plan == "pelado":
            await self._event("Trono: última tentativa, sem as peças até o fim")
        if plan != "normal" and not await self._undress():
            plan = "normal"
        if plan == "normal" and not await self._dress():
            return False, GEAR_MISSING
        await self._set("rodando", f"entrando na luta com o {boss} "
                        f"(tentativa {tries + 1} de {MAX_TRIES})")  # fmt: skip
        why = await self._enter(boss)
        if why:
            return False, f"não entrei: {why}"
        self._fought = True
        self._plan = plan
        return await self._watch(plan)

    async def _enter(self, boss: str) -> str:
        """Cria o grupo, começa e espera a arena. "" = entrou; senão, por que não."""
        why = ""
        for _ in range(ENTER_TRIES):
            try:
                async with self._ui_lock:
                    entered = await self._ui.start(boss, self._our_group)
            except (PlaywrightError, TimeoutError):
                self._our_group = True  # o pedido pode ter criado o grupo antes de estourar
                await self._write()
                raise
            if entered.note:  # sem ela o painel nem abriu: o grupo é de quem era
                self._our_group = entered.note == "nosso"
            await self._write()
            if not entered.ok:
                said = f" ({entered.detail[0]})" if entered.detail and entered.detail[0] else ""
                return f"{explain(entered.why)}{said}"
            if entered.detail and entered.detail[0]:
                self.state.stage = entered.detail[0]
            why = await self._wait_throne()
            if why != STALLED:
                break
        return why

    async def _wait_throne(self) -> str:
        deadline = self._clock() + ENTER_WAIT_S
        stalled: float | None = None
        misses = 0
        while self._clock() < deadline or misses:
            try:
                # A carga da arena é a hora mais pesada: um pedido que estoura aqui não é o fim.
                if (await self._ui.state()).in_throne:
                    return ""
                still = await self._ui.stalled()
            except (PlaywrightError, TimeoutError):
                misses += 1
                if misses >= WATCH_MISSES:
                    raise
                await self._sleep(1.0)
                continue
            misses = 0
            if not still:
                stalled = None
            elif stalled is None:
                stalled = self._clock()
            elif self._clock() - stalled >= STALLED_S:
                return STALLED
            await self._sleep(POLL_S)
        return "a arena não abriu"

    async def _watch(self, plan: str, keep: bool = False) -> tuple[bool, str]:
        """Põe o script da luta na página e olha até o fim. `keep`: se ele já está nesta luta, só
        segue de onde está."""
        placed = Result(False, "sem_quadro")
        for _ in range(5):
            try:
                placed = await self._ui.brain(plan, keep)
            except TimeoutError:
                placed = Result(False, "TimeoutError")
            if placed.ok:
                self._plan = ""
                break
            await self._sleep(1.0)
        if not placed.ok:
            await self._event(f"Trono: {explain(placed.why)}; o jogo luta sozinho no automático")
        started = self._clock()
        gone: float | None = None
        view = FightView(False)
        misses = 0
        while self._clock() - started < FIGHT_MAX_S:
            try:
                now = await self._ui.watch()
                page = await self._ui.state()
            except (PlaywrightError, TimeoutError) as exc:
                misses += 1
                if misses >= WATCH_MISSES:
                    raise
                logger.warning("throne: fight not seen (%s), still going", type(exc).__name__)
                await self._sleep(1.0)
                continue
            misses = 0
            if now.ok:
                view = now
                await self._show(view)
            if page.afk:
                await self._ui.stop()
                return False, AFK
            if page.ended:
                seconds = self._clock() - started
                await self._ui.stop()
                await self._record(page.won, page.text, view, seconds)
                async with self._ui_lock:
                    await self._ui.close_end()
                return page.won, VICTORY if page.won else DEFEAT
            if page.in_throne:
                gone = None
            elif gone is None:
                gone = self._clock()
            elif self._clock() - gone > GONE_S:
                await self._ui.stop()
                return False, LOST_SIGHT
            await self._sleep(POLL_S)
        await self._ui.stop()
        return False, "a luta não acabou no tempo"

    async def _show(self, view: FightView) -> None:
        s = self.state
        s.hp, s.max_hp, s.phase = view.hp, view.max_hp, PHASES.get(view.phase, view.phase)
        s.mecs = [dict(m) for m in view.mecs]
        await self._set("rodando", f"lutando com o {s.boss}: {s.phase}")

    async def _record(self, won: bool, text: str, view: FightView, seconds: float) -> None:
        summary = fight_text(view, seconds)
        wrong = [MEC_NAMES.get(str(m.get("c")), str(m.get("c"))) for m in view.mecs
                 if not m.get("ok")]  # fmt: skip
        last = {"won": won, "stage": self.state.stage, "boss": self.state.boss,
                "text": text, "summary": summary, "wrong": wrong, "why": view.why,
                "at": utcnow_iso()}  # fmt: skip
        self._day()["last"] = last
        await self._write()
        logger.info("throne fight: ping %s ms, the screen %s ms behind, a frame each %s ms "
                    "(%s drawn), %s falls, %s rolls", view.stats.get("ping"),
                    view.stats.get("view"), view.stats.get("frame"), view.stats.get("cost"),
                    view.stats.get("downs"), view.stats.get("rolls"))  # fmt: skip
        for line in view.log:
            logger.info("throne fight: %s", line)
        if view.err:
            logger.warning("throne fight script: %s", view.err)
        where = f"{self.state.boss} ({self.state.stage})" if self.state.stage else self.state.boss
        head = f"Trono: venci o {where}" if won else f"Trono: perdi para o {where}"
        tail = f"; erradas: {', '.join(wrong)}" if wrong else ""
        if view.why:
            tail += f"; o truque não fechou ({explain(view.why)}), e a luta seguiu a comum"
        # O jogo lista o prêmio na tela do fim.
        prize = f". {text}" if won and text else ""
        await self._event(f"{head} em {summary}{tail}{prize}")

    async def _finish(self, won: bool, cause: str) -> float:
        day = self._day()
        # Quem diz que o dia acabou é a tela do Trono ("Vencido hoje"), na próxima olhada: com mais
        # de um chefe conhecido, ela manda para o seguinte.
        day["next_at"] = 0.0 if won else self._clock() + RETRY_S
        if won:
            day.update(tries=0, trips=0, won=True)
        await self._write()
        # AFK não é derrota: a viagem espera o aviso sair, sem contar nada.
        lost = not won and cause not in (AFK, SWITCHED_OFF) and self._flags.flags.throne
        if lost and (day["tries"] >= MAX_TRIES or day["trips"] >= MAX_TRIPS):
            if day["won"]:
                # Outro chefe já caiu hoje: a chave serve, este é que não deu. Amanhã, de novo.
                boss = self.state.boss
                day.update(tries=0, trips=0, next_at=0.0, skip=[*day["skip"], boss])
                await self._write()
                await self._event(f"Trono: o {boss} não caiu hoje ({cause}); tento de novo amanhã")
            else:
                await self._give_up(cause, day)
        elif lost:
            await self._event(f"Trono: {cause}; tento de novo em {RETRY_S / 60:.0f} min")
        return await self._wrap_up(cause)

    async def _give_up(self, cause: str, day: dict[str, Any]) -> None:
        """Nenhuma tentativa deu certo: desliga a própria chave. A volta (as peças, os talentos e a
        caçada) vem em seguida, com ela já desligada."""
        n = day["tries"]
        fights = f"{n} {'luta' if n == 1 else 'lutas'} sem ganhar" if n else "não deu"
        self._gave_up = (
            f"desisti: {fights} (a última: {cause}). Desliguei a chave; ligue de novo para tentar"
        )
        try:
            await self._flags.set(throne=False)
        except OSError as exc:  # as peças vêm antes: a chave desliga na próxima
            logger.warning("throne: switch not saved: %s", type(exc).__name__)
        await self._event(f"Trono: {self._gave_up}")

    async def _resume(self) -> float:
        """A viagem ficou pela metade. Ainda na arena: a luta segue (sem as peças, o script as
        veste). Fora dela: veste, volta os talentos e a caçada."""
        # Antes do primeiro pedido à página, que pode estourar também: o mercado segue pausado.
        self.active = True
        here = await self._ui.state()
        if here.afk:
            self.active = False
            await self._set("parado", AFK)
            return GATE_CHECK_S
        if here.ended:
            async with self._ui_lock:
                await self._ui.close_end()
        elif here.in_throne:
            await self._event("Trono: a luta estava em andamento; continuo nela")
            # O script nem chegou à página: começa pelo plano dela. Chegou: ele segue, se vivo.
            plan = self._plan or ("vestir" if self._pieces else "normal")
            won, cause = await self._watch(plan, keep=True)
            if cause == DEFEAT:
                self._day()["tries"] += 1
            return await self._finish(won, cause)
        return await self._wrap_up(self._cause or "viagem retomada")

    async def _wrap_up(self, cause: str) -> float:
        """Desfaz tudo: as peças, os talentos, o grupo e a volta para a caçada. A viagem só acaba
        quando a volta acaba: um pedido que estoure aqui é retomado de onde parou."""
        if cause == AFK:
            self.active = False
            await self._set("parado", AFK)
            return GATE_CHECK_S
        self._cause = cause
        dressed = await self._dress()
        # Um pedido que estoura aqui é retomado, mas não para sempre: a caçada vale mais.
        self._undo_tries += 1
        tired = self._undo_tries > MAX_BACK_TRIES
        if self._talents_back and tired:
            await self._event(f"Trono: volte a árvore de talentos {self._talents_back} na mão")
            self._talents_back = 0
        if self._talents_back:
            # Uma tentativa por viagem: fora de Seul não adianta repetir, e o aviso já saiu.
            await self._slot_to(SLOT_TALENTS, self._talents_back)
            await self._slot_to(SLOT_STATUS, self._flags.flags.status_slot)
            self._talents_back = 0
        if self._our_group:
            # O grupo segue aberto na lista do jogo depois da luta: com um estranho nele, a de
            # amanhã não começaria.
            left = Result(False, "nao_saiu_do_grupo")
            if not tired:
                async with self._ui_lock:
                    left = await self._ui.leave_group()
            self._our_group = False
            if not left.ok:
                await self._event(f"Trono: {explain(left.why)}; saia dele na tela do Trono")
        if not dressed and self._bare():
            # Sem uma peça de combate o herói cairia na caçada: fica na cidade, e as outras rotinas
            # esperam (`busy_reason`). A volta é do `_late_gear`, com a peça no corpo.
            self.active = False
            self._trip_account = None
            self._gear_tries = 0
            self._gear_at = self._clock() + GEAR_SOON_S
            await self._write()
            await self._set("erro", f"falta vestir {self._missing_text()}; o herói fica na cidade")
            return GATE_CHECK_S
        await self._write()
        return await self._go_back(self._spot, cause)

    async def _go_back(self, spot: HuntSpot | None, cause: str) -> float:
        """O botão do grupo primeiro, depois a caçada guardada (como a mina e as masmorras). Quem
        estava na cidade e não tem grupo caçando fica nela."""
        self.active = True
        here = await self._ui.state()
        if here.in_throne or here.ended:
            # A arena abriu atrasada (ou não fechou): é luta, não caçada, embora o jogo mostre nela
            # o mesmo "Sair". Quem cuida é a retomada.
            return BACK_RETRY_S
        await self._set("rodando", f"{cause}; voltando para a caçada")
        where, why = "", "não entrou"
        if self._back_tries < MAX_BACK_TRIES:
            # Conta antes: o pedido que estoura também é uma tentativa.
            self._back_tries += 1
            where, why = await self._ride(spot)
            if not where and spot is not None and self._back_tries < MAX_BACK_TRIES:
                await self._event(f"Trono: não voltei à caçada ({explain(why)}); tento de novo")
                return BACK_RETRY_S
        self._back_tries, self._cause = 0, ""
        self._trip_account = None
        self.active = False
        await self._save_spot(None)
        if where:
            await self._event(f"Trono: {cause}; voltei para a {where}")
            await self._set("esperando", f"de volta à {where}")
        elif spot is None:
            await self._set("esperando", f"{cause}; o herói está na cidade, como estava")
        else:
            told = f"não voltei para a caçada: {explain(why)}. Volte pela tela remota"
            await self._event(f"Trono: {cause}; {told}")
            await self._set("esperando", f"{cause}; {told}")
        return GATE_CHECK_S

    async def _ride(self, spot: HuntSpot | None) -> tuple[str, str]:
        """Onde o herói ficou caçando, ou "" e por que não entrou."""
        if (await self._hunt.state()).in_hunt:
            return "caçada", ""  # o pedido que estourou tinha entrado, ou o dono o levou
        async with self._ui_lock:
            joined = await self._hunt.group_hunt()
        if joined.ok and await self._wait_hud(lambda s: s.in_hunt, RETURN_CONFIRM_S):
            return "caçada do grupo", ""
        # O clique aceito sem o herói entrar também traz um código ("entrou"), que não diz nada.
        why = "não entrou" if joined.ok else joined.why or "não entrou"
        if spot is None or not spot.op:
            return "", why
        async with self._ui_lock:
            back = await self._hunt.return_to_hunt(spot)
            await self._hunt.close_panel()
        if back.ok and await self._wait_hud(lambda s: s.in_hunt, RETURN_CONFIRM_S):
            return spot.where, ""
        return "", "não entrou" if back.ok else back.why or "não entrou"

    # --- as peças

    async def _undress(self) -> bool:
        """Anota as peças no arquivo e só então tira. False: a luta é com elas."""
        await self._set("rodando", "anotando e tirando as peças")
        async with self._ui_lock:
            read, pieces = await self._ui.read_gear()
            if not read.ok:
                await self._event(f"Trono: não li as peças ({explain(read.why)}); luto com elas")
                return False
            # Numa 2ª tentativa as de combate voltaram na luta e os acessórios não: a lista é a
            # da 1ª, com o que o herói vestir a mais.
            before = list(self._pieces)
            known = {p.slot for p in before}
            self._pieces = before + [p for p in pieces if p.slot not in known]
            if not self._pieces:
                return False
            if not await self._write():
                # Sem a lista no arquivo, um reinício no meio da luta deixaria o herói sem nada.
                self._pieces = before
                await self._event("Trono: não gravei a lista das peças (disco?); luto com elas")
                return False
            self.state.missing = [p.name for p in self._pieces]
            off = await self._ui.gear_off()
        if not off.ok:
            await self._event(f"Trono: {explain(off.why)}; luto com as peças")
            return False
        return True

    async def _dress(self) -> bool:
        """Veste as peças anotadas e confere uma a uma, e o corpo inteiro no fim. A que voltou sai
        da lista."""
        if not self._pieces:
            return True
        await self._set("rodando", "vestindo as peças de volta")
        wanted = list(self._pieces)
        for round_ in range(GEAR_ROUNDS):
            async with self._ui_lock:
                await self._clear()
                # O prazo estourado numa peça não pode impedir as outras, nem o aviso de que falta.
                if round_ == 0 and len(self._pieces) > len(ACCESSORIES):
                    with contextlib.suppress(TimeoutError):
                        await self._ui.gear_best()
                left: list[Piece] = []
                for piece in self._pieces:
                    try:
                        done = await self._ui.gear_piece(piece)
                    except TimeoutError:
                        done = Result(False, "TimeoutError")
                    if not done.ok:
                        logger.warning("throne: %s not back: %s", piece.name, done.why)
                        left.append(piece)
                if not left:
                    # A última olhada: o corpo todo de uma vez, com a lista do começo.
                    read, worn = await self._ui.read_gear()
                    names = {p.slot: p.name for p in worn}
                    left = [p for p in wanted if read.ok and names.get(p.slot) != p.name]
            self._pieces = left
            self.state.missing = [p.name for p in left]
            await self._write()
            if not left:
                self._gear_tries = 0
                return True
            await self._sleep(2.0)
        await self._event(f"Trono: ATENÇÃO, não consegui vestir {self._missing_text()}; está na "
                          "bolsa, e tento de novo")  # fmt: skip
        return False

    async def _late_gear(self) -> float:
        """Peça que faltou depois da viagem: tenta de novo de tempos em tempos, e com as de combate
        no corpo leva o herói de volta para a caçada de onde a viagem o tirou."""
        given_up = self._gear_tries >= MAX_GEAR_TRIES and not self._gave_up
        if given_up and not self._flags.flags.throne:
            # Tantas vezes depois, e a chave desligada pelo dono: a peça fica por conta dele.
            await self._event(f"Trono: deixo com você vestir {self._missing_text()}")
            self._pieces, self._gear_tries, self.state.missing = [], 0, []
            await self._save_spot(None)
            return 1.0
        if self._clock() < self._gear_at:
            return GATE_CHECK_S
        hud = await self._hunt.state()
        if hud.afk or hud.in_mine or hud.in_arena or hud.in_dungeon:
            return GATE_CHECK_S
        # Sem uma de combate as outras rotinas esperam por esta: esperar por elas seria um impasse.
        if not self._bare() and self._busy_with():
            return GATE_CHECK_S
        self.active = True
        self._gear_tries += 1
        soon = self._gear_tries < GEAR_SOON_TRIES
        self._gear_at = self._clock() + (GEAR_SOON_S if soon else GEAR_RETRY_S)
        try:
            dressed = await self._dress()
            if not dressed and self._gear_tries >= MAX_GEAR_TRIES:
                dressed = await self._taken_slots()
            if not dressed:
                hint = "; vista pela tela remota" if self._gear_tries >= MAX_GEAR_TRIES else ""
                await self._set("erro", f"falta vestir {self._missing_text()}{hint}")
                return GATE_CHECK_S
            await self._event("Trono: as peças que faltavam voltaram")
            if self._spot is not None:
                self._trip_account = self.state.account
                return await self._go_back(self._spot, "peças de volta")
        finally:
            self.active = False
        return 1.0

    async def _taken_slots(self) -> bool:
        """Depois de tantas tentativas, o lugar que o dono já ocupou (com outra peça, ou com a mesma
        já refinada) sai da conta. True: não falta mais nenhum."""
        async with self._ui_lock:
            read, worn = await self._ui.read_gear()
        if read.ok:
            taken = {p.slot for p in worn}
            self._pieces = [p for p in self._pieces if p.slot not in taken]
            self.state.missing = [p.name for p in self._pieces]
            await self._write()
        if not self._pieces:
            self._gear_tries = 0
        return not self._pieces

    def _missing_text(self) -> str:
        return ", ".join(p.name for p in self._pieces) or "nada"

    async def _wait_hud(self, done: Callable[[HudState], bool], seconds: float) -> bool:
        deadline = self._clock() + seconds
        looks = 0
        while self._clock() < deadline or looks < 3:  # uma olhada lenta não esgota o prazo sozinha
            if done(await self._hunt.state()):
                return True
            looks += 1
            await self._sleep(0.5)
        return False

    # --- o arquivo

    async def _save_spot(self, spot: HuntSpot | None) -> None:
        self._spot = spot
        self.state.return_to = spot.where if spot else ""
        await self._write()

    async def _sync_account(self) -> None:
        """A conta ativa da vaga mudou no painel: o dia passa a ser o dela. Com peça tirada da
        outra conta, a lista fica guardada para quando ela voltar."""
        if self._account is None:
            return
        key = await asyncio.to_thread(self._account)
        s = self.state
        if key == s.account:
            return
        old = s.account
        if self._pieces or self._trip_account is not None:
            self._days.setdefault(old, {})["pending"] = {
                "pieces": [asdict(p) for p in self._pieces], "talents": self._talents_back,
            }  # fmt: skip
        pending = self._days.get(key, {}).pop("pending", None) or {}
        s.account = key
        self._pieces = [p for raw in pending.get("pieces") or []
                        if (p := read_piece(raw)) is not None]  # fmt: skip
        self._talents_back = _tree(pending.get("talents"))
        self._our_group = False
        self._trip_account = key if self._pieces or self._talents_back else None
        s.missing = [p.name for p in self._pieces]
        self._gear_tries, self._gear_at = 0, 0.0
        self.active, self._now_until = False, None
        self._spot, s.return_to = None, ""
        await self._write()

    async def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self._path is None:
            return
        try:
            raw = json.loads(await asyncio.to_thread(self._path.read_text, encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        days = raw.get("accounts")
        if isinstance(days, dict):
            self._days = {str(k): _day_entry(v) for k, v in days.items() if isinstance(v, dict)}
        self.state.account = str(raw.get("account") or "")
        self.state.boss = str(raw.get("boss") or "")
        trip = raw.get("trip_account")
        self._trip_account = trip if isinstance(trip, str) else None
        self._pieces = [p for item in raw.get("pieces") or []
                        if (p := read_piece(item)) is not None]  # fmt: skip
        self.state.missing = [p.name for p in self._pieces]
        self._talents_back = _tree(raw.get("talents_back"))
        self._our_group = raw.get("our_group") is True
        self._gave_up = str(raw.get("gave_up") or "")
        until = raw.get("now_until")
        if isinstance(until, int | float) and until > self._clock():
            self._now_until = float(until)
        spot = raw.get("spot")
        if isinstance(spot, dict) and isinstance(spot.get("op"), str):
            self._spot = HuntSpot(spot["op"], str(spot.get("dif") or ""),
                                  str(spot.get("name") or spot["op"]),
                                  spot_tab(spot.get("tab")))  # fmt: skip
            self.state.return_to = self._spot.where

    async def _write(self) -> bool:
        """False: não gravou (disco cheio). Com o herói sem as peças a viagem segue com o que está
        na memória; só tirar as peças é que exige a lista no arquivo (`_undress`)."""
        if self._path is None:
            return True
        data = {"account": self.state.account, "accounts": self._days, "boss": self.state.boss,
                "trip_account": self._trip_account,
                "pieces": [asdict(p) for p in self._pieces], "talents_back": self._talents_back,
                "our_group": self._our_group, "gave_up": self._gave_up,
                "now_until": self._now_until,
                "spot": asdict(self._spot) if self._spot else None}  # fmt: skip
        try:
            await asyncio.to_thread(write_json_atomic, self._path, data)
        except OSError as exc:
            logger.warning("throne: file not written: %s", type(exc).__name__)
            return False
        return True

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()
            quiet = (self._last_event, FLAG_OFF, self._gave_up)
            if state in ("parado", "erro") and reason not in quiet:
                await self._event(f"Trono: {reason}")

    async def _event(self, message: str) -> None:
        self._last_event = message.removeprefix("Trono: ")
        try:
            await self._store.add_event("trono", message)
        except OSError as exc:
            logger.warning("throne: event not saved (%s): %s", type(exc).__name__, message)

    def _next_fight(self, day: dict[str, Any]) -> dict[str, str]:
        """A próxima luta do keeper: o chefe, o Desafio (o da vez, que o jogo já traz escolhido) e
        quando. {} enquanto a tela do Trono não foi lida."""
        road, today = day.get("road") or {}, day_of(self._clock())
        fresh = road.get("day") == today
        skip = day.get("skip") or [] if day.get("day") == today else []
        known = [b for b in road.get("bosses", []) if b["name"] in KNOWN_BOSSES and not b["dark"]]
        now = next((b for b in known if not (fresh and b["done"]) and b["name"] not in skip), None)
        boss = now or next(iter(known), None)
        if boss is None:
            return {}
        if not self._flags.flags.throne:
            when = "com a chave ligada"
        elif now is None:
            when = "depois da meia-noite"
        elif fresh and road.get("members"):
            when = "quando você sair do grupo do Trono"
        elif self._clock() < day.get("next_at", 0.0):
            when = f"às {brt_now(day['next_at']):%H:%M}"
        else:
            when = "assim que o herói estiver livre"
        return {"boss": boss["name"], "stage": boss["stage"], "when": when}

    def status(self) -> dict[str, Any]:
        out = asdict(self.state)
        out["active"] = self.active
        day = self._days.get(self.state.account, {})
        fresh = day.get("day") == day_of(self._clock())
        done = bool(day.get("done")) and fresh
        why = str(day.get("why") or "")
        out["done_today"] = done and (not why or why.startswith("o prêmio de hoje já foi"))
        out["today"] = (("prêmio ganho" if out["done_today"] else "nada a lutar hoje") if done
                        else "prêmio pendente")  # fmt: skip
        out["last"] = day.get("last") or {}
        out["road"] = day.get("road") or {}
        out["next"] = self._next_fight(day)
        out["now_refusal"] = self._now_refusal() if self._loaded else None
        for mec in out["mecs"]:
            mec["name"] = MEC_NAMES.get(str(mec.get("c")), str(mec.get("c")))
        return out


def crowd_text(members: int) -> str:
    return (f"No seu grupo do Trono há {members} pessoas: saia dele na tela do Trono, ou a próxima "
            "luta espera")  # fmt: skip


def read_road(raw: object) -> dict[str, Any]:
    """O progresso lido na tela, do arquivo; estranho = nenhum (a próxima olhada relê)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("bosses"), list):
        return {}
    bosses = []
    for b in raw["bosses"]:
        if not isinstance(b, dict):
            return {}
        bosses.append({"name": str(b.get("name") or ""), "stage": str(b.get("stage") or ""),
                       "won": _tree(b.get("won")), "total": _tree(b.get("total")),
                       "done": b.get("done") is True, "dark": b.get("dark") is True})  # fmt: skip
    return {"day": str(raw.get("day") or ""), "at": str(raw.get("at") or ""),
            "members": _tree(raw.get("members")), "bosses": bosses}  # fmt: skip


def _tree(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _day_entry(raw: dict[str, Any]) -> dict[str, Any]:
    tries, trips, next_at = raw.get("tries"), raw.get("trips"), raw.get("next_at")
    out = {"day": str(raw.get("day") or ""), "done": raw.get("done") is True,
           "why": str(raw.get("why") or ""), "won": raw.get("won") is True,
           "skip": [str(b) for b in raw.get("skip") or [] if b in KNOWN_BOSSES],
           "tries": tries if isinstance(tries, int) else 0,
           "trips": trips if isinstance(trips, int) else 0,
           "next_at": float(next_at) if isinstance(next_at, int | float) else 0.0,
           "last": raw["last"] if isinstance(raw.get("last"), dict) else {},
           "road": read_road(raw.get("road"))}  # fmt: skip
    if isinstance(raw.get("pending"), dict):
        out["pending"] = raw["pending"]
    return out
