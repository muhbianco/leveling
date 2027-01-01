"""Laço do mercado de um slot: lê (protocolo + navegação na tela), alimenta o livro, calcula o
plano, passa na trava e, com MARKET_MODE=live, executa (cancela, posta, reivindica o correio).
Com `shadow` só registra o que faria.

Só roda com tudo isto ao mesmo tempo (o resto do tempo fica parado e diz por quê no painel):
- MARKET_MODE diferente de `off` e o e-mail do slot em MARKET_EMAILS (decidido na montagem);
- a chave "rotina de mercado" ligada no painel (routines.json);
- a rotina de masmorras sem gastar chave agora (ela pausa o mercado: as duas usam a mesma tela);
- o caçador do jogo em MARKET_GAME_USERS e o supervisor jogando;
- sem AFK, modal desconhecido ou janela aberta no jogo (G10).
A tela remota aberta não pausa: o dono assiste por ela (pedido de 29/11).

Cadência (regra 15, como o dono explicou em 29/11): cada olhada fecha as janelas do jogo que o robô
não usa, abre o correio (reivindica tudo) e lê o book. Gatilho de movimento = carta no correio
(vendeu, comprou, venceu, voltou) ou ordem nova no book (repor, recomprar, vender lote): olha de
novo em 2 min. Nada disso = mercado parado: o intervalo dobra (2 -> 4 -> 8 -> 15 min). O topo do
book mexer sem pedir ação não conta como movimento, e reposicionar também não (30/11: cada
reposição chamava outra olhada em 2 min e as vendas iam e voltavam a noite inteira).
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import functools
import logging
import math
import sqlite3
import statistics
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.brain.advice import BrainKnobs
from app.config import Settings
from app.market import currencies, engine, guard, materials, model, pauses
from app.market.feed import MarketFeed
from app.market.ledger import (
    GOOD_LISTING,
    GOOD_REQUEST,
    Good,
    Ledger,
    Lot,
    LotState,
    Order,
    OrderStatus,
    SalePart,
    Trade,
    WalletPoint,
)
from app.market.modals import ModalInfo, ModalRules
from app.market.model import (
    Bought,
    BuyOrder,
    BuyOrderCanceled,
    BuyOrderCreated,
    BuyOrderFilled,
    ListingCanceled,
    ListingCreated,
    Side,
    Sold,
)
from app.market.pauses import Pause, PauseMeter
from app.market.study import MarketStudy
from app.market.ui import TAB_EXCHANGE, TAB_HISTORY, TAB_MINE, MarketUI, Page, StepResult
from app.policy import Phase
from app.reasons import explain, say
from app.routines.flags import FlagStore
from app.state import StateStore, utcnow_iso

logger = logging.getLogger(__name__)

GATE_CHECK_S = 30.0
DATA_WAIT_S = 15.0
CONFIRM_WAIT_S = 12.0
SCHEMA_GRACE_S = 60.0
SELL_WINDOW_S = 7 * 86_400.0
TREND_WINDOW_S = 3 * 86_400.0
DAY_S = 86_400.0
HOUR_S = 3_600.0
# Materiais (Pedra e chaves, 30/11): olha a cada 30 min, também quando o câmbio agiu (20/12).
MATERIALS_EVERY_S = 30 * 60.0
# Faltando chaves na bolsa (24/12): as baratas somem da vitrine em minutos, então a olhada delas vem
# a cada 10 min, sem esperar o ritmo do câmbio (2 a 15 min). A folga cobre a diferença entre o
# começo do ciclo e o da olhada: sem ela, a de 10 min podia cair um segundo antes da hora.
KEYS_EVERY_S = 10 * 60.0
MATERIALS_SLACK_S = 60.0
# Depois disto a olhada não começa outra ação de materiais (só termina o par já começado).
MATERIALS_ACT_S = 90.0
# Pilhas da mochila tentadas numa venda: a maior e as seguintes, se o jogo recusar a vinculada.
MAX_PILES = 3
# Antes da primeira olhada que sabe os preços (reinício, chave ligada agora), o ouro guardado é o
# máximo que as chaves usam: o câmbio roda antes delas e abriria compra nova com ele.
KEY_HOLD_MAX = materials.KEY_TARGET * materials.KEY_MAX
# Olhadas das chaves sem preço por mais que isto (a busca da Pedra falhando por horas, como em
# 01/12): o ouro guardado volta para o câmbio, senão ele pararia junto.
KEY_BLIND_S = 2 * 3600.0
# Quanto tempo o robô deixa de lado o que a tela recusou (cancelar um pedido, comprar um anúncio).
KEY_SKIP_S = 2 * 3600.0
# Pedido que não cancelou por algo que passa (jogo lento, limite de ações, pedido que acabou de
# fechar): a próxima olhada tenta de novo, sem pôr o pedido de lado por `KEY_SKIP_S`.
TRANSIENT = frozenset({"pedidos_sem_resposta", "prazo", "recusado"})
# Ordem do livro que não está mais no jogo (25/12): só conta sumida em duas olhadas separadas por
# isto, e o vencimento só prova alguma coisa com esta folga.
GONE_GAP_S = 60.0
EXPIRY_SLACK_S = 10 * 60.0
# Quanto esperar o Histórico dizer se a ordem que sumiu vendeu, e de quanto em quanto tempo repetir
# o aviso de um cancelamento que a tela segue recusando.
GONE_HISTORY_S = 30 * 60.0
CANCEL_WARN_S = 2 * 3600.0
# Quanto esperar a lista do correio depois do "Reivindicar".
MAIL_LIST_WAIT_S = 3.0
# Depois de um cancelamento, quanto esperar a lista nova de "Minhas vendas" (28/12): é ela que diz
# quanto a ordem já tinha trocado. O jogo a pede sozinho, logo depois de cancelar.
CLOSED_LIST_S = 3.0
# Pausas do mercado (25/12): onde o intervalo em andamento fica no livro, e o que o painel mostra.
PAUSE_META = "pausa"
PAUSE_DAYS = 7
PAUSES_SHOWN = 6
ORDER_LIMIT = 20  # pedidos de compra abertos por conta (MarketConfig.order_limit, laboratório)
# Estudo do mercado (08/12): a aba Histórico (últimas 100 vendas do mercado inteiro, ~3 s) entra na
# olhada a cada 10 min. `tape_reads.gap` diz se 100 vendas não bastaram entre duas leituras.
HISTORY_EVERY_S = 10 * 60.0
HISTORY_WAIT_S = 8.0
GROWTH = 2.0
# Post sem confirmação (estouro de tempo ou o jogo calado): o próximo ciclo procura a ordem em
# "Minhas vendas" e põe no livro. Folga para a hora de criação e prazo para esquecer.
ADOPT_SLACK_S = 30.0
ADOPT_FORGET_S = 600.0


class Slot(Protocol):
    """O que o mercado lê do supervisor do slot."""

    phase: Phase

    # Quantos estão na tela remota (02/12: com o dono vendo, janela e modal podem ser dele e não
    # fecham pelo Esc).
    @property
    def viewers(self) -> int: ...


class Browser(Page, Protocol):
    async def fetch_proto_bundle(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class Attempt:
    """Um post que pode ter entrado no jogo sem o robô saber."""

    side: Side
    diamonds: int
    gold: int
    lot_id: int | None
    pivot: bool
    at: float
    parts: tuple[tuple[int, int], ...] = ()
    origin: str | None = None


@dataclass
class RunnerState:
    state: str = "parado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    last_read_at: str | None = None
    next_read_at: float = 0.0
    interval_s: float = 0.0
    last_plan: list[dict[str, Any]] = field(default_factory=list)
    last_refused: list[dict[str, Any]] = field(default_factory=list)
    last_notes: list[str] = field(default_factory=list)
    last_done: list[str] = field(default_factory=list)
    untracked: list[dict[str, Any]] = field(default_factory=list)
    materials_notes: list[str] = field(default_factory=list)
    # Chaves e pedras (20/12): as referências da última olhada (preços, teto, piso, ouro guardado).
    materials_info: dict[str, Any] = field(default_factory=dict)
    # Hora (epoch) da última leitura da vitrine de Pedra e chaves; a revisão diária do cérebro
    # espera uma leitura feita depois das 09:00 (01/12: sem ela, a revisão saiu sem os materiais).
    materials_read_at: float | None = None
    last_mail_at: str | None = None
    mail_claims: int = 0
    best_ask: int | None = None
    best_bid: int | None = None
    trend_per_day: float | None = None


class MarketRunner:
    def __init__(
        self,
        settings: Settings,
        slot_id: int,
        browser: Browser,
        slot: Slot,
        store: StateStore,
        feed: MarketFeed,
        ledger: Ledger,
        flags: FlagStore,
        ui_lock: asyncio.Lock,
        paused_by: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rules: ModalRules | None = None,
        knobs: Callable[[float], BrainKnobs] | None = None,
        study: MarketStudy | None = None,
    ) -> None:
        self._settings = settings
        # Estudo do mercado (08/12): só grava o que a olhada já leu, mais a aba Histórico a cada
        # 10 min. Falha dele nunca para o trading: avisa uma vez e segue.
        self._study = study
        self._history_tried_at = 0.0
        self._history_off = False
        self._tape_at = 0.0
        self._study_warned = False
        # Ordens abertas no livro que o jogo não mostra mais (id -> desde quando), e os avisos de
        # cancelamento recusado que já saíram (id -> motivo e hora).
        self._missing: dict[int, float] = {}
        # Pausas (25/12, `pauses.py`): o intervalo desde a última olhada, o que impede de olhar
        # neste tique e por que a última tentativa falhou (a próxima é em 1 min, não é o timer).
        self._pause: PauseMeter | None = None
        self._blocked: str | None = None
        self._failed: str | None = None
        self._cancel_refused: dict[int, tuple[str, float]] = {}
        self._settled_told: set[int] = set()  # fechadas no livro e ativas no jogo, já avisadas
        self._gold_unsure = False  # nesta olhada, uma ordem cancelada segue aberta no livro
        self._slot_id = slot_id
        self._browser = browser
        self._slot = slot
        self._store = store
        self.feed = feed
        self.ledger = ledger
        self._flags = flags
        self._ui_lock = ui_lock
        self._paused_by = paused_by
        self._clock = clock
        self._sleep = sleep
        self._ui = MarketUI(browser, (rules or ModalRules()).as_arg)
        # Ajustes do cérebro em vigor (F5): botões do motor e das chaves; sem cérebro, o padrão.
        self._knobs = knobs or (lambda _now: BrainKnobs())
        # Modal desconhecido parando as olhadas agora (o cérebro lê) e desde quando.
        self.unknown_modals: tuple[ModalInfo, ...] = ()
        self.unknown_since: float | None = None
        self.state = RunnerState(interval_s=settings.market_min_interval_s)
        self._playing_since: float | None = None
        self._fetched_bundle = False
        self._last_signature = ""
        self._last_event = ""
        self._activity = False
        # Venda/compra que chegou pelo push entre uma olhada e outra (o `tick` consome os eventos
        # antes do ciclo, que zerava o `_activity`): a olhada seguinte conta como movimento.
        self._filled_between = False
        self._last_top: tuple[int | None, int | None] = (None, None)
        self._created: list[model.Listing] = []
        self._canceled: set[int] = set()
        self.data_wait_s = DATA_WAIT_S
        self.confirm_wait_s = CONFIRM_WAIT_S
        self._step = ""
        self._last_popups = ""
        # O mercado abriu pelo menu geral do jogo (dock escondido na luta do Coliseu): avisa uma
        # vez por luta, não a cada olhada.
        self._via_menu = False
        self._errors_in_row = 0
        self._uncertain: list[Attempt] = []
        self._owned = currencies.Owned()  # as ordens do robô no jogo (o resto é do dono)
        # Baixa de estoque (03/12): hora do correio desta olhada, se ele ficou limpo (nada para
        # reivindicar, ou reivindicou e o saldo chegou), e o cristal que faltava na olhada limpa
        # anterior (a baixa só sai com a falta vista em duas olhadas limpas).
        self._mail_at = 0.0
        self._mail_clean = False
        # Os avisos do correio (29/12): a carta que não sai avisa a cada 2 h; a que o jogo ainda não
        # deixa recolher, uma vez até o correio esvaziar.
        self._mail_stuck_told = -math.inf
        self._mail_held_told = False
        self._short_seen: int | None = None
        # Materiais: quando olhou por último, se o câmbio agiu nesta olhada, os pedidos criados e
        # cancelados que o jogo confirmou e o id de cada chave visto no protocolo (nome -> def_id).
        self._materials_at = 0.0
        self._rivals_at = 0.0
        self._rivals: dict[str, int] = {}
        # O que a tela recusou e quando: pedido que não cancela (o dono tem outro igual) e anúncio
        # que não deixa comprar. De lado por `KEY_SKIP_S`.
        self._stuck: dict[int, float] = {}
        self._refused: dict[int, float] = {}
        # Pedidos de chave clicados sem a confirmação do jogo (id da chave, preço, quantidade,
        # hora): se aparecem em "Meus pedidos", são do robô.
        self._asked: list[tuple[str, int, int, float]] = []
        # Chaves pagas que ainda podem estar no correio: contam para as 400 até chegarem à bolsa
        # (`_bag_seen` = a bolsa da última conferência) ou até um correio vazio.
        self._keys_mailed = 0
        self._bag_seen: int | None = None
        # Desde quando as olhadas das chaves não sabem os preços (None = a última soube).
        self._blind_since: float | None = None
        self._acted = False
        self._orders_created: list[BuyOrder] = []
        # Pedido cancelado -> o ouro que o jogo devolveu.
        self._orders_canceled: dict[int, int] = {}
        self._bought: list[Bought] = []
        self._key_ids: dict[str, str] = {}
        # Chaves primeiro (20/12): o ouro que ainda falta para as 400 chaves, da última olhada de
        # materiais; o câmbio não abre compra nova com ele.
        self._key_hold = KEY_HOLD_MAX

    @property
    def live(self) -> bool:
        return self._settings.market_mode == "live"

    # --- laço ------------------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            try:
                delay = await self.tick()
            except Exception:
                # O laço acaba aqui, como sempre; só a pausa do painel passa a dizer por quê.
                if self._pause is not None:
                    self._pause.mark(self._clock(), pauses.STOPPED)
                raise
            await self._sleep(delay)

    async def tick(self) -> float:
        meter = await self._pause_meter()
        self._blocked = None
        delay = await self._turn(meter)
        now = self._clock()
        # Com o timer correndo a espera é dele, mesmo impedido: não olharia de todo jeito. A falha
        # vale até a próxima tentativa, que pode já ter vencido (um passo travado leva 80 s).
        timing = now < self.state.next_read_at
        cause = (self._failed if timing else self._blocked or self._failed) or pauses.TIMER
        meter.mark(now, cause)
        if now - meter.saved_at >= pauses.SAVE_EVERY_S:
            await self._save_pause(meter)
        return delay

    async def _turn(self, meter: PauseMeter) -> float:
        now = self._clock()
        await self._consume_events()
        gate = self._gate()
        if gate is not None:
            self._playing_since = None
            self._blocked, reason = gate
            await self._set("parado", reason)
            return GATE_CHECK_S
        if self._playing_since is None:
            self._playing_since = now
        if self.feed.schema is None:
            await self._load_schema(now)
            if self.feed.schema is None:
                self._blocked = pauses.NO_DATA
                await self._set(
                    "esperando", self.feed.schema_error or "esperando o esquema do jogo"
                )
                return GATE_CHECK_S
        # O caçador vem do próprio jogo (estado do personagem no login), não do arquivo de segredos.
        hunter = self.feed.view.hunter
        if hunter is None:
            self._blocked = pauses.NO_DATA
            await self._set("esperando", "esperando o jogo dizer qual é o caçador")
            return GATE_CHECK_S
        if hunter.casefold() not in self._settings.market_user_set:
            self._blocked = pauses.NOT_ALLOWED
            await self._set("parado", f"o caçador {hunter} não está liberado para o mercado")
            return GATE_CHECK_S
        if self.feed.view.wallet is None:
            self._blocked = pauses.NO_DATA
            await self._set("esperando", "esperando o saldo")
            return GATE_CHECK_S
        if now < self.state.next_read_at:
            return min(GATE_CHECK_S, self.state.next_read_at - now)
        meter.mark(now, pauses.SCREEN)
        async with self._ui_lock:
            meter.mark(self._clock(), pauses.LOOKING)
            # A masmorra pode ter entrado enquanto este ciclo esperava a tela: confere de novo.
            gate = self._gate()
            if gate is not None:
                self._blocked, reason = gate
                await self._set("parado", reason)
                return GATE_CHECK_S
            self._failed = None
            try:
                await self._cycle(now)
            except (PlaywrightError, TimeoutError) as exc:
                self._failed = pauses.FAILED
                # Recarga, navegador fechado ou passo além do prazo: o próximo ciclo lê de novo
                # (e adota o post que tenha entrado sem confirmação) antes de agir.
                self._errors_in_row += 1
                n = self._errors_in_row
                tail = "" if n == 1 else f", {n}ª seguida"
                why = f"{explain(type(exc).__name__)}{tail}"
                await self._set("erro", f"ciclo interrompido em {self._step or '?'} ({why})")
                self.state.next_read_at = now + GATE_CHECK_S * 2
                return GATE_CHECK_S
            finally:
                if self._failed:
                    meter.mark(self._clock(), self._failed, spent=self._failed)
            self._errors_in_row = 0
        return GATE_CHECK_S

    # --- pausas (25/12): só medem; o ritmo das olhadas é o de sempre -----------------------------

    async def _pause_meter(self) -> PauseMeter:
        if self._pause is None:
            raw = None
            try:
                raw = await asyncio.to_thread(self.ledger.meta, PAUSE_META)
            except sqlite3.Error as exc:
                logger.warning("market pause read failed: %s", type(exc).__name__)
            self._pause = PauseMeter.load(raw, self._clock())
        return self._pause

    async def _save_pause(self, meter: PauseMeter, done: Pause | None = None) -> None:
        """Grava o intervalo em andamento e, se ela terminou, a pausa. Falhar aqui não para o
        mercado: é só a medida."""
        meter.saved_at = self._clock()
        try:
            if done is not None:
                await asyncio.to_thread(self.ledger.record_pause, done)
            await asyncio.to_thread(self.ledger.set_meta, PAUSE_META, meter.dump())
        except sqlite3.Error as exc:
            logger.warning("market pause write failed: %s", type(exc).__name__)

    async def _looked(self) -> None:
        """Leu os preços: fecha o intervalo desde a olhada anterior."""
        meter = await self._pause_meter()
        done = meter.looked(self._clock())
        if done is not None:
            logger.info("market pause of %.0f min: %s", done.seconds / 60, done.ranked())
        # Grava já: um reinício antes da próxima gravação contaria de novo o intervalo fechado.
        await self._save_pause(meter, done)

    async def _do(self, step: str, call: Callable[[], Awaitable[StepResult]]) -> StepResult:
        """Um passo na tela, com o nome que o painel mostra se ele estourar."""
        self._step = step
        return await call()

    async def _cycle(self, now: float) -> None:
        self._activity, self._filled_between = self._filled_between, False
        self._mail_clean = self._gold_unsure = False
        s = self.state
        low, high = self._settings.market_min_interval_s, self._settings.market_max_interval_s
        if not await self._prepare():
            s.next_read_at = now + GATE_CHECK_S * 2
            return
        if self.live:
            await self._check_mail()
        if not await self._read():
            self._failed = pauses.FAILED
            s.next_read_at = now + GATE_CHECK_S * 2
            return
        await self._looked()
        await self._record_study()
        await self._adopt()
        await self._reconcile()
        await self._decide(self._clock())
        # Chaves e pedras (20/12): na sua chave, a cada 30 min, também nas olhadas em que o câmbio
        # agiu (chaves primeiro: antes, o câmbio ativo segurava as chaves por horas).
        # Uma compra cancelada que o livro ainda tem aberta devolveu à carteira o ouro da recompra:
        # as chaves o leriam como livre. Esperam a próxima olhada (em 2 min).
        if self.live and self._flags.flags.materials and not self._gold_unsure:
            await self._materials(self._clock())
        elif not self._flags.flags.materials:
            self._key_hold, self._blind_since = KEY_HOLD_MAX, None
            self._materials_at = 0.0  # ligada de novo, olha já no primeiro ciclo
            self.state.materials_notes = [MATERIALS_OFF]
            self.state.materials_info = {}
        # Regra 15: carta no correio ou ordem nova no book = movimento, volta a 2 min; senão dobra.
        # A venda que chegou durante este ciclo já contou aqui: não conta de novo no próximo.
        self._filled_between = False
        s.interval_s = low if self._activity else min(max(s.interval_s * GROWTH, low), high)
        wait = s.interval_s
        if self._keys_short():  # a próxima olhada das chaves não espera o ritmo do câmbio
            wait = min(wait, max(low, self._materials_at + KEYS_EVERY_S - now))
        if self.live and not self._activity:
            await self._set("ativo", "nada mudou e ordens no lugar; olha de novo em "
                                     f"{_minutes(wait)}")  # fmt: skip
        s.next_read_at = now + wait

    async def _check_mail(self) -> bool:
        """Abre o correio e reivindica tudo. True = veio ouro, 💎, item ou sombra (o mercado mexeu):
        movimento.

        Quem diz o que veio é o jogo, não o texto da janela (dono, 29/12: "tem um evento
        acontecendo, e o aviso do correio nunca some"). A Bless igual à que já está ativa fica no
        correio até a atual acabar: o "Reivindicar tudo" não a leva, a janela muda de texto do mesmo
        jeito, e cada olhada contava como carta nova. O ritmo nunca crescia, e a guarda das pedras e
        a baixa do estoque, que só gravam com o correio limpo, paravam."""
        await self._consume_events()
        self._settle_keys()
        view = self.feed.view
        wallet_at, gains, mailed = view.wallet_at, view.mail_gains, self._keys_mailed
        self._mail_at, self._mail_clean = self._clock(), False
        step = await self._do("correio", self._ui.claim_mail)
        self.state.last_mail_at = utcnow_iso()
        if not step.ok:
            # O book é lido do mesmo jeito; o correio fica para a próxima olhada.
            await self._event(f"Mercado: não consegui abrir o correio: {say(step.why)}")
            return False
        if step.why != "nada" and view.mail_at >= self._mail_at and view.mail_left is None:
            await self._wait(lambda: view.mail_left is not None, MAIL_LIST_WAIT_S)
        # Sem a lista desta visita, vale o que a janela mostrou, como antes.
        left = view.mail_left if view.mail_at >= self._mail_at else None
        came = view.mail_gains > gains
        if step.why == "nada" or (left == 0 and not came):
            if step.why != "nada" and not self._mail_held_told:
                await self._event("Mercado: ficou no correio carta que o jogo ainda não deixa "
                                  "recolher (como a Bless igual à que está ativa); não é do "
                                  "mercado, e o robô segue")  # fmt: skip
            self._mail_held_told = step.why != "nada"
            self._mail_clean = True
            self._keys_mailed = max(0, self._keys_mailed - mailed)
            return False
        changed, _, seen = step.detail.partition("; ")
        if not came and (left or step.why == "preso" or changed == "igual"):
            # Carta que não sai (bolsa cheia, carta presa): não conta como movimento. O que a
            # janela mostrava vai para o log e para o evento (para achar o botão certo).
            logger.warning("market mail not claimed (%s, %s left): %s", step.why, left, step.detail)
            if self._clock() - self._mail_stuck_told >= CANCEL_WARN_S:
                self._mail_stuck_told = self._clock()
                await self._event("Mercado: o correio tem carta que não saiu"
                                  + (f" ({seen})" if seen else ""))  # fmt: skip
            return False
        # O saldo novo (ouro da venda, cristal da compra) chega pelo protocolo logo depois.
        paid = await self._wait(lambda: self.feed.view.wallet_at > wallet_at, 3.0)
        self._mail_clean = paid and not left
        self._activity = True
        self.state.mail_claims += 1
        return True

    def _stone_keys(self) -> int:
        """Chaves das 4 masmorras de Pedra na bolsa."""
        ids = {*model.STONE_KEYS, *self._key_ids.values()}
        return sum(self.feed.view.materials.get(d, 0) for d in ids)

    def _settle_keys(self) -> None:
        """Chave paga que apareceu na bolsa sai da conta do correio. Só o que a bolsa ganhou: uma
        carta pode sair (o ouro de uma venda) com a das chaves ainda presa."""
        if not self.feed.view.materials_at:
            return
        bag = self._stone_keys()
        if self._bag_seen is not None and bag > self._bag_seen:
            self._keys_mailed = max(0, self._keys_mailed - (bag - self._bag_seen))
        self._bag_seen = bag

    async def _held_gold(self) -> int:
        """O ouro que o câmbio não usa em compra nova. Sem saber os preços das chaves há
        `KEY_BLIND_S`, nenhum: elas também não estão comprando."""
        if not (self.live and self._flags.flags.materials):
            return 0
        if (
            self._key_hold
            and self._blind_since is not None
            and self._clock() - self._blind_since > KEY_BLIND_S
        ):
            self._key_hold = 0
            await self._event("Mercado: sem o preço das chaves há 2 h; o ouro delas volta para o "
                              "câmbio até a próxima leitura")  # fmt: skip
        return self._key_hold

    def _gate(self) -> tuple[str, str] | None:
        """O que impede de olhar: a causa (para o registro de pausas) e a frase do painel."""
        if self._settings.market_mode == "off":
            return pauses.OFF, "mercado desligado no servidor (MARKET_MODE=off)"
        if not self._flags.flags.market:
            # Desligada junto com o keeper (caiu, ou a conta entrou em outro aparelho): não foi o
            # dono que desligou.
            with_keeper = "market" in self._flags.flags.resume
            return (pauses.NOT_PLAYING if with_keeper else pauses.OFF,
                    "rotina de mercado desligada no painel")  # fmt: skip
        paused = self._paused_by()
        if paused:
            return paused.removeprefix("pausado: "), paused
        if self._slot.phase is not Phase.JOGANDO:
            return pauses.NOT_PLAYING, f"keeper não está jogando ({self._slot.phase.value})"
        return None

    def wake(self) -> None:
        """Chave ligada agora: olha no próximo tique, em 2 min de ritmo."""
        self.state.next_read_at = 0.0
        self.state.interval_s = self._settings.market_min_interval_s

    async def _load_schema(self, now: float) -> None:
        """O bundle chega sozinho com a página; se não chegou depois de um minuto, busca uma vez."""
        playing = self._playing_since or now
        if self._fetched_bundle or now - playing < SCHEMA_GRACE_S:
            return
        self._fetched_bundle = True
        try:
            text = await self._browser.fetch_proto_bundle()
        except (PlaywrightError, TimeoutError) as exc:
            self.feed.schema_error = f"bundle do esquema indisponível ({type(exc).__name__})"
            return
        if text:
            self.feed.load_bundle(text)

    # --- leitura ---------------------------------------------------------------------------------

    async def _prepare(self) -> bool:
        """G10 antes de qualquer clique (correio incluso): AFK, modal ou janela = não mexe."""
        esc = self._slot.viewers == 0
        step = await self._do("preparar a tela", lambda: self._ui.prepare(esc=esc))
        if step.why == "modal" and step.modals:
            if not self.unknown_modals:
                self.unknown_since = self._clock()
            self.unknown_modals = step.modals
        elif step.ok:
            self.unknown_modals, self.unknown_since = (), None
        if step.ok:
            # Janelas que o robô não usa (progresso offline, evento): cada uma fechada vira evento;
            # a que não fechou aparece com o pedaço do HTML uma vez, não a cada olhada.
            cut = step.detail.find("não fechou")
            closed = (step.detail if cut < 0 else step.detail[:cut]).strip("; ")
            stuck = "" if cut < 0 else step.detail[cut:]
            if closed:
                await self._event(f"Mercado: janelas do jogo: {closed}")
            if stuck and stuck != self._last_popups:
                await self._event(f"Mercado: janelas do jogo: {stuck}")
            self._last_popups = stuck
            return True
        self._failed = pauses.WINDOW if step.why in ("afk", "modal", "janela") else pauses.FAILED
        if step.why == "afk":
            await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
        elif step.why in ("modal", "janela"):
            await self._set("parado", f"{explain(step.why)}: {step.detail}")
        else:
            await self._set("erro", f"tela do mercado: {say(step.why, step.detail)}")
        return False

    async def _note_menu(self, how: str) -> None:
        if how == "menu" and not self._via_menu:
            await self._event("Mercado: herói numa luta do Coliseu (menu do HUD escondido); "
                              "abri o Mercado pelo menu do jogo (o mesmo do Esc)")  # fmt: skip
        if how in ("menu", "dock"):
            self._via_menu = how == "menu"

    async def _read(self) -> bool:
        await self._set("lendo", "lendo o mercado")
        started = self._clock()
        try:
            for name, step_call in (
                ("abrir o mercado", self._ui.open_market),
                ("aba Câmbio", lambda: self._ui.show_tab(TAB_EXCHANGE)),
            ):
                result = await self._do(name, step_call)
                if not result.ok:
                    await self._set("erro", f"tela do mercado: {say(result.why)}")
                    return False
                if name == "abrir o mercado":
                    await self._note_menu(result.detail)
            book_ok = await self._wait(lambda: self.feed.view.book_at >= started)
            mine_step = await self._do("aba Minhas vendas", lambda: self._ui.show_tab(TAB_MINE))
            mine_ok = mine_step.ok and await self._wait(lambda: self.feed.view.mine_at >= started)
            if book_ok and mine_ok and self._history_due():
                await self._read_history(started)
        finally:
            with contextlib.suppress(PlaywrightError, TimeoutError):
                await self._ui.close_market()  # sem trocar o passo: o erro aponta o que falhou
        if not book_ok or not mine_ok:
            await self._set("erro", "o jogo não mandou o book ou as minhas vendas")
            return False
        self.state.last_read_at = utcnow_iso()
        return True

    def _history_due(self) -> bool:
        return (
            self._study is not None
            and not self._history_off
            and self._clock() - self._history_tried_at >= HISTORY_EVERY_S
        )

    async def _read_history(self, started: float) -> None:
        """A aba Histórico, só para o estudo: falhar aqui não estraga a olhada. Sem a aba no
        jogo, desliga até o keeper reiniciar."""
        self._history_tried_at = self._clock()
        step = await self._do("aba Histórico", lambda: self._ui.show_tab(TAB_HISTORY))
        if step.why == "sem_aba":
            self._history_off = True
            await self._event("Estudo do mercado: o jogo não mostrou as Últimas vendas; a coleta "
                              "segue só com o book")  # fmt: skip
            return
        if step.ok and not await self._wait(
            lambda: self.feed.view.history_at >= started, HISTORY_WAIT_S
        ):
            logger.info("market history did not arrive in %.0f s", HISTORY_WAIT_S)

    async def _record_study(self) -> None:
        """Grava no estudo o book que a olhada leu, as nossas vendas de câmbio com quem levou e o
        histórico, se chegou um novo."""
        if self._study is None:
            return
        study, view = self._study, self.feed.view
        try:
            await asyncio.to_thread(study.record_book, view.book_at, view.book,
                                    view.book_truncated, view.hunter)  # fmt: skip
            if view.mine_at:
                await asyncio.to_thread(study.record_fills, view.mine_at, view.mine)
            if view.history_at > self._tape_at:
                at, sales = view.history_at, [model.sale(x) for x in view.history]
                await asyncio.to_thread(study.record_tape, at, sales)
                self._tape_at = at  # só depois de gravar: `_close_gone` confia nesta marca
        except (sqlite3.Error, OSError, ValueError) as exc:
            await self._study_failed(exc)

    async def _study_failed(self, exc: Exception) -> None:
        logger.warning("market study write failed: %s", type(exc).__name__)
        if not self._study_warned:
            self._study_warned = True
            await self._event(f"Estudo do mercado: não gravei ({type(exc).__name__}); o "
                              "trading segue igual")  # fmt: skip

    async def _wait(self, ready: Callable[[], bool], seconds: float | None = None) -> bool:
        # Prazo no relógio monotônico do laço: o relógio de parede (injetável) mede o mercado,
        # não a espera pela resposta do jogo.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (self.data_wait_s if seconds is None else seconds)
        while loop.time() < deadline:
            await self._consume_events()
            if ready():
                return True
            await asyncio.sleep(0.1)
        await self._consume_events()
        return ready()

    async def _adopt(self) -> None:
        """Post sem confirmação: se a ordem está em "Minhas vendas" com o mesmo lado, tamanho e
        total, criada depois da tentativa, ela é do robô e entra no livro (o reconciliar logo
        depois cuida de ela já ter vendido). Sem ela por 10 min, a tentativa é esquecida."""
        if not self._uncertain:
            return
        mine = list(self.feed.view.mine)
        known = await asyncio.to_thread(self.ledger.known_listings, [x.id for x in mine])
        now = self._clock()
        keep: list[Attempt] = []
        for attempt in self._uncertain:
            found = next(
                (x for x in mine if x.id not in known and _same_order(x, attempt)
                 and x.created_ms >= (attempt.at - ADOPT_SLACK_S) * 1000),
                None,
            )  # fmt: skip
            if found is None:
                if now - attempt.at < ADOPT_FORGET_S:
                    keep.append(attempt)
                else:
                    await self._event(f"Mercado: o post sem confirmação não apareceu no jogo "
                                      f"({_describe_attempt(attempt)}); esquecido")  # fmt: skip
                continue
            self._own(listing=found.id)
            try:
                await asyncio.to_thread(
                    self.ledger.record_post, found.id, attempt.side.value, attempt.diamonds,
                    attempt.gold, attempt.lot_id, found.created_ms, found.expires_ms,
                    attempt.pivot, now, attempt.parts, attempt.origin,
                )  # fmt: skip
            except ValueError as exc:
                logger.error("market ledger refused adoption %s: %s", found.id, exc)
                await self._event(f"Mercado: ordem {found.id} parece do robô e o livro recusou "
                                  f"({exc}); fica fora do livro")  # fmt: skip
                continue
            known.add(found.id)
            self._activity = True
            await self._event(
                f"Mercado: ordem {found.id} adotada no livro ({_describe_attempt(attempt)}, "
                "postada sem confirmação)"
            )
        self._uncertain = keep

    def _own(self, *, listing: int | None = None, request: int | None = None) -> None:
        """Ordem que o robô acabou de criar entra já na marca do painel: o `_reconcile` monta a
        marca antes de agir, e o jogo manda "Minhas vendas" de novo com a ordem nova (15/12: a
        compra a 1.109.827, postada na olhada, apareceu como "à mão")."""
        o = self._owned
        self._owned = currencies.Owned(
            o.listings | ({listing} if listing is not None else set()),
            o.requests | ({request} if request is not None else set()),
        )

    async def _reconcile(self) -> None:
        """O livro contra "Minhas vendas": ordem do robô que sumiu sem o push vira vendida ou
        fechada pelo status que o jogo mostra; a que nem aparece mais, em `_close_gone`. Câmbio
        ativo fora do livro vai para o painel."""
        # O aviso da venda que a lista já mostra pode estar na fila: sem ele, contaria duas vezes.
        await self._consume_events()
        mine = {x.id: x for x in self.feed.view.mine}
        at = self._clock()
        known = await asyncio.to_thread(self.ledger.known_listings, list(mine))
        # Ordem que o livro já fechou e segue ativa no jogo: uma parte lida como a ordem inteira
        # (keeper anterior a 29/12) ou o dono que a renovou. O livro não a segue mais: vai para o
        # painel como as de fora, e avisa uma vez.
        settled = await asyncio.to_thread(self.ledger.settled_listings,
                                          [x.id for x in mine.values() if x.active],
                                          self.feed.view.mine_at)  # fmt: skip
        for ref in sorted(settled - self._settled_told):
            await self._event(f"Mercado: a ordem {ref} do robô está fechada no livro e segue ativa "
                              "no jogo: não mexo mais nela (cancele à mão se quiser)")  # fmt: skip
        self._settled_told = settled
        untracked = []
        for x in mine.values():
            exchange = _exchange(x)
            if x.active and exchange is not None and (x.id not in known or x.id in settled):
                untracked.append({"id": x.id, "side": exchange.side.value,
                                  "diamonds": exchange.diamonds,
                                  "unit": exchange.gold // max(1, exchange.diamonds)})  # fmt: skip
        self.state.untracked = untracked
        listed = await asyncio.to_thread(self.ledger.open_goods, GOOD_LISTING)
        requested = await asyncio.to_thread(self.ledger.open_goods, GOOD_REQUEST)
        self._owned = currencies.Owned(
            frozenset(known) | frozenset(g.game_id for g in listed),
            frozenset(g.game_id for g in requested),
        )
        for good in listed:
            seen = mine.get(good.game_id)
            if seen is None or seen.active:
                continue
            status = OrderStatus.SOLD if seen.status == "MARKET_STATUS_SOLD" else OrderStatus.CLOSED
            await asyncio.to_thread(self.ledger.close_good, GOOD_LISTING, good.game_id, status, at)
            await self._book_unseen(good, status, at, seen.currency)
            if status is OrderStatus.CLOSED:
                what = _status(seen.status)
                await self._event(f"Mercado: anúncio de Pedra {good.game_id} {what}")
        orders = await asyncio.to_thread(self.ledger.open_orders)
        await self._close_gone(orders, listed, at)
        for order in orders:
            seen = mine.get(order.listing_id)
            if seen is None:
                continue
            if seen.status == model.SOLD:
                await asyncio.to_thread(self.ledger.settle_total, order.listing_id, *seen.whole)
                await self._sold(order.listing_id, at)
            elif await self._catch_up(order, seen, at) is Trade.WHOLE:
                await self._sold(order.listing_id, at)
            elif not seen.active:
                await self._close_order(order.listing_id, at)
                await self._event(f"Mercado: ordem {order.listing_id} {_status(seen.status)}"
                                  f"{await self._part_of(order.listing_id)}")  # fmt: skip
                self._activity = True

    async def _catch_up(self, order: Order, seen: model.Listing, at: float) -> Trade:
        """Põe no livro o que a ordem de câmbio do robô já trocou pelo que "Minhas vendas" mostra: a
        parte cujo aviso se perdeu, e o total do resto, se mudou."""
        rest = _exchange(seen)
        if rest is not None and (rest.diamonds, rest.gold) == (order.diamonds, order.gold):
            return Trade.SEEN  # o que resta é o que o livro tem
        trade = await asyncio.to_thread(self.ledger.record_progress, seen.id, seen.sold_quantity,
                                        seen.sold_total, at,
                                        (seen.quantity, seen.total))  # fmt: skip
        after = await asyncio.to_thread(self.ledger.order, seen.id)
        if after is None:
            return trade
        if trade is Trade.PART:
            self._activity = True
            await self._event(f"Mercado: ordem {seen.id} do robô {_part(order, after)}, sem o "
                              "aviso do jogo: gravei no livro")  # fmt: skip
        elif trade is Trade.SEEN and (order.diamonds, order.gold) != (after.diamonds, after.gold):
            await self._event(f"Mercado: ordem {seen.id} do robô mudou de preço no jogo: de "
                              f"{_br(order.gold // order.diamonds)} para "
                              f"{_br(after.gold // after.diamonds)}")  # fmt: skip
        return trade

    async def _close_order(self, listing_id: int, at: float) -> None:
        """Cancelada ou vencida: o que ela já trocou fecha como trocado e só o resto volta."""
        await asyncio.to_thread(self.ledger.record_closed, listing_id, at,
                                not self._flags.flags.gold_profit)  # fmt: skip

    async def _part_of(self, listing_id: int) -> str:
        order = await asyncio.to_thread(self.ledger.order, listing_id)
        if order is None or not order.traded_diamonds:
            return ""
        verb = "vendeu" if order.side == Side.ASK.value else "comprou"
        back = "sobraram" if order.diamonds > 1 else "sobrou"
        return f" depois que {verb} {order.traded_diamonds}💎 ({back} {order.diamonds}💎)"

    async def _close_gone(self, orders: Sequence[Order], goods: Sequence[Good], at: float) -> None:
        """Fecha no livro a ordem de câmbio e o anúncio de Pedra que estão abertos nele e não
        existem mais no jogo.

        "Minhas vendas" traz os ativos e as encerradas de CRIAÇÃO mais nova (na captura, 100 linhas:
        4 ativos e 96 encerradas), não as que acabaram por último. O robô cria umas 150 ordens por
        dia: a que durou muito já acaba fora da lista, e o livro só fechava o que via nela.
        - A venda 683039 (50💎, 24/12) ficou aberta: 50💎 a mais no total, uma vaga de venda presa e
          um cancelamento recusado a cada olhada.
        - O anúncio de Pedra dura 48 h e pode vencer assim (14 ficaram abertos até 25/12). Se a
          guarda das pedras já o tinha contado, ela parava de gravar para sempre
          (`_stone_guard`)."""
        view = self.feed.view
        if not self.live or not view.mine:
            return
        open_ids = {o.listing_id for o in orders} | {g.game_id for g in goods}
        for known in (self._missing, self._cancel_refused):
            for gone_id in [i for i in known if i not in open_ids]:
                del known[gone_id]

        left: list[Good] = []
        for good in goods:
            end = await self._left_game(good.game_id, good.expires_ms, at, good)
            if end is None:
                continue
            closed = await self._ended_at(good, at)
            await asyncio.to_thread(self.ledger.close_good, GOOD_LISTING, good.game_id, end, closed)
            await self._book_unseen(good, end, at)
            left.append(good)
        if left:
            what = "1 anúncio" if len(left) == 1 else f"{len(left)} anúncios"
            await self._event(
                f"Mercado: {what} de Pedra ({sum(g.quantity for g in left)} pedras) não "
                f"{'está' if len(left) == 1 else 'estão'} mais no jogo: fechei no livro"
            )
        for order in orders:
            end = await self._left_game(order.listing_id, order.expires_ms, at, order=order)
            if end is None:
                # Compra que sumiu do jogo e segue aberta no livro: o ouro dela já voltou.
                if order.side == Side.BID.value and order.listing_id in self._missing:
                    self._gold_unsure = True
                continue
            traded = await self._history_trade(order.listing_id)
            if end is OrderStatus.SOLD:
                if traded is not None:  # o total de verdade, se o dono baixou o preço
                    await asyncio.to_thread(self.ledger.settle_total, order.listing_id, *traded)
                await self._sold(order.listing_id, at)
                continue
            if traded is None:
                continue
            await asyncio.to_thread(self.ledger.record_progress, order.listing_id, *traded, at)
            await self._close_order(order.listing_id, at)
            part = await self._part_of(order.listing_id)
            await self._event(
                f"Mercado: ordem {order.listing_id} ({order.side} de {order.diamonds}💎 a "
                f"{_br(order.gold // max(1, order.diamonds))}) não está mais no jogo e não "
                "aparece como vendida: fechei no livro"
                + (part or " (se ela encheu, não entra no lucro)")
            )
            self._activity = True

    async def _left_game(
        self, ref: int, expires_ms: int, at: float, good: Good | None = None,
        order: Order | None = None,
    ) -> OrderStatus | None:  # fmt: skip
        """Como acabou a ordem de câmbio `order` (ou o anúncio de Pedra `good`) que o jogo não
        mostra mais; None = ainda pode existir.

        Lista incompleta não prova nada, e vazia nem entra na conta. Só está fora do jogo o que não
        está em nenhuma das duas listas desta olhada e:
        - as listas vieram inteiras: "Minhas vendas" com tantos ativos quantos o jogo diz que a
          conta tem e, no câmbio, o book sem corte (item não aparece no book); ou
        - já venceu (vencido, não está no jogo nem com a lista pela metade).
        E isso em duas olhadas, a segunda com o Histórico lido depois da primeira: ordem que vendeu
        e fosse fechada como cancelada recompraria (ou venderia) de novo. O Histórico só guarda as
        últimas 100 vendas do jogo (uns 30 min): depois de um buraco maior, "não aparece como
        vendida" é o que se sabe, não prova. Só ao vivo, como a baixa do estoque: em ensaio nada
        age, e fechar mexeria no livro à toa."""
        view = self.feed.view
        if any(x.id == ref for x in view.mine) or any(o.id == ref for o in view.book):
            self._missing.pop(ref, None)
            return None
        whole = sum(x.active for x in view.mine) == view.listing_active and (
            good is not None or (bool(view.book) and not view.book_truncated)
        )
        expired = 0 < expires_ms < (at - EXPIRY_SLACK_S) * 1000
        if not (expired or whole):
            return None
        if ref not in self._missing:
            self._missing[ref] = at
            self._history_tried_at = 0.0  # a próxima olhada lê o Histórico
            return None
        since = self._missing[ref]
        if at - since < GONE_GAP_S:
            return None
        sold = await self._sold_unseen(ref, good, order)
        if sold:
            return OrderStatus.SOLD
        unread = (self._study is not None and not self._history_off and self._tape_at <= since
                  and at - since < GONE_HISTORY_S)  # fmt: skip
        return None if sold is None or unread else OrderStatus.CLOSED

    async def _sold_unseen(
        self, listing_id: int, good: Good | None, order: Order | None
    ) -> bool | None:
        """O estudo viu esta ordem ser vendida (o Histórico público ou "Minhas vendas")? O anúncio
        de Pedra e, desde 28/12, a ordem de câmbio vendem aos pedaços: só vendeu se as partes somam
        ela inteira. None = não deu para ler."""
        if self._study is None:
            return False
        if good is not None:
            parts = await self._history_parts(good)
            if parts is None:
                return None
            booked, missing = await asyncio.to_thread(self.ledger.unbooked_parts, listing_id, parts)
            return booked + sum(p.quantity for p in missing) >= good.quantity
        offered = 1
        if order is not None:
            offered = (order.diamonds + order.traded_diamonds if order.side == Side.ASK.value
                       else order.gold + order.traded_gold)  # fmt: skip
        try:
            return await asyncio.to_thread(self._study.was_sold, listing_id, offered)
        except sqlite3.Error as exc:
            logger.warning("market study read failed: %s", type(exc).__name__)
            return None

    async def _history_trade(self, listing_id: int) -> tuple[int, int] | None:
        """O que o Histórico mostra que esta ordem de câmbio trocou; None = não deu para ler."""
        if self._study is None:
            return 0, 0
        try:
            return await asyncio.to_thread(self._study.traded, listing_id)
        except sqlite3.Error as exc:
            logger.warning("market study read failed: %s", type(exc).__name__)
            return None

    async def _history_parts(self, good: Good) -> list[SalePart] | None:
        if self._study is None:
            return []
        try:
            return await asyncio.to_thread(self._study.item_parts, good.game_id)
        except sqlite3.Error as exc:
            logger.warning("market study read failed: %s", type(exc).__name__)
            return None

    async def _book_unseen(
        self, good: Good, end: OrderStatus, at: float, currency: str = model.GOLD
    ) -> None:
        """Grava, uma vez, o que o anúncio que acabou vendeu sem o aviso chegar: as partes que só o
        Histórico tem e, se vendeu inteiro, o que ainda faltar. Sem isso a guarda das pedras lia a
        venda como pedra que não entrou, e pedra dela ia à venda."""
        booked, missing = await asyncio.to_thread(
            self.ledger.unbooked_parts, good.game_id, await self._history_parts(good) or []
        )
        room = good.quantity - booked
        parts: list[SalePart] = []
        for part in missing:
            if part.quantity <= room:
                parts.append(part)
                room -= part.quantity
        if end is OrderStatus.SOLD and room > 0:
            config = self.feed.view.config
            total = room * good.unit
            fee = round(total * config.sale_fee) if config else 0
            parts.append(SalePart(room, currency, total, fee, at))
        if not parts:
            return
        # A guarda soma o que vendeu desde a olhada que ela gravou: para o anúncio que ela contou, a
        # venda é de agora; para os outros, da hora em que foi.
        stored = await asyncio.to_thread(self.ledger.stone_guard)
        if stored and good.game_id in stored[3]:
            parts = [replace(p, at=at) for p in parts]
        await asyncio.to_thread(self.ledger.record_parts, good, parts)
        await self._event(f"Mercado: anúncio de Pedra {good.game_id} vendeu "
                          f"{sum(p.quantity for p in parts)} pedras sem o aviso do jogo: gravei no "
                          "livro")  # fmt: skip

    async def _ended_at(self, good: Good, at: float) -> float:
        """Quando o anúncio que sumiu acabou: no vencimento, ou agora se saiu antes dele. As pedras
        do vencido há tempo já voltaram pelo correio; com a hora de agora, a guarda as contaria de
        novo. Nunca antes da olhada em que a guarda contou o anúncio: com o correio preso, ela
        esqueceria as que ainda estão na carta."""
        ended = min(at, good.expires_ms / 1000) if good.expires_ms else at
        stored = await asyncio.to_thread(self.ledger.stone_guard)
        return max(ended, stored[2]) if stored and good.game_id in stored[3] else ended

    # --- estoque do livro contra a carteira ------------------------------------------------------

    async def _write_off(
        self, now: float, wallet: model.Wallet, base: engine.Base, lots: Sequence[Lot],
        orders: Sequence[Order],
    ) -> bool:  # fmt: skip
        """Cristal que o livro tem em estoque e a carteira não tem mais: o dono gastou jogando
        (dono, 03/12: "sim, 1, 2 e 3"). Em 03/12 o livro tinha 184💎 e a carteira 66; em 01/12 os
        168💎 do arco saíram do livro à mão. Com o livro inflado, o piso "nunca vender abaixo do
        custo" vale sobre cristal que não existe e a "metade na alta" calcula sobre o número
        errado. True = houve baixa (os lotes mudaram).

        Só conta olhada limpa, para não confundir com cristal a caminho:
        - ao vivo, com o correio desta olhada vazio ou reivindicado com o saldo já atualizado;
        - sem postagem incerta e sem ordem do robô vendida, comprada ou fechada desde o correio (o
          cristal de uma compra que encheu ou de uma venda cancelada chega pelo correio).
        A falta precisa aparecer em duas olhadas limpas seguidas; sai a menor das duas. O cristal
        da conta que está fora da carteira e dos lotes à venda conta como cristal que existe
        (`_held_outside`)."""
        if not self.live or not self._mail_clean or self._uncertain:
            return False
        if await asyncio.to_thread(self.ledger.orders_changed_since, self._mail_at):
            return False
        config = self.feed.view.config
        deposit = config.diamond_deposit if config and config.diamond_deposit else 1
        requests = await asyncio.to_thread(self.ledger.open_goods, GOOD_REQUEST)
        held = self._held_outside(deposit, orders, len(requests))
        real = wallet.diamonds - base.diamonds + held
        stock = sum(lot.diamonds for lot in lots if lot.state is LotState.STOCK)
        short = stock - max(0, real)
        if short <= 0:
            self._short_seen = None
            return False
        seen, self._short_seen = self._short_seen, short
        if seen is None:
            return False
        gone = await asyncio.to_thread(self.ledger.write_off_stock, min(seen, short), now)
        self._short_seen = None
        if not gone:
            return False
        total = sum(n for _, n, _ in gone)
        costs = [c for _, _, c in gone if c is not None]
        span = "" if not costs else (
            f", custo de {_br(min(costs))} a {_br(max(costs))}" if min(costs) != max(costs)
            else f", custo {_br(costs[0])}"
        )  # fmt: skip
        await self._event(
            f"Mercado: {total}💎 do estoque do livro não estão na carteira (gastos fora do robô): "
            f"baixa em {len(gone)} lotes, dos mais baratos{span}; estoque do livro de {stock}💎 "
            f"para {stock - total}💎"
        )
        logger.info("market stock written off: %s", gone)
        return True

    def _held_outside(self, deposit: int, orders: Sequence[Order], requests: int) -> int:
        """Cristal da conta que não está na carteira nem num lote à venda e mesmo assim existe. A
        baixa só anda para um lado (o livro nunca ganha cristal de volta), então a conta erra para
        o lado de não dar baixa (revisão de 03/12):
        - 1💎 por ordem e por pedido de chave do robô, como o motor reserva;
        - a garantia que o jogo mostra em cada anúncio ativo de "Minhas vendas" que não é ordem do
          robô. Na captura de 29/11 ela vem em todo anúncio com preço em 💎 (item e sombra do dono,
          lance de ouro) e não vem no anunciado em ouro; contando só as ordens do robô, cada item
          que o dono anunciava em 💎 virava cristal gasto;
        - o cristal de uma venda de câmbio que o dono pôs à mão (fora do livro): cancelada, ele
          volta para a carteira; só é gasto quando ela vende e some das ativas."""
        robot = {o.listing_id for o in orders}
        held = deposit * (len(orders) + requests)
        for listing in self.feed.view.mine:
            if not listing.active or listing.id in robot:
                continue
            held += listing.deposit
            own = _exchange(listing)
            if own is not None and own.side is Side.ASK:
                held += own.diamonds
        return held

    # --- decisão e execução ----------------------------------------------------------------------

    async def _decide(self, now: float) -> None:
        self._acted = False
        view = self.feed.view
        wallet = view.wallet
        if wallet is None:
            return
        base = engine.Base(self._settings.market_base_diamonds, self._settings.market_base_gold)
        robot_ids = {o.listing_id for o in await asyncio.to_thread(self.ledger.open_orders)}
        market = [o for o in view.book if o.active and not o.mine and o.id not in robot_ids]
        if not self.ledger.imported:
            reference = engine.mid(market)
            if reference is None:
                await self._set("esperando", "book sem os dois lados para importar o livro")
                return
            lots = await asyncio.to_thread(
                self.ledger.import_initial, now, wallet.diamonds - base.diamonds, round(reference)
            )
            total = sum(lot.diamonds for lot in lots)
            kept = (
                f"base {base.diamonds}💎 + {_br(base.gold)} de ouro"
                if base.diamonds or base.gold
                else "sem base: a carteira inteira"
            )
            await self._event(
                f"Mercado: livro iniciado com {total}💎 de giro em {len(lots)} lotes ({kept})"
            )
        lots = await asyncio.to_thread(self.ledger.lots)
        orders = await asyncio.to_thread(self.ledger.open_orders)
        if await self._write_off(now, wallet, base, lots, orders):
            lots = await asyncio.to_thread(self.ledger.lots)
        points = await asyncio.to_thread(self.ledger.prices, now - TREND_WINDOW_S)
        sells = await asyncio.to_thread(self.ledger.sell_units, now - SELL_WINDOW_S)
        pivots = await asyncio.to_thread(self.ledger.pivots_since, now - DAY_S)
        config = view.config
        # O que o robô fez na última hora, pelo livro (sobrevive a deploy e reinício).
        hour = await asyncio.to_thread(self.ledger.recent_activity, now - HOUR_S)
        # Ajustes do cérebro em vigor (F5): botões do motor e o teto de compra nova (o menor dos
        # dois tetos vale; a trava confere o mesmo teto).
        bk = self._knobs(now)
        average = int(statistics.mean(sells)) - 1 if sells else None
        ceilings = [c for c in (average, bk.fresh_ceiling) if c is not None]
        snap = engine.Snapshot(
            now=now,
            wallet=wallet,
            base=base,
            book=view.book,
            lots=tuple(lots),
            robot_orders=tuple(_robot(o) for o in orders),
            deposit=(config.diamond_deposit if config and config.diamond_deposit else 1),
            listing_headroom=max(0, view.listing_limit - view.listing_active),
            fresh_ceiling=min(ceilings) if ceilings else None,
            trend=engine.trend(points, now),
            pivots_today=pivots,
            friends=self._settings.market_friend_set,
            moves_last_hour={(Side(side), size): n for (side, size), n in hour.moves.items()},
            actions_last_hour=hour.actions,
            cancels_last_hour=hour.cancels,
            gold_profit=self._flags.flags.gold_profit,
            takes_last_hour=await asyncio.to_thread(self.ledger.takes_since, now - HOUR_S),
            takes_today=await asyncio.to_thread(self.ledger.takes_since, now - DAY_S),
            knobs=bk.exchange,
            held_gold=await self._held_gold(),
        )
        proposed = engine.plan(snap)
        allowed, refused = guard.check(proposed, snap)
        if bk.any:
            notes = ["cérebro: " + "; ".join(self._knob_notes(bk)), *proposed.notes]
            proposed = engine.Plan(proposed.actions, tuple(notes), proposed.flags)
        for lot in lots:
            stuck = proposed.flags.get(lot.id)
            if stuck and lot.flag_since is None:
                await asyncio.to_thread(self.ledger.set_flag_since, lot.id, now, now)
            elif stuck is False and lot.flag_since is not None:
                await asyncio.to_thread(self.ledger.set_flag_since, lot.id, None, now)
        best_ask = engine.best(market, Side.ASK)
        best_bid = engine.best(market, Side.BID)
        top = (None if best_ask is None else round(best_ask),
               None if best_bid is None else round(best_bid))  # fmt: skip
        if top != self._last_top:
            # Na sombra o topo mexendo é o sinal de movimento; ao vivo, só ação ou carta contam.
            if not self.live:
                self._activity = True
            self._last_top = top
        await asyncio.to_thread(self.ledger.record_prices, now, top[0], top[1])
        # Pedido de chave segura só o ouro do que falta chegar (as entregues já saíram dele e estão
        # na bolsa); anúncio de Pedra, só o que ainda não vendeu (revisão de 30/11).
        requests = await self._robot_requests(now, fresh=False)
        listed = await self._robot_listings()
        keys = (sum(n for d, n in view.materials.items() if d.startswith("chave-"))
                if view.materials_at else None)  # fmt: skip
        await asyncio.to_thread(
            self.ledger.record_wallet,
            WalletPoint(
                at=now,
                gold=wallet.gold,
                diamonds=wallet.diamonds,
                bid_gold=sum(o.gold for o in orders if o.side == Side.BID.value),
                ask_diamonds=sum(o.diamonds for o in orders if o.side == Side.ASK.value),
                request_gold=sum(m.unit * m.quantity for m in requests),
                stones=view.materials.get(model.STONE, 0) if view.materials_at else None,
                keys=keys,
                listed_stones=sum(m.quantity for m in listed if m.def_id == model.STONE),
            ),
        )
        plan_rows = [a.to_dict() for a in allowed]
        refused_rows = [r.to_dict() for r in refused]
        await asyncio.to_thread(
            self.ledger.record_decision, now, self._settings.market_mode, "motor", plan_rows,
            refused_rows, list(proposed.notes),
        )  # fmt: skip
        s = self.state
        s.last_plan, s.last_refused, s.last_notes = plan_rows, refused_rows, list(proposed.notes)
        s.best_ask, s.best_bid = top
        s.trend_per_day = snap.trend.per_day
        if not self.live:
            await self._set("sombra", "calculando sem agir (MARKET_MODE=shadow)")
            signature = "|".join(f"{a.kind.value}:{a.side.value}:{a.diamonds}@{a.unit}"
                                 for a in allowed)  # fmt: skip
            if signature != self._last_signature:
                self._last_signature = signature
                await self._event(_summary(allowed, refused))
            return
        if not allowed:
            await self._set("ativo", "ordens no lugar")
            return
        # Regra 15 (30/11): ordem nova (repor, recomprar, vender lote) volta a olhada para 2 min;
        # reposicionar (cancelar + repostar) não, senão cada reposição chamava a próxima.
        if any(a.kind is engine.Kind.POST and a.after is None for a in allowed):
            self._activity = True
        self._acted = True
        await self._execute(allowed, {o.listing_id: o for o in orders})

    async def _execute(self, actions: list[engine.Action], orders: dict[int, Order]) -> None:
        await self._set("ativo", "executando o plano")
        done: list[str] = []
        opened = await self._do("abrir o mercado", self._ui.open_market)
        if not opened.ok:
            await self._set("erro", f"tela do mercado: {say(opened.why)}")
            return
        failed: set[int] = set()
        bare: set[int | None] = set()  # canceladas cuja ordem nova ainda não saiu
        moves = {a.after for a in actions if a.kind is engine.Kind.POST} - {None}
        try:
            for action in actions:
                if action.kind is engine.Kind.POST and action.after in failed:
                    continue  # o cancelamento de que dependia não aconteceu: fica como estava
                result = await (self._cancel(action, orders) if action.kind is engine.Kind.CANCEL
                                else self._take(action) if action.kind is engine.Kind.TAKE
                                else self._post(action))  # fmt: skip
                if result is STOP:
                    break  # resultado incerto: o próximo ciclo lê e reconcilia antes de agir
                if result is SKIP:
                    # Nada mudou no jogo (a tela ou o jogo recusou), ou o que mudou é só desta
                    # ordem: o que dependia dela cai, e o resto segue.
                    if action.kind is engine.Kind.CANCEL and action.listing_id is not None:
                        failed.add(action.listing_id)
                    continue
                done.append(_describe(action))
                if action.kind is engine.Kind.CANCEL and action.listing_id in moves:
                    bare.add(action.listing_id)
                elif action.kind is engine.Kind.POST:
                    bare.discard(action.after)
        finally:
            with contextlib.suppress(PlaywrightError, TimeoutError):
                await self._ui.close_market()  # sem trocar o passo: o erro aponta o que falhou
        if bare:  # não fica até 15 min fora do mercado: volta em 2
            self._activity = True
        self.state.last_done = done
        if done:
            await self._event("Mercado: " + "; ".join(done))
        await self._set("ativo", f"{len(done)} de {len(actions)} ações feitas")

    async def _post(self, action: engine.Action) -> Outcome:
        selling = action.side is Side.ASK
        self._created.clear()
        attempt = Attempt(action.side, action.diamonds, action.gold, action.lot_id, action.pivot,
                          self._clock(), action.parts, action.origin)  # fmt: skip
        try:
            step = await self._do(
                _describe(action),
                lambda: self._ui.post_exchange(selling, action.diamonds, action.gold),
            )
        except (PlaywrightError, TimeoutError):
            self._uncertain.append(attempt)  # o clique pode ter chegado ao jogo
            raise
        if not step.ok:
            # O script recusa antes do clique em "Anunciar" (cotação, prazo, formulário), ou o jogo
            # recusou por escrito. "Calma" é o limite dele de anúncios seguidos: insistir não passa.
            await self._event(
                f"Mercado: não postei: {say(step.why, step.detail)}: {_describe(action)}"
            )
            if _rate_limited(step):
                self._activity = True  # volta em 2 min para postar o que faltou
                return STOP
            return SKIP
        created = await self._wait_created(selling, action.diamonds, action.gold)
        if created is None:
            self._uncertain.append(attempt)
            await self._event(
                f"Mercado: postei e o jogo não confirmou: {_describe(action)} (confiro em "
                "Minhas vendas no próximo ciclo)"
            )
            return STOP
        self._own(listing=created.id)
        try:
            await asyncio.to_thread(
                self.ledger.record_post, created.id, action.side.value, action.diamonds,
                action.gold, action.lot_id, created.created_ms, created.expires_ms, action.pivot,
                self._clock(), action.parts, action.origin,
            )  # fmt: skip
        except ValueError as exc:
            # A ordem está no jogo mas o livro recusou: para tudo e avisa (não fica ordem órfã
            # sendo tratada como do dono sem ninguém saber).
            logger.error("market ledger refused post %s: %s", created.id, exc)
            await self._event(f"Mercado: ordem {created.id} postada fora do livro ({exc})")
            await self._flags.set(market=False)
            return STOP
        return OK

    async def _take(self, action: engine.Action) -> Outcome:
        """Toma a ordem cruzada de outro jogador pelo "Trocar" e registra no livro quando o jogo
        confirma (`MarketBought`). O "Trocar" leva a oferta mais antiga da linha, que junta as
        ofertas iguais do mesmo jogador: qualquer uma delas serve."""
        buying = action.side is Side.BID
        label = _describe(action)
        twins = {
            o.id for o in self.feed.view.book
            if o.active and not o.mine and o.seller == action.seller
            and o.diamonds == action.diamonds
            and o.gold == action.gold and (o.side is Side.ASK) == buying
        } | {action.listing_id or -1}  # fmt: skip
        self._bought.clear()
        step = await self._do(label, lambda: self._ui.take_exchange(
            buying, action.seller, action.diamonds, action.gold))  # fmt: skip

        def traded() -> bool:
            return any(b.listing_id in twins for b in self._bought)

        if not step.ok and not await self._came_anyway(step, traded):
            await self._event(f"Mercado: não tomei: {say(step.why, step.detail)}: {label}")
            return SKIP
        if not await self._wait(traded, self.confirm_wait_s):
            # Sem o MarketBought a troca pode não ter saído (outro jogador levou antes): o livro não
            # muda, e a carteira da próxima olhada conta a verdade.
            await self._event(f"Mercado: confirmei a troca e o jogo não respondeu: {label} (fica "
                              "fora do livro; confira a carteira)")  # fmt: skip
            return STOP
        got = next(b for b in self._bought if b.listing_id in twins)
        diamonds, gold, parts = _took(action, got)
        if diamonds != action.diamonds:
            label += f" (só {diamonds}💎 por {_br(gold)})"
        try:
            await asyncio.to_thread(
                self.ledger.record_take, got.listing_id, action.side.value, diamonds, gold, parts,
                self._clock(),
            )  # fmt: skip
        except ValueError as exc:
            logger.error("market ledger refused take %s: %s", got.listing_id, exc)
            await self._event(f"Mercado: tomei a ordem {got.listing_id} e o livro recusou ({exc})")
            await self._flags.set(market=False)
            return STOP
        self._activity = self._filled_between = True
        await self._event(f"Mercado: ordem {got.listing_id} de {action.seller} tomada ({label})")
        return OK

    async def _cancel(self, action: engine.Action, orders: dict[int, Order]) -> Outcome:
        order = orders.get(action.listing_id or -1)
        if order is None or order.listing_id in self._missing:
            return SKIP  # a que o jogo não mostra mais, o livro fecha na próxima olhada
        selling = order.side == Side.ASK.value
        # Ordens do robô com os mesmos números não se distinguem na tela (29/11): cancela uma
        # delas e o livro registra a que o jogo confirmar.
        # 28/12: a linha é achada pelo tamanho com que a ordem foi criada, ao mesmo preço; uma que
        # já trocou uma parte também pode ser ela, então conta a do robô que resta com o mesmo
        # ou menos.
        key = (order.side, order.offered, order.gold // order.diamonds)
        twins = [o for o in orders.values()
                 if (o.side, o.offered, o.gold // o.diamonds) == key
                 and o.diamonds <= order.diamonds
                 and o.listing_id not in self._missing]  # fmt: skip
        ids = {o.listing_id for o in twins}
        self._canceled -= ids
        asked = self._clock()
        if self._foreign_twin(key):
            # Uma ordem do dono igual: a tela não diz de quem é a linha, e a do robô pode ter
            # acabado agora. Não escolhe.
            step = StepResult(False, "ambigua")
        else:
            step = await self._do(
                f"cancelar a ordem {order.listing_id}",
                lambda: self._ui.cancel_exchange(
                    selling, order.diamonds, order.gold, order.offered, len(twins)
                ),
            )
        if not step.ok:
            # O motor pede de novo a cada olhada: a mesma recusa da mesma ordem avisa uma vez a cada
            # 2 h. A que para as ações da olhada (incerta) avisa sempre.
            now, stop = self._clock(), step.why == "sem_confirmacao"
            why, told_at = self._cancel_refused.get(order.listing_id, ("", 0.0))
            if stop or why != step.why or now - told_at >= CANCEL_WARN_S:
                self._cancel_refused[order.listing_id] = (step.why, now)
                await self._event(f"Mercado: não cancelei a ordem {order.listing_id}: "
                                  f"{say(step.why, step.detail)}")  # fmt: skip
            else:
                logger.info("market order %s still not canceled (%s)", order.listing_id, step.why)
            # "sem_confirmacao": o "Cancelar" foi clicado e o modal não apareceu (incerto).
            return STOP if stop else SKIP
        if not await self._wait(lambda: bool(ids & self._canceled), self.confirm_wait_s):
            await self._event(
                f"Mercado: cancelei e o jogo não confirmou a ordem {order.listing_id}"
            )
            self._activity = self._gold_unsure = True
            return STOP
        got = order.listing_id if order.listing_id in self._canceled else min(ids & self._canceled)
        if not await self._read_closed(got, asked):
            # Sem a lista não se sabe quanto ela já tinha trocado: fica aberta no livro e a próxima
            # olhada (em 2 min) fecha pelo que "Minhas vendas" mostrar. Só ela espera: os outros
            # cancelamentos já confirmados não podem ficar sem a ordem nova.
            await self._event(f"Mercado: cancelei a ordem {got} e o jogo não mandou a lista nova; "
                              "fecho no livro na próxima olhada")  # fmt: skip
            self._activity = self._gold_unsure = True
            return SKIP if got == order.listing_id else STOP
        await self._close_order(got, self._clock())
        closed = await asyncio.to_thread(self.ledger.order, got)
        if closed is not None and closed.traded_diamonds > orders[got].traded_diamonds:
            # Trocou uma parte entre o plano e o cancelamento: sobrou menos do que ele ia repostar.
            await self._event(f"Mercado: ordem {got} cancelada{await self._part_of(got)}; a "
                              "próxima olhada refaz o plano")  # fmt: skip
            self._activity = True
            return SKIP if got == order.listing_id else STOP
        if got != order.listing_id:
            await self._event(
                f"Mercado: cancelei a ordem {got}, igual à {order.listing_id} (o jogo não "
                "distingue as duas); a próxima olhada refaz o plano"
            )
            self._activity = True
            return STOP
        return OK

    def _foreign_twin(self, key: tuple[str, int, int]) -> bool:
        """Há em "Minhas vendas" uma ordem ativa fora do livro com o mesmo lado, o mesmo tamanho de
        quando foi criada e o mesmo preço por 💎 da que o robô quer cancelar?"""
        loose = {o["id"] for o in self.state.untracked}
        for x in self.feed.view.mine:
            rest = _exchange(x) if x.active and x.id in loose else None
            if rest is not None and key == (rest.side.value, x.quantity + x.sold_quantity,
                                            rest.gold // max(1, rest.diamonds)):  # fmt: skip
                return True
        return False

    async def _read_closed(self, listing_id: int, asked: float) -> bool:
        """Espera a lista de "Minhas vendas" de depois do cancelamento (pedida desde `asked`, e nela
        a ordem não está mais ativa) e põe no livro o que ela já tinha trocado. False = a lista não
        veio."""
        view = self.feed.view

        def shown() -> model.Listing | None:
            return next((x for x in view.mine if x.id == listing_id), None)

        def fresh() -> bool:
            seen = shown()
            return view.mine_at >= asked and (seen is None or not seen.active)

        wait = min(self.confirm_wait_s, CLOSED_LIST_S)
        if not await self._wait(fresh, wait):
            await self._do("aba Minhas vendas", lambda: self._ui.show_tab(TAB_MINE))
            if not await self._wait(fresh, wait):
                return False
        seen, order = shown(), await asyncio.to_thread(self.ledger.order, listing_id)
        if seen is not None and order is not None:
            await self._catch_up(order, seen, self._clock())
        return True

    async def _came_anyway(self, step: StepResult, came: Callable[[], bool]) -> bool:
        """A tela leu uma recusa depois do clique final: quem manda é o protocolo. Compra que saiu
        e fica fora do livro é pior do que esperar 2 s."""
        return step.why == "recusado" and await self._wait(came, min(self.confirm_wait_s, 2.0))

    async def _wait_created(self, selling: bool, diamonds: int, gold: int) -> model.Listing | None:
        def match() -> model.Listing | None:
            for listing in self._created:
                order = _exchange(listing)
                if order is None or (order.side is Side.ASK) != selling:
                    continue
                if order.diamonds == diamonds and order.gold == gold:
                    return listing
            return None

        await self._wait(lambda: match() is not None, self.confirm_wait_s)
        return match()

    async def _consume_events(self) -> None:
        for at, event in self.feed.drain_events():
            if isinstance(event, Sold):
                await self._sold(event.listing_id, at, event)
            elif isinstance(event, ListingCreated):
                self._created.append(event.order)
            elif isinstance(event, ListingCanceled):
                self._canceled.add(event.listing_id)
            elif isinstance(event, Bought):
                self._bought.append(event)
            elif isinstance(event, BuyOrderCreated):
                self._orders_created.append(event.order)
            elif isinstance(event, BuyOrderCanceled):
                back = event.refunded or event.order.remaining * event.order.unit_price
                self._orders_canceled[event.order.id] = back
            elif isinstance(event, BuyOrderFilled):
                await self._request_filled(event, at)

    async def _request_filled(self, event: BuyOrderFilled, at: float) -> None:
        """Pedido de chave do robô recebeu itens (as chaves chegam pelo correio)."""
        order = event.order
        robot = {g.game_id for g in await asyncio.to_thread(self.ledger.open_goods, GOOD_REQUEST)}
        if order.id not in robot:
            return
        self._keys_mailed += event.quantity
        name = order.name or order.def_id
        if event.quantity > 0:
            await self._event(f"Mercado: pedido atendido: +{event.quantity} {name} "
                              f"({order.remaining} ainda por chegar)")  # fmt: skip
        else:
            # O pedido que vence (48 h) ou é cancelado também avisa, com zero ("atendido: +0").
            await self._event(f"Mercado: o pedido de {name} acabou sem trazer mais nenhuma")
        if order.remaining <= 0:
            await asyncio.to_thread(self.ledger.close_good, GOOD_REQUEST, order.id,
                                    OrderStatus.SOLD, at)  # fmt: skip
        self._activity = self._filled_between = True

    async def _sold(self, listing_id: int, at: float, event: Sold | None = None) -> None:
        if event is not None and event.kind == model.ITEM and event.def_id == model.STONE:
            goods = await asyncio.to_thread(self.ledger.open_goods, GOOD_LISTING)
            whose = ("do robô" if any(g.game_id == event.listing_id for g in goods)
                     else "da conta (não do robô)")  # fmt: skip
            paid = f"{event.net}💎" if event.currency == model.DIAMOND else _br(event.net)
            await self._event(f"Mercado: anúncio {whose} vendeu {event.quantity} pedras por "
                              f"{paid} (líquido)")  # fmt: skip
        side = None
        if event is not None and event.kind == model.EXCHANGE:
            whole = await self._book_trade(event, at)
        else:
            whole = True
            if event is not None:
                await asyncio.to_thread(
                    self.ledger.record_fill, event.listing_id, event.kind, event.def_id,
                    event.quantity, event.currency, event.total, event.fee, event.net, at,
                )  # fmt: skip
        if whole:
            side = await asyncio.to_thread(self.ledger.record_sold, listing_id, at,
                                           not self._flags.flags.gold_profit)  # fmt: skip
        # Venda: o mercado está vivo, volta a olhar logo (regra 15).
        self._activity = self._filled_between = True
        self.state.interval_s = self._settings.market_min_interval_s
        self.state.next_read_at = min(
            self.state.next_read_at, at + self._settings.market_min_interval_s
        )
        if side is not None:
            verb = "vendeu" if side == Side.ASK.value else "comprou"
            gain = 0
            if side == Side.BID.value:
                gain = await asyncio.to_thread(self.ledger.rebuy_gain, listing_id)
            tail = f" (+{gain}💎 de lucro em cristal)" if gain else ""
            await self._event(f"Mercado: ordem {listing_id} do robô {verb}{tail}")

    async def _book_trade(self, event: Sold, at: float) -> bool:
        """Grava o aviso de uma ordem de câmbio (28/12: ela pode sair em partes). True = ela
        acabou e fecha agora."""
        before = await asyncio.to_thread(self.ledger.order, event.listing_id)
        trade = await asyncio.to_thread(
            self.ledger.record_trade, event.listing_id, event.def_id, event.quantity,
            event.currency, event.total, event.fee, event.net, event.remaining, at,
        )  # fmt: skip
        after = await asyncio.to_thread(self.ledger.order, event.listing_id)
        if before is not None and after is not None:
            if trade is Trade.PART:
                await self._event(f"Mercado: ordem {event.listing_id} do robô "
                                  f"{_part(before, after)}")  # fmt: skip
            elif trade is Trade.UNCLEAR:
                logger.warning("market sale of order %s does not add up: %s for %s, %s left",
                               event.listing_id, event.quantity, event.total,
                               event.remaining)  # fmt: skip
                await self._event(f"Mercado: o aviso de venda da ordem {event.listing_id} não "
                                  "fecha com o livro; não contei, vale o que Minhas vendas "
                                  "mostrar")  # fmt: skip
        return trade is Trade.WHOLE

    # --- materiais: Pedra e chaves (30/11) -------------------------------------------------------

    async def _materials(self, now: float) -> None:
        """Lê a vitrine da Pedra e das chaves em "Menor preço", os pedidos de chave de todo mundo,
        os meus pedidos e o histórico de vendas; planeja (`materials.plan`), passa na trava
        (`materials.check`) e age. Só ao vivo, com a chave Chaves e pedras, a cada 30 min, ou 10
        faltando chaves na bolsa."""
        view = self.feed.view
        wallet = view.wallet
        since = now - self._materials_at
        # Sem a olhada de 5 min com pedra na bolsa desde 10/12: a Pedra não vai mais à venda.
        every = KEYS_EVERY_S if self._keys_short() else MATERIALS_EVERY_S
        if wallet is None or since < every - MATERIALS_SLACK_S:
            return
        self._materials_at = now
        if self._blind_since is None:
            self._blind_since = now
        opened = await self._do("abrir o mercado", self._ui.open_market)
        if not opened.ok:
            await self._set("erro", f"tela do mercado: {say(opened.why)}")
            return
        try:
            snap = await self._materials_read(now)
            if snap is None:
                return
            proposed = materials.plan(snap)
            allowed, refused = materials.check(proposed, snap)
            for refusal in refused:
                logger.info("materials refused %s: %s", refusal.code, refusal.detail)
            self.state.materials_notes = list(proposed.notes)
            self.state.materials_info = _materials_info(proposed, snap)
            self.state.materials_read_at = now
            _log_look(proposed, snap, len(allowed))
            ceiling, total = proposed.key_ceiling, materials.keys_total(snap)
            if total is not None:
                # Até as ações saírem, a conta é com os pedidos que vão sair já fora: uma exceção no
                # meio não solta esse ouro para o câmbio.
                leaving = sum(a.quantity for a in allowed if a.kind is materials.Kind.UNREQUEST)
                missing = max(0, materials.KEY_TARGET - total + leaving)
                most = missing * (ceiling or materials.KEY_MAX)
                # A olhada sem preço só baixa o ouro guardado.
                self._key_hold = most if ceiling is not None else min(self._key_hold, most)
            acted, keys, gold = await self._materials_execute(allowed, snap)
            if ceiling is not None and keys is not None:
                self._blind_since = None
                self._key_hold = max(0, materials.KEY_TARGET - keys) * ceiling
            if snap.gold_capped:  # o cérebro limitou o ouro das chaves: o resto é do câmbio
                self._key_hold = min(self._key_hold, max(0, gold))
        finally:
            with contextlib.suppress(PlaywrightError, TimeoutError):
                await self._ui.close_market()
        if acted:
            done = "; ".join(_describe_material(a) for a in acted)
            await self._event(f"Mercado: materiais: {done}")

    def _keys_short(self) -> bool:
        """Faltam na bolsa chaves para um pedido inteiro ou mais, com a rotina ligada."""
        view = self.feed.view
        if not (self.live and self._flags.flags.materials and view.materials_at):
            return False
        return materials.KEY_TARGET - self._stone_keys() >= materials.KEY_LOT

    async def _materials_read(self, now: float) -> materials.Snapshot | None:
        bk = self._knobs(now)
        view = self.feed.view
        for skipped in (self._stuck, self._refused):
            for ref in [r for r, at in skipped.items() if now - at > KEY_SKIP_S]:
                del skipped[ref]
        stone_page = await self._vitrine(model.STONE_NAME)
        offers: tuple[materials.Offer, ...] | None = None
        if stone_page is not None:
            offers = tuple(materials.Offer(x.unit_price, x.quantity, x.seller)
                           for x in stone_page if x.def_id == model.STONE)  # fmt: skip
        key_offers: dict[str, tuple[materials.KeyOffer, ...]] = {}
        looked: set[str] = set()  # chaves com a vitrine em "Menor preço" lida nesta olhada
        for name in model.STONE_KEYS.values():
            page = await self._vitrine(name)
            if page is None:
                continue
            looked.add(name)
            for x in page:
                self._key_ids[name] = x.def_id
            if page:
                key_offers[page[0].def_id] = _buyable(page, self._refused)
        # Os pedidos dos outros não mudam o nosso preço (24/12): a cada 30 min, para o painel e o
        # log, ou quando o id de uma chave ainda falta (com a vitrine vazia, ele só vem daqui).
        due = now - self._rivals_at >= MATERIALS_EVERY_S - MATERIALS_SLACK_S
        if due:
            self._rivals_at = now
        for name in model.STONE_KEYS.values():
            if not due and name in self._key_ids:
                continue
            asked = self._clock()
            search = functools.partial(self._ui.search_orders, name)
            step = await self._do(f"pedidos: {name}", search)
            shown = functools.partial(_orders_for, view, asked, name, step.why == "vazio")
            if not step.ok or not await self._wait(shown):
                logger.info("requests for %s did not arrive (%s %s)", name, step.why, step.detail)
                continue
            best = 0
            for o in view.order_page:
                if o.name != name or not o.def_id:
                    continue
                self._key_ids[name] = o.def_id
                # Pedido de outro jogador com menos de 5 chaves não é seguido (isca, 20/12).
                if (o.open and not o.mine and o.currency == model.GOLD
                        and o.remaining >= materials.MIN_REQUEST):  # fmt: skip
                    best = max(best, o.unit_price)
            if name in self._key_ids:
                self._rivals.pop(self._key_ids[name], None)
                if best:
                    self._rivals[self._key_ids[name]] = best
        asked = self._clock()
        step = await self._do("meus pedidos", self._ui.my_orders)
        mine_ok = step.ok and await self._wait(lambda: view.my_orders_at >= asked)
        for o in view.my_orders:
            if o.name in model.STONE_KEYS.values() and o.def_id:
                self._key_ids[o.name] = o.def_id
        requests = await self._robot_requests(now, mine_ok)
        listings, goods = await self._robot_listings_seen()
        # A bolsa no mesmo instante dos anúncios do robô (sem `await` entre os dois): a guarda das
        # pedras compara a soma com a da olhada anterior e com as vendas gravadas até agora.
        at = self._clock()
        stones = view.materials.get(model.STONE, 0) if view.materials_at else None
        sure = model.STONE not in view.unsure
        guard = await self._stone_guard(stones, listings, goods, at, sure)
        lots = await asyncio.to_thread(self.ledger.lots)
        # Chaves primeiro (dono, 20/12): o ouro da carteira (sem base desde 03/12; com
        # `MARKET_BASE_GOLD`, o que passa dela) é das chaves, fora o que a venda rendeu às
        # recompras que ainda esperam (o capital do câmbio). O crédito dos lotes não segura mais:
        # com o lucro em ouro ele não é gasto, e segurava as chaves para sempre.
        proceeds, _credit = engine.reserve_parts(lots)
        assert view.wallet is not None
        budget = view.wallet.gold - self._settings.market_base_gold - proceeds
        # O cérebro pode limitar o ouro das chaves a uma fração do ouro total (livre + compras do
        # câmbio + pedidos de chave).
        engaged = sum(m.unit * m.quantity for m in requests)
        if bk.key_gold_share < 1.0:
            robot = await asyncio.to_thread(self.ledger.open_orders)
            bid_gold = sum(o.gold for o in robot if o.side == Side.BID.value)
            cap = math.floor((view.wallet.gold + bid_gold + engaged) * bk.key_gold_share)
            budget = min(budget, cap - engaged)
        key_names = {def_id: name for name, def_id in self._key_ids.items()}
        self._settle_keys()  # no mesmo instante da bolsa lida abaixo
        keys = {d: view.materials.get(d, 0) for d in key_names} if view.materials_at else None
        # Chave de Pedra sem o id confirmado nesta sessão do robô (a busca dela falhou, ou ninguém
        # tem anúncio nem pedido dela): não é comprada, mas a da bolsa conta para as 400 pelo id
        # conhecido. Sem isso, depois de um reinício ela valia 0 e o robô pedia chave a mais.
        unconfirmed = sum(
            view.materials.get(def_id, 0)
            for def_id, name in model.STONE_KEYS.items()
            if name not in self._key_ids and def_id not in key_names
        )
        limit = (view.config.order_limit if view.config and view.config.order_limit
                 else ORDER_LIMIT)  # fmt: skip
        open_orders = sum(1 for o in view.my_orders if o.open)
        return materials.Snapshot(
            now=now,
            gold_budget=max(0, budget),
            stones=stones,
            keys=keys,
            key_names=key_names,
            offers=offers,
            key_bids=dict(self._rivals),
            listings=listings,
            requests=requests,
            listing_headroom=max(0, view.listing_limit - view.listing_active),
            order_headroom=max(0, limit - open_orders) if mine_ok else 0,
            key_offers=key_offers,
            history=await self._history(now),
            ceiling_share=bk.key_ceiling_share,
            bid_share=bk.key_bid_share,
            keys_unconfirmed=unconfirmed + self._keys_mailed,
            stuck=frozenset(self._stuck),
            gold_capped=bk.key_gold_share < 1.0,
            requests_fresh=mine_ok,
            key_seen=frozenset(self._key_ids[n] for n in looked if n in self._key_ids),
            stone_guard=guard,
        )

    async def _stone_guard(
        self, bag: int | None, listings: Sequence[materials.Mine], goods: Sequence[Good],
        at: float, sure: bool,
    ) -> int | None:  # fmt: skip
        """A guarda das pedras desta olhada (dono, 21/12; a regra em `materials`). Não grava com a
        conta da bolsa a caminho (`sure` falso): um número baixo de passagem derrubaria a guarda.
        Grava só a olhada
        sem pedra a caminho pelo correio: com o correio desta olhada limpo, nenhum anúncio do robô
        fechado (vencido, cancelado) depois dele e nenhum dos anúncios contados na olhada que
        gravou sumido do jogo sem o livro fechar. Nas outras, a guarda conta a entrada como se a
        pedra desses anúncios ainda estivesse fora e não grava."""
        if bag is None:
            return None
        stored = await asyncio.to_thread(self.ledger.stone_guard)
        prev = materials.StoneGuard(*stored[:3]) if stored else None
        counted = stored[3] if stored else frozenset()
        listed = sum(m.quantity for m in listings)
        active = {m.ref for m in listings}
        since = prev.at if prev else at
        sold = await self._stones_sold(since)
        vanished = sum(
            g.quantity for g in goods if g.game_id in counted and g.game_id not in active
        )
        late = await asyncio.to_thread(self.ledger.closed_goods_quantity, GOOD_LISTING,
                                       model.STONE, self._mail_at)  # fmt: skip
        if not sure or not self._mail_clean or vanished or late:
            back = await asyncio.to_thread(self.ledger.closed_goods_quantity, GOOD_LISTING,
                                           model.STONE, since)  # fmt: skip
            logger.info("materials: stone guard not written (count sure %s, mail clean %s, %s "
                        "vanished, %s closed since the mail)", sure, self._mail_clean, vanished,
                        late)  # fmt: skip
            return materials.guard_peek(prev, bag, listed + vanished + back, sold)
        replayed = None
        if prev is None:
            points = await asyncio.to_thread(self.ledger.stone_points, materials.STONE_GUARD_FROM)
            history = await asyncio.to_thread(self.ledger.robot_sold, model.ITEM, model.STONE,
                                              materials.STONE_GUARD_FROM)  # fmt: skip
            prev = replayed = materials.guard_replay(points, history)
            if prev is not None:
                sold = await self._stones_sold(prev.at)
        new = (materials.guard_start(bag, listed, at) if prev is None
               else materials.guard_step(prev, bag, listed, sold, at))  # fmt: skip
        await asyncio.to_thread(self.ledger.set_stone_guard, new.kept, new.seen, new.at,
                                sorted(active))  # fmt: skip
        if stored is None:
            how = ("30% de cada entrada desde a regra dos 30%, em 20/12 às 17:40 de Brasília"
                   if replayed else "30% da bolsa e das anunciadas")  # fmt: skip
            await self._event(f"Mercado: guarda das pedras começou com {new.stones} ({how})")
        return new.stones

    async def _stones_sold(self, since: float) -> int:
        rows = await asyncio.to_thread(self.ledger.robot_sold, model.ITEM, model.STONE, since)
        return sum(q for _, q in rows)

    async def _history(self, now: float) -> materials.History:
        """As vendas em ouro de Pedra e das 4 chaves dos últimos 7 dias (o estudo grava o histórico
        do jogo a cada olhada). Sem o estudo, ou com ele falhando, não há preço de referência."""
        if self._study is None:
            return materials.History()
        since = int((now - materials.HISTORY_DAYS * DAY_S) * 1000)
        ids = (model.STONE, *model.STONE_KEYS)
        try:
            rows = await asyncio.to_thread(self._study.item_trades, ids, since)
        except sqlite3.Error as exc:
            logger.warning("market study read failed: %s", type(exc).__name__)
            return materials.History()
        stone = tuple(materials.Trade(u, q, ms / 1000) for d, u, q, ms in rows if d == model.STONE)
        keys = tuple(materials.Trade(u, q, ms / 1000) for d, u, q, ms in rows if d != model.STONE)
        return materials.History(stone, keys)

    async def _vitrine(self, name: str) -> tuple[model.Listing, ...] | None:
        """Busca `name` na vitrine em "Menor preço" e devolve os anúncios em ouro de outros
        jogadores com esse nome. None se a busca não voltou ou se a lista não dá o menor preço com
        certeza (sem ordenar e com mais anúncios do que a página traz)."""
        view = self.feed.view
        asked = self._clock()
        step = await self._do(f"vitrine: {name}", functools.partial(self._ui.search_vitrine, name))
        # O resultado de cada busca vai ao log (01/12: o preço da Pedra sumiu por horas e não dava
        # para saber se a vitrine estava sem Pedra em ouro ou se a busca falhava).
        if not step.ok:
            logger.info("vitrine %s: busca falhou (%s)", name, f"{step.why} {step.detail}".strip())
            return None
        # Só vale a página DA BUSCA: limpar filtros, Ouro e "Menor preço" trazem antes a página do
        # mercado inteiro. Em 01/12 17:08 (logo depois do reinício, CPU cheia) ela chegou por
        # último: "0 em ouro de outros, 24 na página de 5010", e a regra fixa pôs Pedra a 350.000
        # e cancelou dois pedidos de chave "acima do teto de 180.000".
        # A página vazia só vale se a tela também mostrou vazio: a da busca anterior chega a
        # qualquer hora (29/12, na bancada).
        shown = functools.partial(_page_for, view, asked, name, step.why == "vazio")
        if not await self._wait(shown):
            if _page_after(view, asked):
                others = sorted({x.name for x in view.page if not _is_for(x, name)})[:3]
                logger.info("vitrine %s: página sem o filtro da busca (%s na página de %s; %s)",
                            name, len(view.page), view.page_total, ", ".join(others))  # fmt: skip
            else:
                logger.info("vitrine %s: a página não chegou", name)
            return None
        if step.why == "sem_ordem" and view.page_total > len(view.page):
            logger.info("vitrine sem ordem para %s: %s de %s", name, len(view.page),
                        view.page_total)  # fmt: skip
            return None
        found = tuple(
            x for x in view.page
            if x.active and x.kind == model.ITEM and x.currency == model.GOLD
            and not x.mine and not x.offer_only and x.name == name and x.def_id
        )  # fmt: skip
        cheapest = min((x.unit_price for x in found), default=None)
        logger.info("vitrine %s: %s em ouro de outros (menor %s), %s na página de %s", name,
                    len(found), cheapest, len(view.page), view.page_total)  # fmt: skip
        return found

    async def _robot_requests(self, now: float, fresh: bool) -> tuple[materials.Mine, ...]:
        """Pedidos de chave do robô ainda abertos, com o que falta de cada um ("Meus pedidos").
        O que sumiu de lá (atendido, cancelado pelo dono, vencido) sai do livro."""
        view = self.feed.view
        seen = {o.id: o for o in view.my_orders}
        if fresh:
            await self._adopt_requests(now)
        out: list[materials.Mine] = []
        for good in await asyncio.to_thread(self.ledger.open_goods, GOOD_REQUEST):
            order = seen.get(good.game_id)
            if fresh and (order is None or not order.open):
                status = (OrderStatus.SOLD if order is not None and order.remaining <= 0
                          else OrderStatus.CLOSED)  # fmt: skip
                await asyncio.to_thread(self.ledger.close_good, GOOD_REQUEST, good.game_id,
                                        status, now)  # fmt: skip
                continue
            remaining = order.remaining if order is not None else good.quantity
            name = order.name if order is not None and order.name else _key_name(good)
            out.append(materials.Mine(good.game_id, good.def_id, name, good.unit, remaining,
                                      good.created_ms))  # fmt: skip
        return tuple(out)

    async def _adopt_requests(self, now: float) -> None:
        """Pedido clicado sem a confirmação do jogo que apareceu em "Meus pedidos": é do robô. Sem
        isso ele ficava fora do livro, passava das 400 e, no preço do pedido seguinte, impedia a
        tela de cancelar qualquer um dos dois."""
        self._asked = [a for a in self._asked if now - a[3] <= HOUR_S]
        if not self._asked:
            return
        known = {g.game_id for g in await asyncio.to_thread(self.ledger.open_goods, GOOD_REQUEST)}
        for order in self.feed.view.my_orders:
            if not order.open or order.id in known:
                continue
            hit = next((a for a in self._asked
                        if a[:3] == (order.def_id, order.unit_price, order.quantity)
                        and order.created_ms / 1000 >= a[3] - 60), None)  # fmt: skip
            if hit is None:
                continue
            self._asked.remove(hit)
            self._own(request=order.id)
            await asyncio.to_thread(
                self.ledger.record_good, GOOD_REQUEST, order.id, order.def_id, order.quantity,
                order.unit_price, order.created_ms, order.expires_ms,
            )  # fmt: skip
            what = f"{order.quantity} {order.name or order.def_id} a {_br(order.unit_price)}"
            await self._event(f"Mercado: achei o pedido sem confirmação: {what}")

    async def _robot_listings(self) -> tuple[materials.Mine, ...]:
        return (await self._robot_listings_seen())[0]

    async def _robot_listings_seen(self) -> tuple[tuple[materials.Mine, ...], list[Good]]:
        """Os anúncios do robô ativos no jogo e os abertos no livro. O jogo é lido depois do livro,
        sem `await` até quem chamou: a bolsa lida logo em seguida é do mesmo instante."""
        goods = await asyncio.to_thread(self.ledger.open_goods, GOOD_LISTING)
        mine = {x.id: x for x in self.feed.view.mine}
        out: list[materials.Mine] = []
        for good in goods:
            listing = mine.get(good.game_id)
            if listing is None or not listing.active:
                continue
            out.append(materials.Mine(good.game_id, good.def_id, model.STONE_NAME, good.unit,
                                      listing.quantity, good.created_ms,
                                      listing.currency))  # fmt: skip
        return tuple(out), goods

    async def _materials_execute(
        self, actions: list[materials.Action], snap: materials.Snapshot
    ) -> tuple[list[materials.Action], int | None, int]:
        """Faz as ações na ordem; devolve as que saíram, as chaves (bolsa, correio e pedidos) e o
        ouro delas que sobrou. A trava conta com os cancelamentos do plano; aqui as 400 chaves e o
        ouro são conferidos de novo com o que aconteceu de fato: cancelamento que falhou (ou
        devolveu menos, com o pedido já meio cheio) não paga compra nem pedido, que sairiam do ouro
        das recompras."""
        done: list[materials.Action] = []
        canceled: set[int] = set()
        clock = asyncio.get_running_loop().time
        started = clock()
        keys, gold = materials.keys_total(snap), snap.gold_budget
        swaps = {r: a for a in actions if a.kind is materials.Kind.BUY for r in a.after}
        there: dict[int | None, bool] = {}  # anúncio de uma troca -> ainda está na vitrine
        failed: set[int] = set()  # cancelamentos que não saíram
        for action in actions:
            if not canceled.issuperset(action.after):
                continue  # um cancelamento de que dependia não aconteceu
            # Depois do prazo, só o que termina um grupo já começado.
            owed = {r for a in actions if canceled.intersection(a.after) for r in a.after}
            if clock() - started > MATERIALS_ACT_S and not action.after and action.ref not in owed:
                logger.info("materials: out of time, left for the next look: %s",
                            _describe_material(action))  # fmt: skip
                continue
            if action.kind in KEY_ADDS and (
                keys is None or keys + action.quantity > materials.KEY_TARGET or action.gold > gold
            ):
                logger.info("materials skipped (%s keys, %s gold): %s", keys, gold,
                            _describe_material(action))  # fmt: skip
                continue
            buy = swaps.get(action.ref) if action.ref is not None else None
            if action.kind is materials.Kind.UNREQUEST and buy is not None:
                # O anúncio pode ter saído desde a leitura, ou outro cancelamento da mesma troca não
                # saiu: a compra não acontece mais, e o nosso pedido fica.
                if buy.ref not in there:
                    page = await self._vitrine(buy.name) or ()
                    there[buy.ref] = any(o.ref == buy.ref and o.quantity >= buy.quantity
                                         for o in _buyable(page, self._refused))  # fmt: skip
                if not there[buy.ref] or failed.intersection(buy.after):
                    continue
            label = _describe_material(action)
            if action.kind is materials.Kind.SELL:
                listed = await self._sell_stones(action, label, materials.stones_kept(snap))
                ok = None if listed is None else listed > 0
                if listed:  # pode sair menos que o plano: a maior pilha da mochila
                    action = replace(action, quantity=listed)
            elif action.kind is materials.Kind.BUY:
                ok = await self._buy_keys(action, label)
            elif action.kind is materials.Kind.REQUEST:
                ok = await self._request_keys(action, label)
            else:
                ok = await self._cancel_material(action, label)
            if ok is None:  # incerto: a próxima olhada lê de novo antes de agir
                if keys is not None and action.kind is materials.Kind.UNREQUEST:
                    keys -= action.quantity  # pode ter saído: o ouro dele fica guardado
                break
            if not ok:
                if action.ref is not None:
                    failed.add(action.ref)
                continue
            done.append(action)
            self._activity = True
            if action.kind in KEY_ADDS:
                keys = None if keys is None else keys + action.quantity
                gold -= action.gold
            elif action.kind is materials.Kind.UNREQUEST and action.ref is not None:
                canceled.add(action.ref)
                back = self._orders_canceled.get(action.ref, 0)
                gold += back
                keys = None if keys is None else keys - back // action.unit
        return done, keys, gold

    async def _sell_stones(self, action: materials.Action, label: str, keep: int) -> int | None:
        """Anuncia as pedras; devolve quantas saíram (0 = não anunciou, None = incerto). `keep` = a
        guarda, conferida de novo com as pilhas que a tela mostra."""
        self._created.clear()
        said = None
        for skip in range(MAX_PILES):
            step = await self._do(label, functools.partial(
                self._ui.sell_item, action.name, action.unit, action.currency, action.quantity,
                keep, materials.MIN_LISTING, skip))  # fmt: skip
            if step.ok:
                break
            # A pilha vinculada à conta aparece liberada na tela e só o servidor recusa: vai a
            # próxima. Sem próxima, o motivo é o da recusa.
            said = said or step
            if step.why != "recusado" or "vinculado" not in step.detail.casefold():
                break
        if not step.ok:
            assert said is not None
            await self._event(f"Mercado: não anunciei: {say(said.why, said.detail)}: {label}")
            return 0

        def stone(x: model.Listing) -> bool:
            return x.kind == model.ITEM and (x.def_id == action.def_id or x.name == action.name)

        def match() -> model.Listing | None:
            hits = (x for x in self._created if stone(x) and x.unit_price == action.unit
                    and x.currency == action.currency)  # fmt: skip
            return next(hits, None)

        def stray() -> model.Listing | None:
            return next((x for x in self._created if stone(x) and x.currency != action.currency),
                        None)  # fmt: skip

        await self._wait(lambda: match() is not None or stray() is not None, self.confirm_wait_s)
        created = match()
        if created is None:
            wrong = stray()
            if wrong is not None:
                await self._wrong_currency(wrong, label)
                return None
            # A tela pode ter posto menos que o plano (uma pilha só): o evento diz o que ela leu.
            await self._event(f"Mercado: anunciei e o jogo não confirmou: {label} "
                              f"(na tela: {step.detail[:120]})")  # fmt: skip
            return None
        self._own(listing=created.id)
        await asyncio.to_thread(
            self.ledger.record_good, GOOD_LISTING, created.id, model.STONE, created.quantity,
            action.unit, created.created_ms, created.expires_ms,
        )  # fmt: skip
        return created.quantity

    async def _wrong_currency(self, wrong: model.Listing, label: str) -> None:
        """O jogo criou o anúncio de Pedra noutra moeda (em 💎 no lugar de ouro, ou o contrário): o
        preço não vale nada na outra moeda. O formulário já confere a moeda antes do clique; se
        mesmo assim acontecer, tira o anúncio da vitrine na hora (o que der: com outro anúncio
        igual na tela a tela recusa), desliga a chave Mercado e avisa. Não entra no livro nem
        tenta de novo."""
        self._canceled.discard(wrong.id)
        step = await self._do("tirar o anúncio na moeda errada", lambda: self._ui.cancel_listing(
            wrong.name or model.STONE_NAME, wrong.unit_price, wrong.currency))  # fmt: skip
        out = step.ok and await self._wait(lambda: wrong.id in self._canceled, self.confirm_wait_s)
        coin = "💎" if wrong.currency == model.DIAMOND else "ouro"
        fate = ("tirei da vitrine" if out
                else "NÃO consegui tirar: tire à mão em Minhas vendas")  # fmt: skip
        logger.error("market stone listing %s created in the wrong currency (%s)", wrong.id,
                     wrong.currency)  # fmt: skip
        await self._event(
            f"Mercado: ALERTA: pedi {label} e o jogo criou o anúncio {wrong.id} com "
            f"{wrong.quantity} pedras a {_br(wrong.unit_price)} em {coin}; {fate}. Chave Mercado "
            "desligada até o dono ver"
        )
        await self._flags.set(market=False)

    async def _buy_keys(self, action: materials.Action, label: str) -> bool | None:
        """Compra chave anunciada na vitrine (G6): busca o nome de novo para o cartão estar na
        tela, confere vendedor, preço, quantidade e total no detalhe e compra."""
        ref = action.ref
        if ref is None:
            return False
        page = await self._vitrine(action.name)
        if page is None or not any(x.id == ref and x.quantity >= action.quantity for x in page):
            await self._event(f"Mercado: o anúncio sumiu ou mudou antes da compra: {label}")
            return False
        self._bought.clear()
        step = await self._do(label, lambda: self._ui.buy_listing(
            action.name, action.seller, action.unit, action.quantity))  # fmt: skip

        def came() -> bool:
            return any(b.listing_id == ref for b in self._bought)

        if not step.ok and not await self._came_anyway(step, came):
            if not _rate_limited(step):  # com calma o mesmo anúncio serve na próxima olhada
                self._refused[ref] = self._clock()
            await self._event(f"Mercado: não comprei: {say(step.why, step.detail)}: {label}")
            return False
        if not await self._wait(came, self.confirm_wait_s):
            await self._event(f"Mercado: comprei e o jogo não confirmou: {label}")
            return None
        got = next(b for b in self._bought if b.listing_id == ref)
        if got.to_mail:
            self._keys_mailed += got.quantity
        elif self._bag_seen is not None:
            self._bag_seen += got.quantity  # direto na bolsa: não é chave que saiu do correio
        return True

    async def _request_keys(self, action: materials.Action, label: str) -> bool | None:
        self._orders_created.clear()
        attempt = (action.def_id, action.unit, action.quantity, self._clock())
        self._asked.append(attempt)
        step = await self._do(
            label, lambda: self._ui.new_request(action.name, action.unit, action.quantity)
        )
        if not step.ok:
            self._asked.remove(attempt)
            await self._event(f"Mercado: não pedi: {say(step.why, step.detail)}: {label}")
            return False

        def match() -> BuyOrder | None:
            hits = (o for o in self._orders_created
                    if o.unit_price == action.unit and o.quantity == action.quantity
                    and (o.def_id == action.def_id or o.name == action.name))  # fmt: skip
            return next(hits, None)

        await self._wait(lambda: match() is not None, self.confirm_wait_s)
        created = match()
        if created is None:
            await self._event(f"Mercado: pedi e o jogo não confirmou: {label}")
            return None
        self._asked.remove(attempt)
        self._own(request=created.id)
        await asyncio.to_thread(
            self.ledger.record_good, GOOD_REQUEST, created.id, created.def_id or action.def_id,
            action.quantity, action.unit, created.created_ms, created.expires_ms,
        )  # fmt: skip
        return True

    async def _cancel_material(self, action: materials.Action, label: str) -> bool | None:
        ref = action.ref
        if ref is None:
            return False
        listing = action.kind is materials.Kind.DELIST
        diamond = listing and action.currency != model.GOLD
        # Pedra em 💎 (06/12): os anúncios do robô a 1💎 com a mesma quantidade são linhas iguais
        # na tela; o jogo cancela a primeira, e qualquer uma delas que cancelar é do robô.
        twins = [ref]
        if diamond:
            same = [m.ref for m in await self._robot_listings()
                    if m.currency == action.currency and m.unit == action.unit
                    and m.quantity == action.quantity]  # fmt: skip
            twins = same if ref in same else [ref, *same]
        if listing:
            self._canceled.difference_update(twins)
            step = await self._do(label, lambda: self._ui.cancel_listing(
                action.name, action.unit, action.currency or model.GOLD,
                action.quantity if diamond else None, len(twins)))  # fmt: skip
        else:
            self._orders_canceled.pop(ref, None)
            step = await self._do(label, lambda: self._ui.cancel_request(action.name, action.unit))
        if not step.ok:
            if not listing and step.why not in TRANSIENT:
                self._stuck[ref] = self._clock()
            await self._event(f"Mercado: não cancelei: {say(step.why, step.detail)}: {label}")
            return None if step.why == "sem_confirmacao" else False
        confirmed: Collection[int] = self._canceled if listing else self._orders_canceled
        if not await self._wait(lambda: any(i in confirmed for i in twins), self.confirm_wait_s):
            await self._event(f"Mercado: cancelei e o jogo não confirmou: {label}")
            return None
        for done in [i for i in twins if i in confirmed]:
            await asyncio.to_thread(
                self.ledger.close_good, GOOD_LISTING if listing else GOOD_REQUEST, done,
                OrderStatus.CLOSED, self._clock(),
            )  # fmt: skip
        return True

    # --- estado ----------------------------------------------------------------------------------

    def close(self) -> None:
        self.ledger.close()

    def ledger_report(self) -> dict[str, Any]:
        """O que o painel mostra do livro (síncrono: o painel chama com `asyncio.to_thread`)."""
        lots = self.ledger.lots()
        return {
            "imported": self.ledger.imported,
            "lots": [
                {"id": lot.id, "diamonds": lot.open_diamonds, "state": lot.state.value,
                 "cost_unit": lot.cost_unit, "sale_unit": lot.sale_unit, "origin": lot.origin,
                 "stuck_since": lot.flag_since, "listing_id": lot.listing_id,
                 "traded": lot.traded}
                for lot in lots
            ],
            "orders": [
                {"listing_id": o.listing_id, "side": o.side, "diamonds": o.diamonds,
                 "unit": o.gold // o.diamonds, "expires_ms": o.expires_ms}
                for o in self.ledger.open_orders()
            ],
            "result": self.ledger.exchange_result(self._clock()).to_dict(),
            "pauses": self._pauses(),
            "decisions": self.ledger.decisions(10),
            "fills": self.ledger.fills(20),
        }  # fmt: skip

    def _pauses(self) -> dict[str, Any]:
        """As pausas de mais de 20 min dos últimos dias: a soma por causa, as últimas e a de agora,
        se já passou do limite."""
        now = self._clock()
        done = self.ledger.pauses(now - PAUSE_DAYS * DAY_S)
        causes: dict[str, float] = {}
        for pause in done:
            for cause, seconds in pause.causes.items():
                causes[cause] = causes.get(cause, 0.0) + seconds
        total = Pause(0.0, sum(p.seconds for p in done), causes)
        running = None if self._pause is None else self._pause.running(now)
        return {
            "days": PAUSE_DAYS,
            "since": None if self._pause is None else self._pause.since,
            "count": len(done),
            "seconds": round(total.seconds),
            "causes": total.ranked(),
            "last": [p.to_dict() for p in done[:PAUSES_SHOWN]],
            "now": None if running is None else running.to_dict(),
        }

    @staticmethod
    def _knob_notes(bk: BrainKnobs) -> list[str]:
        k = bk.exchange
        out: list[str] = []
        defaults = engine.Knobs()
        for name, value, base in (("metade na alta", k.hold_share, defaults.hold_share),
                                  ("degrau", k.ladder_step, defaults.ladder_step),
                                  ("isca", k.bait_spread, defaults.bait_spread),
                                  ("volta ao topo", k.step_back, defaults.step_back)):  # fmt: skip
            if value != base:
                out.append(f"{name} {value:.1%}")
        out.extend(f"{side.value} pausada" for side in sorted(k.paused))
        if bk.fresh_ceiling is not None:
            out.append(f"teto de compra nova {_br(bk.fresh_ceiling)}")
        for lot, loss in sorted(k.pivots.items()):
            out.append(f"pivô do lote {lot} " + ("negado" if loss is None else f"até {loss:.1%}"))
        return out

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()
            if state in ("parado", "erro") and reason != self._last_event:
                await self._event(f"Mercado: {reason}")

    async def _event(self, message: str) -> None:
        self._last_event = message
        await self._store.add_event("mercado", message)

    def _shown(self) -> frozenset[str]:
        return _SHOWN_MATERIALS | frozenset(self._key_ids.values())

    def status(self) -> dict[str, Any]:
        s = self.state
        view = self.feed.view
        wallet = view.wallet
        base_d, base_g = self._settings.market_base_diamonds, self._settings.market_base_gold
        return {
            "mode": self._settings.market_mode,
            "state": s.state,
            "reason": s.reason,
            "since": s.since,
            "last_read_at": s.last_read_at,
            "next_read_in": max(0, round(s.next_read_at - self._clock())),
            "interval_s": round(s.interval_s),
            "schema": None if self.feed.schema is None else self.feed.schema.version,
            "hunter": view.hunter,
            "wallet": None
            if wallet is None
            else {"gold": wallet.gold, "diamonds": wallet.diamonds},
            "base": {"diamonds": base_d, "gold": base_g},
            "working": None
            if wallet is None
            else {"diamonds": wallet.diamonds - base_d, "gold": wallet.gold - base_g},
            "best_ask": s.best_ask,
            "best_bid": s.best_bid,
            "trend_per_day": s.trend_per_day,
            "plan": s.last_plan,
            "refused": s.last_refused,
            "notes": s.last_notes,
            "done": s.last_done,
            "untracked": s.untracked,
            "last_mail_at": s.last_mail_at,
            "mail_claims": s.mail_claims,
            "uncertain": [_describe_attempt(a) for a in self._uncertain],
            "materials": {k: v for k, v in view.materials.items() if k in self._shown()},
            "materials_notes": s.materials_notes,
            "materials_info": s.materials_info,
            # Painel lateral de moedas (08/12): só leitura do feed.
            "currencies": currencies.snapshot(view, self._clock(), self._owned),
            "feed": {
                "frames": self.feed.stats.frames,
                "decoded": self.feed.stats.decoded,
                "errors": self.feed.stats.wire_errors + self.feed.stats.decode_errors,
                "last_error": self.feed.stats.last_error,
            },
        }


_SHOWN_MATERIALS = frozenset({model.STONE, *model.STONE_KEYS})


def _robot(order: Order) -> engine.RobotOrder:
    return engine.RobotOrder(
        listing_id=order.listing_id,
        side=Side(order.side),
        diamonds=order.diamonds,
        gold=order.gold,
        lot_id=order.lot_id,
        expires_ms=order.expires_ms,
        created_ms=order.created_ms,
    )


class Outcome(enum.Enum):
    """Resultado de uma ação na tela: feita, pulada (recusada antes do clique: nada mudou no jogo)
    ou incerta (clicou e o jogo não confirmou: para e reconcilia na próxima olhada)."""

    OK = "feita"
    SKIP = "pulada"
    STOP = "incerta"


OK, SKIP, STOP = Outcome.OK, Outcome.SKIP, Outcome.STOP


def _minutes(seconds: float) -> str:
    return f"{round(seconds / 60)} min"


def _exchange(listing: model.Listing) -> model.ExchangeOrder | None:
    return model.exchange_order(
        {"kind": listing.kind, "currency": listing.currency, "quantity": listing.quantity,
         "total": listing.total}
    )  # fmt: skip


def _same_order(listing: model.Listing, attempt: Attempt) -> bool:
    # Pelo tamanho com que foi criada: ela pode ter trocado uma parte antes desta lista.
    quantity, total = listing.whole
    order = _exchange(replace(listing, quantity=quantity, total=total))
    # A que já vendeu inteira também é ela: sem entrar no livro, o robô compraria o lote de novo.
    return (
        listing.status in (model.ACTIVE, model.SOLD)
        and order is not None
        and order.side is attempt.side
        and order.diamonds == attempt.diamonds
        and order.gold == attempt.gold
    )


def _part(before: Order, after: Order) -> str:
    """O que uma parte levou: "vendeu 3💎 por 2.100.000 (faltam 7💎)"."""
    verb = "vendeu" if after.side == Side.ASK.value else "comprou"
    diamonds = after.traded_diamonds - before.traded_diamonds
    gold = after.traded_gold - before.traded_gold
    left = "faltam" if after.diamonds > 1 else "falta"
    return f"{verb} {diamonds}💎 por {_br(gold)} ({left} {after.diamonds}💎)"


def _took(action: engine.Action, got: Bought) -> tuple[int, int, tuple[tuple[int, int], ...]]:
    """(💎, ouro, partes do estoque) que a tomada levou de verdade, pelo que o jogo respondeu: desde
    28/12 a troca pode sair menor que a ordem do outro jogador."""
    buying = action.side is Side.BID
    diamonds, gold = (got.quantity, got.total) if buying else (got.total, got.quantity)
    if not 0 < diamonds < action.diamonds or gold <= 0:
        return action.diamonds, action.gold, action.parts
    parts: list[tuple[int, int]] = []
    need = diamonds
    for lot_id, n in action.parts:
        if need > 0:
            parts.append((lot_id, min(n, need)))
            need -= n
    return diamonds, gold, tuple(parts)


def _describe_attempt(a: Attempt) -> str:
    verb = "vender" if a.side is Side.ASK else "comprar"
    return f"{verb} {a.diamonds}💎 a {a.gold // a.diamonds:,}".replace(",", ".")


def _status(raw: str) -> str:
    return {"MARKET_STATUS_EXPIRED": "venceu", "MARKET_STATUS_CANCELED": "foi cancelada"}.get(
        raw, f"fechou ({raw})"
    )


def _describe(a: engine.Action) -> str:
    if a.kind is engine.Kind.CANCEL:
        return f"cancelar {a.diamonds}💎 a {a.unit:,}".replace(",", ".")
    if a.kind is engine.Kind.TAKE:
        what = "levar a venda" if a.side is Side.BID else "vender no lance"
        return f"{what} de {a.seller}: {a.diamonds}💎 por {a.gold:,}".replace(",", ".")
    verb = "vender" if a.side is Side.ASK else "comprar"
    return f"{verb} {a.diamonds}💎 a {a.unit:,}".replace(",", ".")


def _summary(allowed: list[engine.Action], refused: list[guard.Refusal]) -> str:
    if not allowed:
        tail = f" ({len(refused)} recusadas pela trava)" if refused else ""
        return f"Sombra: nada a fazer{tail}"
    parts = [_describe(a) for a in allowed[:6]]
    tail = f"; {len(refused)} recusadas pela trava" if refused else ""
    return "Sombra: faria " + ", ".join(parts) + tail


def _page_after(view: Any, at: float) -> bool:
    """A busca da vitrine voltou depois de `at`?"""
    return bool(view.page_at >= at)


def _is_for(listing: Any, name: str) -> bool:
    """O anúncio é do item buscado? A busca do jogo é por trecho do nome ("Pedra de Encantamento"
    também traz a "Pedra de Encantamento Bruta"), então compara por trecho."""
    return name.casefold() in str(listing.name or "").casefold()


def _page_for(view: Any, at: float, name: str, empty: bool) -> bool:
    """Chegou, depois de `at`, a página da busca de `name`: todos os anúncios com o nome buscado.
    Vazia só vale quando a tela mostrou vazio (`empty`). A página do mercado inteiro não vale."""
    page = view.page
    return bool(_page_after(view, at) and empty == (not page)
                and all(_is_for(x, name) for x in page))  # fmt: skip


def _rate_limited(step: StepResult) -> bool:
    """O jogo recusou pelo limite de ações seguidas ("Calma — muitas compras seguidas.")?"""
    return step.why == "recusado" and step.detail.casefold().startswith("calma")


def _orders_for(view: Any, at: float, name: str, empty: bool) -> bool:
    """Chegou, depois de `at`, a página de pedidos que a tela mostrou na busca de `name`? Ao abrir a
    aba o jogo refaz a busca anterior, e a página vazia dela não pode passar por esta (27/12: 5
    pedidos abertos lidos como nenhum). Vazia só vale quando a tela mostrou vazio (`empty`)."""
    page = view.order_page
    return bool(view.order_page_at >= at and empty == (not page)
                and all(_is_for(o, name) for o in page))  # fmt: skip


def _br(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def _key_name(good: Good) -> str:
    return model.STONE_KEYS.get(good.def_id, good.def_id)


MATERIALS_OFF = "chave Chaves e pedras desligada"
KEY_ADDS = frozenset({materials.Kind.REQUEST, materials.Kind.BUY})


def _buyable(
    page: Iterable[model.Listing], refused: Collection[int]
) -> tuple[materials.KeyOffer, ...]:
    """Os anúncios de chave que a tela deixa comprar. Do mesmo vendedor no mesmo preço, só o 1º: é o
    cartão que o clique abre, e o outro seria recusado por não ter a quantidade pedida."""
    out: dict[tuple[str, int], materials.KeyOffer] = {}
    for x in page:
        if x.id not in refused:
            offer = materials.KeyOffer(x.id, x.unit_price, x.quantity, x.seller)
            out.setdefault((x.seller, x.unit_price), offer)
    return tuple(out.values())


def _log_look(plan: materials.Plan, snap: materials.Snapshot, allowed: int) -> None:
    """Uma linha por olhada, para medir depois se o preço das chaves pesca (24/12: sem o orçamento
    e os pedidos dos outros no log, não dava para saber por que uma noite inteira ficou parada)."""
    p = plan.prices
    seen = sorted((o.unit, o.quantity) for page in snap.key_offers.values() for o in page)[:3]
    logger.info(
        "materials look: stone %s/%s low %s, key request %s ceiling %s, gold %s, bag %s, asked %s, "
        "vitrine %s, rivals %s, %s of %s actions",
        p.stone_ref, p.stone_day, p.stone_low, p.key_request, p.key_ceiling, snap.gold_budget,
        materials.keys_owned(snap), sum(m.quantity for m in snap.requests), seen,
        sorted(snap.key_bids.values(), reverse=True), allowed, len(plan.actions),
    )  # fmt: skip


def _materials_info(plan: materials.Plan, snap: materials.Snapshot) -> dict[str, Any]:
    """O que o painel e o cérebro veem da última olhada de chaves e pedras."""
    p = plan.prices
    return {
        "stone_ref": p.stone_ref, "stone_day": p.stone_day, "stone_floor": p.stone_floor,
        "stone_cap": p.stone_cap, "stone_low": p.stone_low,
        "stone_sell": p.stone_sell, "key_ref": p.key_ref, "key_ceiling": p.key_ceiling,
        "key_request": p.key_request, "key_max": materials.KEY_MAX,
        "key_target": materials.KEY_TARGET,
        "keys": materials.keys_owned(snap),
        "keys_coming": sum(m.quantity for m in snap.requests),
        "stones": snap.stones, "stones_listed": sum(m.quantity for m in snap.listings),
        "stones_sellable": materials.stones_sellable(snap),
        "stones_guard": (snap.stone_guard if snap.stone_guard is not None
                         else materials.stones_kept(snap)),
        "key_bids": dict(plan.key_bids), "key_rivals": dict(snap.key_bids),
        "gold_for_keys": snap.gold_budget,
        "hold_gold": plan.hold_gold,
    }  # fmt: skip


def _describe_material(a: materials.Action) -> str:
    if a.kind is materials.Kind.SELL:
        price = f"{a.unit}💎" if a.currency == model.DIAMOND else _br(a.unit)
        return f"anunciar {a.quantity} pedras a {price}"
    if a.kind is materials.Kind.DELIST:
        price = f"{a.unit}💎" if a.currency == model.DIAMOND else _br(a.unit)
        return f"tirar da vitrine {a.quantity} pedras a {price} ({a.reason})"
    if a.kind is materials.Kind.REQUEST:
        return f"pedir {a.quantity} {a.name} a {_br(a.unit)}"
    if a.kind is materials.Kind.BUY:
        return f"comprar {a.quantity} {a.name} a {_br(a.unit)} de {a.seller}"
    return f"cancelar o pedido de {a.name} a {_br(a.unit)} ({a.reason})"


__all__ = ["MarketRunner", "OrderStatus"]
