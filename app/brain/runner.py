"""Laço do cérebro de um slot: olha os gatilhos a cada minuto e, quando um dispara (e o teto de
custo deixa), chama o Claude, registra a chamada no livro e aplica o que passar no filtro.

- **Juntar gatilhos:** os do mercado que caem a menos de 20 min da última chamada de mercado
  esperam e vão juntos na próxima; no máximo 12 por dia (a revisão diária fica fora da conta).
- **Pergunta do dono e janela desconhecida** não esperam a janela de 20 min (janela: até 6 por dia,
  e a mesma janela só volta ao Claude depois de 6 h).
- **Teto:** antes de cada chamada, o gasto medido do dia e do mês (fuso do Brasil) mais uma reserva
  tem de caber em US$ 2,30 e US$ 70; e nunca mais de 60 chamadas por hora (trava de disparo).
- **Modo conselho** (`brain_auto` desligado, a 1ª semana do plano): o ajuste espera o ok do dono
  no painel e vence em 6 h. A regra de janela vale na hora (dono, 01/12).
- **Revisão das 09:00** (câmbio, Pedra e chaves) espera a 1ª leitura da vitrine de materiais feita
  depois das 09:00 e vai sem ela 2 h depois de vencer; enquanto espera, não segura os outros
  gatilhos. Em 01/12 ela saiu logo depois do restart, antes da leitura, e a revisão do dia se
  perdeu ("Sem dado de Pedra/chaves no estado").
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from app.brain import advice as adv
from app.brain import triggers as trg
from app.brain.client import Advisor, CallResult
from app.brain.prompt import SYSTEM, render
from app.market import engine
from app.market.feed import MarketFeed
from app.market.ledger import KnobRow, Ledger, LlmCall
from app.market.modals import ModalInfo, ModalRule, ModalRules, rule_for
from app.market.model import ExchangeOrder, Side, Wallet
from app.routines.flags import FlagStore
from app.state import StateStore, utcnow_iso

if TYPE_CHECKING:
    from app.market.runner import RunnerState

logger = logging.getLogger(__name__)

TICK_S = 60.0
MERGE_S = 20 * 60.0
MARKET_PER_DAY = 12
WINDOW_PER_DAY = 6
CALLS_PER_HOUR = 60
# Reserva antes de cada chamada (estimativa do plano: US$ 0,11-0,21 em xhigh).
RESERVE_USD = 0.25
ADVICE_TTL_S = 6 * 3600.0
QUEUE_TTL_S = 3600.0
MEASURE_S = 7 * 86_400.0
QUESTION_MAX = 500
HOUR_S = 3600.0
REVIEW_WAIT_S = 2 * HOUR_S


class Market(Protocol):
    """O que o cérebro lê do runner do mercado."""

    state: RunnerState
    unknown_modals: tuple[ModalInfo, ...]
    unknown_since: float | None

    def wake(self) -> None: ...


class KnobBoard:
    """Os ajustes em vigor, em memória (o motor lê a cada olhada, sem ir ao disco)."""

    def __init__(self, rows: Sequence[KnobRow] = ()) -> None:
        self._rows = list(rows)

    def replace(self, rows: Sequence[KnobRow]) -> None:
        self._rows = list(rows)

    def rows(self, now: float) -> list[KnobRow]:
        return [r for r in self._rows if r.at <= now < r.until]

    def knobs(self, now: float) -> adv.BrainKnobs:
        return adv.knobs_at(self._rows, now)


@dataclass
class BrainState:
    state: str = "desligado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    last_call_at: float | None = None


@dataclass(frozen=True, slots=True)
class _Seen:
    """O que o feed mostrava na hora da chamada (copiado no laço; a thread lê a cópia)."""

    book: tuple[ExchangeOrder, ...]
    wallet: Wallet | None
    materials: dict[str, int]


class BrainRunner:
    def __init__(
        self,
        ledger: Ledger,
        feed: MarketFeed,
        market: Market,
        flags: FlagStore,
        store: StateStore,
        rules: ModalRules,
        board: KnobBoard,
        advisor: Advisor | None,
        daily_usd: float,
        monthly_usd: float,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._ledger = ledger
        self._feed = feed
        self._market = market
        self._flags = flags
        self._store = store
        self._rules = rules
        self._board = board
        self._advisor = advisor
        self._daily_usd = daily_usd
        self._monthly_usd = monthly_usd
        self._clock = clock
        self._sleep = sleep
        self.state = BrainState()
        self._queue: dict[str, tuple[trg.Trigger, float]] = {}
        self._review_due: float | None = None  # quando a revisão do dia começou a esperar
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()

    # --- laço ------------------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            # Limpa antes do tick: um "acorda" que chega durante a chamada (minutos) fica guardado.
            self._wake.clear()
            delay = await self.tick()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)

    def wake(self) -> None:
        """Roda o próximo tick já (o painel ligou o cérebro ou mudou o modo)."""
        self._wake.set()

    async def tick(self) -> float:
        # Sem lock aqui: a chamada ao Claude leva minutos e o "Aplicar"/"Desfazer" do painel não
        # podem esperar por ela. O lock só cerca as escritas dos ajustes (aqui, no approve e no
        # reset); o laço é uma tarefa só, então dois ticks nunca correm juntos.
        now = self._clock()
        await asyncio.to_thread(self._ledger.expire_advice, now - ADVICE_TTL_S, now)
        if not self._flags.flags.brain:
            await self._set("desligado", "cérebro desligado no painel")
            return TICK_S
        if self._advisor is None or not await asyncio.to_thread(self._advisor.has_key):
            await self._set("parado", "sem a chave da API (ANTHROPIC_API_KEY no secrets.env)")
            return TICK_S
        await self._step(now)
        return TICK_S

    async def _step(self, now: float) -> None:
        marks = await asyncio.to_thread(self._ledger.brain_marks)
        question = await asyncio.to_thread(self._ledger.pending_question)
        window, window_trigger = self._window(marks, now)
        await self._collect(marks, now)
        market_due = [t for t, _ in self._queue.values()]
        review_wait = self._review_wait(now, market_due)
        if review_wait is not None:  # a revisão fica na fila; o resto segue sem ela
            market_due = [t for t in market_due if t.kind != "revisao"]
        category, fired = self._choose(question, window_trigger, market_due)
        if category is None:
            await self._set("esperando", review_wait or "nenhum gatilho agora")
            return
        if category in ("mercado", "revisao"):
            hold = await self._market_hold(now, category)
            if hold:
                await self._set("esperando", hold)
                return
        if category == "janela":
            used = await asyncio.to_thread(
                self._ledger.llm_count_since, trg.brt_day_start(now), ("janela",)
            )
            if used >= WINDOW_PER_DAY:
                await self._set("esperando", f"janelas do dia já perguntadas ({WINDOW_PER_DAY})")
                return
        blocked = await self._budget(now)
        if blocked:
            await self._set("teto", blocked)
            return
        await self._call(now, category, fired, question, window)

    def _window(
        self, marks: Mapping[str, float], now: float
    ) -> tuple[ModalInfo | None, trg.Trigger | None]:
        if not self._market.unknown_modals or self._market.unknown_since is None:
            return None, None
        info = self._market.unknown_modals[0]
        found = trg.window_trigger(info.signature, marks, now)
        return (info, found) if found is not None else (None, None)

    async def _collect(self, marks: Mapping[str, float], now: float) -> None:
        """Gatilhos do mercado entram na fila e esperam a próxima chamada (até 1 h)."""
        self._queue = {k: v for k, v in self._queue.items() if now - v[1] <= QUEUE_TTL_S}
        if not self._flags.flags.market or self._feed.view.wallet is None:
            return
        book = tuple(self._feed.view.book)  # cópia no laço: o feed muda enquanto a thread lê
        found = await asyncio.to_thread(self._market_found, marks, now, book)
        review = trg.daily_review(marks, now)
        for t in [*found, *([review] if review else [])]:
            self._queue.setdefault(t.key, (t, now))

    def _market_found(
        self, marks: Mapping[str, float], now: float, book_now: Sequence[ExchangeOrder]
    ) -> list[trg.Trigger]:
        points = self._ledger.prices(now - trg.STALL_S - trg.STALL_GAP_S)
        fills = self._ledger.robot_fill_times(now - trg.FILLS_WINDOW_S)
        last = self._ledger.robot_fill_times(now - trg.STALL_S)
        robot = {o.listing_id for o in self._ledger.open_orders()}
        book = [o for o in book_now if o.id not in robot]
        return trg.market_triggers(now, points, fills, book, self._ledger.lots(), marks, last)

    @staticmethod
    def _choose(
        question: tuple[int, str] | None,
        window: trg.Trigger | None,
        market: list[trg.Trigger],
    ) -> tuple[str | None, list[trg.Trigger]]:
        """A categoria da chamada e os gatilhos que vão nela (a fila do mercado vai junto)."""
        if question is not None:
            ask = trg.Trigger("pergunta", "pergunta", question[1][:120])
            return "pergunta", [ask, *([window] if window else []), *market]
        if window is not None:
            return "janela", [window, *market]
        if market:
            review = any(t.kind == "revisao" for t in market)
            return ("revisao" if review else "mercado"), market
        return None, []

    def _review_wait(self, now: float, due: Sequence[trg.Trigger]) -> str | None:
        """Por que a revisão das 09:00 ainda espera, ou None quando ela pode ir (ou não venceu).

        Ela é de câmbio, Pedra e chaves: espera a 1ª leitura da vitrine de materiais feita depois
        das 09:00. A leitura só roda nas olhadas em que o câmbio não agiu (a cada 30 min); com o
        mercado pausado pelas masmorras ou o câmbio agindo toda vez, a revisão vai sem ela 2 h
        depois de vencer."""
        if not any(t.kind == "revisao" for t in due):
            return None
        start = trg.review_start(now)
        read = self._market.state.materials_read_at
        if read is not None and read >= start:
            return None
        if self._review_due is None or self._review_due < start:
            self._review_due = now
        waited = now - self._review_due
        if waited >= REVIEW_WAIT_S:
            return None
        left = math.ceil((REVIEW_WAIT_S - waited) / 60)
        return f"revisão das 09:00 espera a leitura de Pedra e chaves (vai sem ela em {left} min)"

    async def _market_hold(self, now: float, category: str) -> str | None:
        if category == "mercado":
            last = await asyncio.to_thread(self._ledger.last_llm_at, ("mercado", "revisao"))
            if last is not None and now - last < MERGE_S:
                left = int((MERGE_S - (now - last)) // 60) + 1
                return f"juntando gatilhos do mercado (chama em {left} min)"
            used = await asyncio.to_thread(
                self._ledger.llm_count_since, trg.brt_day_start(now), ("mercado",)
            )
            if used >= MARKET_PER_DAY:
                return f"gatilhos do dia já usados ({MARKET_PER_DAY})"
        return None

    async def _budget(self, now: float) -> str | None:
        day = await asyncio.to_thread(self._ledger.llm_cost_since, trg.brt_day_start(now))
        month = await asyncio.to_thread(self._ledger.llm_cost_since, trg.brt_month_start(now))
        hour = await asyncio.to_thread(self._ledger.llm_count_since, now - HOUR_S)
        if month + RESERVE_USD > self._monthly_usd:
            return f"teto do mês: US$ {month:.2f} de {self._monthly_usd:.2f}"
        if day + RESERVE_USD > self._daily_usd:
            return f"teto do dia: US$ {day:.2f} de {self._daily_usd:.2f}"
        if hour >= CALLS_PER_HOUR:
            return f"trava de disparo: {CALLS_PER_HOUR} chamadas na última hora"
        return None

    # --- chamada ---------------------------------------------------------------------------------

    async def _call(
        self,
        now: float,
        category: str,
        fired: list[trg.Trigger],
        question: tuple[int, str] | None,
        window: ModalInfo | None,
    ) -> None:
        assert self._advisor is not None
        view = self._feed.view
        seen = _Seen(tuple(view.book), view.wallet, dict(view.materials))
        state = await asyncio.to_thread(self._context, now, fired, question, window, seen)
        await self._set("chamando", f"perguntando ao Claude ({', '.join(t.kind for t in fired)})")
        result = await self._advisor.advise(SYSTEM, render(state))
        done = self._clock()
        self.state.last_call_at = done
        status = "erro" if result.advice is None else "nota"
        call_id = await asyncio.to_thread(self._record, done, category, fired, result, status)
        keys = [t.key for t in fired if t.kind != "pergunta"]
        await asyncio.to_thread(self._ledger.set_brain_marks, keys, done)
        for t in fired:
            self._queue.pop(t.key, None)
        if question is not None:
            await asyncio.to_thread(self._ledger.answer_question, question[0], call_id, done)
        if result.advice is None:
            await self._event(f"Cérebro: chamada sem resposta útil ({result.error})")
            await self._set("erro", result.error or "erro")
            return
        advice = result.advice
        if window is not None:
            await self._window_rule(window, advice, call_id, done)
        lots = {lot.id: lot for lot in await asyncio.to_thread(self._ledger.lots)}
        mid = await asyncio.to_thread(self._mid, tuple(self._feed.view.book))
        recent = await asyncio.to_thread(self._ledger.knobs_since, done - adv.DAY_S)
        rows, cut = adv.to_rows(advice, done, mid, lots, call_id, recent)
        cost = f"US$ {result.cost_usd:.2f}"
        if rows and self._flags.flags.brain_auto:
            async with self._lock:
                await asyncio.to_thread(self._ledger.add_knobs, rows)
                await asyncio.to_thread(self._ledger.set_llm_status, call_id, "aplicado", done)
                await self._reload(done)
            self._market.wake()
            await self._event(f"Cérebro aplicou: {'; '.join(adv.describe(advice))} ({cost})")
        elif rows:
            await asyncio.to_thread(self._ledger.set_llm_status, call_id, "conselho", done)
            await self._event(
                f"Cérebro aconselha (aprovar no painel): {'; '.join(adv.describe(advice))} ({cost})"
            )
        if cut:
            await self._event(f"Cérebro: cortado pelo código: {'; '.join(cut)}")
        if advice.nota:
            await self._event(f"Cérebro ({category}): {advice.nota[:300]}")
        await self._set("esperando", f"última chamada: {category} ({cost})")

    def _record(
        self,
        at: float,
        category: str,
        fired: list[trg.Trigger],
        result: CallResult,
        status: str,
    ) -> int:
        payload = None if result.advice is None else result.advice.model_dump()
        return self._ledger.record_llm_call(
            LlmCall(
                at=at,
                category=category,
                triggers=[t.to_dict() for t in fired],
                model=result.model,
                effort=result.effort,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cache_read=result.cache_read,
                cache_write=result.cache_write,
                latency_ms=result.latency_ms,
                cost_usd=result.cost_usd,
                request_id=result.request_id,
                stop_reason=result.stop_reason,
                error=result.error,
                advice=payload,
                status=status,
            )
        )

    async def _window_rule(
        self, window: ModalInfo, advice: adv.Advice, call_id: int, at: float
    ) -> None:
        choice = advice.janela
        if choice is None:
            await self._event("Cérebro: janela desconhecida sem resposta; o robô segue parado")
            return
        rule = rule_for(window, choice.botao, choice.nome)
        if isinstance(rule, str):
            await self._event(
                f"Cérebro: janela '{choice.nome}' sem regra ({rule}); o robô segue "
                f"parado até você fechar na tela remota. {choice.motivo[:200]}"
            )
            return
        if self._rules.add(rule):
            await asyncio.to_thread(
                self._ledger.add_modal_rule,
                rule.cls,
                rule.label,
                rule.name,
                rule.title,
                at,
                call_id,
                rule.place,
            )
        self._market.wake()
        await self._event(
            f"Cérebro: janela '{rule.name}' ganhou regra: fecha pelo "
            f"'{rule.label}' ({choice.motivo[:200]})"
        )

    def _mid(self, book: Sequence[ExchangeOrder]) -> float | None:
        robot = {o.listing_id for o in self._ledger.open_orders()}
        market = [o for o in book if o.active and o.id not in robot]
        return engine.mid(market)

    # --- painel ----------------------------------------------------------------------------------

    async def ask(self, question: str) -> None:
        text = " ".join(question.split())[:QUESTION_MAX]
        if not text:
            return
        await asyncio.to_thread(self._ledger.add_question, self._clock(), text)
        await self._event(f"Cérebro: pergunta do dono: {text[:200]}")
        self._wake.set()

    async def approve(self, call_id: int) -> str | None:
        """Aplica um conselho; devolve o motivo quando não dá."""
        now = self._clock()
        async with self._lock:
            call = await asyncio.to_thread(self._ledger.llm_call, call_id)
            if call is None or call["status"] != "conselho" or call["advice"] is None:
                return "conselho não está mais esperando"
            if now - float(call["at"]) > ADVICE_TTL_S:
                return "conselho vencido"
            advice = adv.Advice.model_validate(call["advice"])
            lots = {lot.id: lot for lot in await asyncio.to_thread(self._ledger.lots)}
            mid = await asyncio.to_thread(self._mid, tuple(self._feed.view.book))
            recent = await asyncio.to_thread(self._ledger.knobs_since, now - adv.DAY_S)
            rows, cut = adv.to_rows(advice, now, mid, lots, call_id, recent)
            if not await asyncio.to_thread(
                self._ledger.set_llm_status, call_id, "aplicado", now, "conselho"
            ):
                return "conselho não está mais esperando"
            await asyncio.to_thread(self._ledger.add_knobs, rows)
            await self._reload(now)
        self._market.wake()
        tail = f" (cortado: {'; '.join(cut)})" if cut else ""
        await self._event(
            f"Cérebro: conselho aprovado no painel: {'; '.join(adv.describe_rows(rows))}{tail}"
        )
        return None

    async def reject(self, call_id: int) -> str | None:
        now = self._clock()
        ok = await asyncio.to_thread(
            self._ledger.set_llm_status, call_id, "recusado", now, "conselho"
        )
        if not ok:
            return "conselho não está mais esperando"
        await self._event("Cérebro: conselho recusado no painel")
        return None

    async def reset(self) -> int:
        now = self._clock()
        async with self._lock:
            ended = await asyncio.to_thread(self._ledger.end_knobs, now)
            await self._reload(now)
        self._market.wake()
        if ended:
            await self._event("Cérebro: ajustes desfeitos no painel; o motor volta ao padrão")
        return ended

    async def load(self) -> None:
        """No boot: os ajustes ainda em vigor e as regras de janela aprendidas."""
        now = self._clock()
        await self._reload(now)
        for cls, label, name, title, place in await asyncio.to_thread(self._ledger.modal_rules):
            self._rules.add(ModalRule(cls, label, name, title, place))

    async def _reload(self, now: float) -> None:
        self._board.replace(await asyncio.to_thread(self._ledger.knobs_since, now))

    def status(self) -> dict[str, Any]:
        """O card do cérebro no painel. Lê o livro: chamar fora do laço (`asyncio.to_thread`)."""
        now = self._clock()
        s = self.state
        calls = self._ledger.llm_calls(10)
        pending = next((c for c in calls if c["status"] == "conselho"), None)
        day = self._ledger.llm_cost_since(trg.brt_day_start(now))
        month = self._ledger.llm_cost_since(trg.brt_month_start(now))
        advisor = self._advisor if self._advisor is not None and self._advisor.has_key() else None
        return {
            "state": s.state,
            "reason": s.reason,
            "since": s.since,
            # Sem chave no arquivo, o painel mostra o cérebro sem modelo (como antes da chave).
            "model": None if advisor is None else advisor.model,
            "effort": None if advisor is None else advisor.effort,
            "cost": {
                "day": round(day, 4),
                "month": round(month, 4),
                "day_cap": self._daily_usd,
                "month_cap": self._monthly_usd,
            },
            "pending": None if pending is None else _call_view(pending),
            "active": adv.describe_rows(self._board.rows(now)),
            "calls": [_call_view(c) for c in calls],
            "rules": [{"name": r.name, "label": r.label} for r in self._rules.learned()],
            "queued": [t.detail for t, _ in self._queue.values()],
            "measure": self._measure(now),
        }

    def _measure(self, now: float) -> dict[str, Any]:
        """Lucro por hora dos ciclos fechados com ajuste do cérebro em vigor e sem (7 dias)."""
        since = now - MEASURE_S
        spans = sorted(
            (max(r.at, since), min(r.until, now)) for r in self._ledger.knobs_since(since)
        )
        merged: list[list[float]] = []
        for start, end in spans:
            if end <= start:
                continue
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        on_s = sum(end - start for start, end in merged)
        on_gold = off_gold = 0
        for c in self._ledger.cycles_since(since):
            inside = any(start <= c["closed_at"] < end for start, end in merged)
            if inside:
                on_gold += int(c["profit_gold"])
            else:
                off_gold += int(c["profit_gold"])
        off_s = max(0.0, (now - since) - on_s)
        return {
            "on_hours": round(on_s / HOUR_S, 1),
            "on_gold_hour": None if on_s < HOUR_S else int(on_gold / (on_s / HOUR_S)),
            "off_hours": round(off_s / HOUR_S, 1),
            "off_gold_hour": None if off_s < HOUR_S else int(off_gold / (off_s / HOUR_S)),
        }

    # --- estado para o prompt --------------------------------------------------------------------

    def _context(
        self,
        now: float,
        fired: list[trg.Trigger],
        question: tuple[int, str] | None,
        window: ModalInfo | None,
        seen: _Seen,
    ) -> dict[str, Any]:
        orders = self._ledger.open_orders()
        robot = {o.listing_id for o in orders}
        market = [o for o in seen.book if o.active and o.id not in robot]
        wallet = seen.wallet
        lots = self._ledger.lots()
        ms = self._market.state
        points = self._ledger.prices(now - 24 * HOUR_S)
        hourly: dict[int, tuple[int | None, int | None]] = {}
        for p in points:
            hourly[int(p.at // HOUR_S)] = (p.best_ask, p.best_bid)
        calls = [c for c in self._ledger.llm_calls(5) if c["advice"]][:3]
        return {
            "agora": _brt(now),
            "gatilhos": [t.to_dict() for t in fired],
            "pergunta_do_dono": None if question is None else question[1],
            "janela": None if window is None else window.to_prompt(),
            "carteira": None
            if wallet is None
            else {"ouro": wallet.gold, "cristal": wallet.diamonds},
            "lucro_em_ouro_ligado": self._flags.flags.gold_profit,
            "book": {
                side.value: [
                    [r.price, r.diamonds, r.seller, r.count] for r in engine.rows(market, side)[:10]
                ]
                for side in (Side.ASK, Side.BID)
            },
            "ordens_do_robo": [
                {
                    "lado": o.side,
                    "cristal": o.diamonds,
                    "unidade": o.gold // max(1, o.diamonds),
                    "lote": o.lot_id,
                    "idade_h": round((now - o.created_ms / 1000) / HOUR_S, 1)
                    if o.created_ms
                    else None,
                }
                for o in orders
            ],
            "lotes": [
                {
                    "id": lot.id,
                    "cristal": lot.open_diamonds,
                    "estado": lot.state.value,
                    "custo": lot.cost_unit,
                    "vendido_a": lot.sale_unit,
                    "travado_h": None
                    if lot.flag_since is None
                    else round((now - lot.flag_since) / HOUR_S, 1),
                }
                for lot in lots
            ],
            "ciclos_recentes": self._ledger.cycles_since(now - 3 * 86_400.0, 20),
            "lucro_total": self._ledger.profit(),
            "precos_por_hora_24h": [
                [_brt(h * HOUR_S), a, b] for h, (a, b) in sorted(hourly.items())
            ],
            "tendencia_por_dia": ms.trend_per_day,
            "motor": {
                "notas": ms.last_notes,
                "plano": ms.last_plan[:8],
                "recusas": ms.last_refused[:5],
                "materiais": ms.materials_notes,
            },
            "materiais_na_bolsa": seen.materials,
            # Chaves e pedras (20/12): preços do histórico, teto, piso, pedidos e o ouro delas.
            "chaves_e_pedras": ms.materials_info,
            "ajustes_em_vigor": adv.describe_rows(self._board.rows(now)),
            "notas_anteriores": [
                {"quando": _brt(float(c["at"])), "nota": c["advice"]["nota"]} for c in calls
            ],
        }

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()

    async def _event(self, message: str) -> None:
        await self._store.add_event("cerebro", message)


def _call_view(c: Mapping[str, Any]) -> dict[str, Any]:
    advice = c.get("advice")
    parsed = None
    if isinstance(advice, dict):
        try:
            parsed = adv.Advice.model_validate(advice)
        except ValueError:
            parsed = None
    return {
        "id": c["id"],
        "at": _iso(float(c["at"])),
        "category": c["category"],
        "triggers": [t.get("detail", "") for t in c.get("triggers") or []],
        "status": c["status"],
        "cost_usd": round(float(c["cost_usd"]), 4),
        "tokens": {
            "in": c["input_tokens"],
            "out": c["output_tokens"],
            "cache_read": c["cache_read"],
        },
        "latency_ms": c["latency_ms"],
        "error": c["error"],
        "note": None if parsed is None else parsed.nota,
        "asks": [] if parsed is None else adv.describe(parsed),
        "window": None if parsed is None or parsed.janela is None else parsed.janela.nome,
    }


def _brt(at: float) -> str:
    return time.strftime("%d/%m %H:%M", time.gmtime(at + trg.BRT_OFFSET_S))


def _iso(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
