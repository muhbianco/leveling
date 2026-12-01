"""Quando o cérebro é chamado (plano, seção 7, "Gatilhos"). Funções puras: o runner passa o estado
e as marcas de quando cada gatilho disparou por último.

| Gatilho | Espera |
|---|---|
| Topo acessível (venda ou compra) andou mais de 5% em 1 h | 2 h |
| 3 ou mais fills nossos em 10 min (despejo ou varredura) | 1 h |
| Isca no book (lance a menos de 1% da menor venda) | 2 h |
| Lote travado: compra há 6 h, venda há 24 h (quando o pivô dele pode valer) | 12 h por lote |
| Giro parado: nenhuma ordem do robô encheu em 6 h, com o robô olhando o tempo todo | 6 h |
| Revisão diária às 09:00 BRT (pedras e chaves junto) | 1 por dia |
| Janela desconhecida parando o robô (01/12) | 6 h por janela |
"""

from __future__ import annotations

import calendar
import itertools
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.market import engine
from app.market.ledger import Lot, LotState, PricePoint
from app.market.model import ExchangeOrder, Side

HOUR_S = 3600.0
BRT_OFFSET_S = -3 * HOUR_S  # America/Sao_Paulo, sem horário de verão desde 2019
PRICE_MOVE = 0.05
PRICE_MOVE_WAIT_S = 2 * HOUR_S
FILLS_BURST = 3
FILLS_WINDOW_S = 10 * 60.0
FILLS_WAIT_S = 1 * HOUR_S
BAIT_SPREAD = engine.BAIT_SPREAD
BAIT_WAIT_S = 2 * HOUR_S
# Revisão de 01/12: o lote vai ao cérebro quando o pivô decidido por ele pode valer no motor
# (engine.BRAIN_PIVOT_*), não 3 dias depois.
STUCK_BUY_S = engine.BRAIN_PIVOT_BUY_AFTER_S
STUCK_SELL_S = engine.BRAIN_PIVOT_SELL_AFTER_S
STUCK_WAIT_S = 12 * HOUR_S
REVIEW_HOUR = 9
WINDOW_WAIT_S = 6 * HOUR_S
# Giro parado (revisão de 01/12, dono: "a ideia do cérebro é principalmente manter o lucro
# girando"): 6 h sem fill do robô com o robô olhando o mercado (um preço gravado por olhada, sem
# buraco maior que 30 min; masmorra, keeper fora e reconexão não contam).
STALL_S = 6 * HOUR_S
STALL_WAIT_S = 6 * HOUR_S
STALL_GAP_S = 30 * 60.0


@dataclass(frozen=True, slots=True)
class Trigger:
    key: str  # marca da espera ("preco", "lote:12", "janela:classe:x"...)
    kind: str  # preco | fills | isca | lote | revisao | janela | pergunta
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"key": self.key, "kind": self.kind, "detail": self.detail}


def _cooled(marks: Mapping[str, float], key: str, wait_s: float, now: float) -> bool:
    last = marks.get(key)
    return last is None or now - last >= wait_s


def _near(points: Sequence[PricePoint], at: float, slack_s: float = 15 * 60.0) -> PricePoint | None:
    best: PricePoint | None = None
    for p in points:
        if abs(p.at - at) <= slack_s and (best is None or abs(p.at - at) < abs(best.at - at)):
            best = p
    return best


def price_move(points: Sequence[PricePoint], now: float) -> Trigger | None:
    """O topo acessível de venda ou de compra andou mais de 5% contra o de 1 h atrás."""
    if not points:
        return None
    latest = max(points, key=lambda p: p.at)
    before = _near(points, now - HOUR_S)
    if before is None or now - latest.at > 15 * 60.0:
        return None
    for name, a, b in (
        ("venda", before.best_ask, latest.best_ask),
        ("compra", before.best_bid, latest.best_bid),
    ):
        if a and b and abs(b / a - 1) > PRICE_MOVE:
            return Trigger(
                "preco", "preco", f"topo de {name} de {a:,} para {b:,} em 1 h".replace(",", ".")
            )
    return None


def fills_burst(fill_times: Iterable[float], now: float) -> Trigger | None:
    recent = [t for t in fill_times if now - t <= FILLS_WINDOW_S]
    if len(recent) >= FILLS_BURST:
        return Trigger("fills", "fills", f"{len(recent)} ordens do robô encheram em 10 min")
    return None


def bait(book: Sequence[ExchangeOrder]) -> Trigger | None:
    """Lance de rival a menos de 1% da menor venda (ou venda colada no maior lance)."""
    rivals = [o for o in book if o.active and not o.mine]
    ask = engine.best(rivals, Side.ASK, accessible=False)
    bid = engine.best(rivals, Side.BID, accessible=False)
    if ask is None or bid is None:
        return None
    if bid >= ask * (1 - BAIT_SPREAD):
        return Trigger(
            "isca", "isca", f"lance {bid:,.0f} colado na venda {ask:,.0f}".replace(",", ".")
        )
    return None


def stalled(
    points: Sequence[PricePoint], fill_times: Iterable[float], now: float
) -> Trigger | None:
    """Nenhuma ordem do robô encheu nas últimas 6 h, e o robô olhou o mercado o tempo todo."""
    if any(now - t <= STALL_S for t in fill_times):
        return None
    seen = sorted(p.at for p in points if now - STALL_S - STALL_GAP_S <= p.at <= now)
    if not seen or seen[0] > now - STALL_S + STALL_GAP_S or now - seen[-1] > STALL_GAP_S:
        return None
    if any(b - a > STALL_GAP_S for a, b in itertools.pairwise(seen)):
        return None
    return Trigger("giro", "giro", f"nenhuma ordem do robô encheu em {STALL_S / HOUR_S:.0f} h")


def stuck_lots(lots: Iterable[Lot], now: float) -> list[Trigger]:
    out: list[Trigger] = []
    for lot in lots:
        if lot.flag_since is None:
            continue
        hours = (now - lot.flag_since) / HOUR_S
        if lot.state is LotState.BUYING and now - lot.flag_since >= STUCK_BUY_S:
            out.append(
                Trigger(
                    f"lote:{lot.id}", "lote", f"recompra do lote {lot.id} travada há {hours:.0f} h"
                )
            )
        elif lot.state is not LotState.BUYING and now - lot.flag_since >= STUCK_SELL_S:
            out.append(
                Trigger(
                    f"lote:{lot.id}", "lote", f"venda do lote {lot.id} sem lucro há {hours:.0f} h"
                )
            )
    return out


def review_start(now: float) -> float:
    """09:00 BRT do dia (BRT) de `now`, em epoch."""
    local = now + BRT_OFFSET_S
    day = local - local % 86_400.0
    return day + REVIEW_HOUR * HOUR_S - BRT_OFFSET_S


def daily_review(marks: Mapping[str, float], now: float) -> Trigger | None:
    start = review_start(now)
    if now < start:
        return None
    last = marks.get("revisao")
    if last is not None and last >= start:
        return None
    return Trigger("revisao", "revisao", "revisão diária das 09:00 (câmbio, pedras e chaves)")


def market_triggers(
    now: float,
    points: Sequence[PricePoint],
    fill_times: Sequence[float],
    book: Sequence[ExchangeOrder],
    lots: Sequence[Lot],
    marks: Mapping[str, float],
    last_fills: Sequence[float] | None = None,
) -> list[Trigger]:
    """Os gatilhos do mercado já fora da espera de cada um (a revisão diária vem à parte).
    `points` cobre as últimas 6 h e meia; `last_fills`, os fills do robô das últimas 6 h (giro
    parado; sem ele, vale `fill_times`)."""
    out: list[Trigger] = []
    waits = {"preco": PRICE_MOVE_WAIT_S, "fills": FILLS_WAIT_S, "isca": BAIT_WAIT_S,
             "giro": STALL_WAIT_S}  # fmt: skip
    last = fill_times if last_fills is None else last_fills
    found_all = (price_move(points, now), fills_burst(fill_times, now), bait(book),
                 stalled(points, last, now))  # fmt: skip
    for found in found_all:
        if found is not None and _cooled(marks, found.key, waits[found.key], now):
            out.append(found)
    out.extend(t for t in stuck_lots(lots, now) if _cooled(marks, t.key, STUCK_WAIT_S, now))
    return out


def window_trigger(signature: str, marks: Mapping[str, float], now: float) -> Trigger | None:
    key = f"janela:{signature}"
    if not _cooled(marks, key, WINDOW_WAIT_S, now):
        return None
    return Trigger(key, "janela", "janela desconhecida parando o robô")


def brt_day_start(now: float) -> float:
    local = now + BRT_OFFSET_S
    return local - local % 86_400.0 - BRT_OFFSET_S


def brt_month_start(now: float) -> float:
    tm = time.gmtime(now + BRT_OFFSET_S)
    first = time.struct_time((tm.tm_year, tm.tm_mon, 1, 0, 0, 0, 0, 0, 0))
    return calendar.timegm(first) - BRT_OFFSET_S
