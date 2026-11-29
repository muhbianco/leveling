"""Motor do câmbio: dado o book, os lotes e o saldo, as ordens que o robô quer agora. Função pura
(sem I/O nem relógio próprio), como `policy.py`: a tabela inteira cabe em teste.

Regras do dono (docs/mercado/plano.md, seção 4b):
- base intocável (100💎 + 30M de ouro); todo o resto é giro, sem teto de %;
- vende só lote com custo, a custo + 1 no mínimo; recompra no máximo à média das vendas - 1;
- preço: topo acessível (1 melhor que o melhor lote de até 30💎), na página 1 (10 linhas por lado);
  parede (> 30💎) de outro jogador não se disputa: lote grande nosso empata, não passa;
- saiu da página 1 (ou vai vencer, 24 h) → reposiciona;
- pivô: na venda segura (perda só com queda forte e lote > 72 h); na recompra entra com até 3% de
  perda depois de 12 h de alta.

A trava (`guard.py`) confere tudo de novo antes de qualquer clique.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from app.market.ledger import Lot, LotState, PricePoint
from app.market.model import ExchangeOrder, Side, Wallet

SIZES = frozenset({5, 10, 15, 50})
# Ordem de preferência dos lotes de cada lado (regra 8: 5/10/15/50, até 6 por lado).
SIZE_PRIORITY = (10, 5, 15, 50, 10, 50)
MAX_PER_SIDE = 6
PAGE_ROWS = 10
WALL = 30
RENEW_BEFORE_S = 30 * 60
DAY_S = 86_400.0

# Pivô (seção 4b, decidido pelo histórico de 21-29/11).
PIVOT_SELL_LOSS = 0.05
PIVOT_SELL_AFTER_S = 72 * 3600.0
PIVOT_SELL_DROP_PER_DAY = -0.02
PIVOT_SELL_PER_DAY = 1
PIVOT_BUY_LOSS = 0.03
PIVOT_BUY_AFTER_S = 12 * 3600.0
PIVOT_BUY_PER_DAY = 2


class Kind(StrEnum):
    POST = "postar"
    CANCEL = "cancelar"


@dataclass(frozen=True, slots=True)
class Base:
    diamonds: int
    gold: int


@dataclass(frozen=True, slots=True)
class RobotOrder:
    """Ordem de câmbio aberta que o robô criou (o livro guarda o id do `MarketCreated`)."""

    listing_id: int
    side: Side
    diamonds: int
    gold: int
    lot_id: int | None
    expires_ms: int

    @property
    def unit(self) -> int:
        return self.gold // self.diamonds


@dataclass(frozen=True, slots=True)
class Trend:
    """Variação diária do menor ask acessível nos últimos 3 dias (fração; 0,05 = +5%/dia) e quantos
    dos últimos 2 dias caíram mais que 2%. None quando falta série."""

    per_day: float | None = None
    down_days: int = 0


@dataclass(frozen=True, slots=True)
class Snapshot:
    now: float
    wallet: Wallet
    base: Base
    book: tuple[ExchangeOrder, ...]
    lots: tuple[Lot, ...]
    robot_orders: tuple[RobotOrder, ...] = ()
    deposit: int = 1
    listing_headroom: int = 0
    fresh_ceiling: int | None = None
    trend: Trend = field(default_factory=Trend)
    pivots_today: Mapping[str, int] = field(default_factory=dict)
    # Jogadores que o robô nunca ultrapassa no book (minúsculas): MARKET_FRIENDS.
    friends: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Action:
    kind: Kind
    side: Side
    diamonds: int
    unit: int
    reason: str
    lot_id: int | None = None
    listing_id: int | None = None
    pivot: bool = False

    @property
    def gold(self) -> int:
        return self.unit * self.diamonds

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = self.kind.value
        data["side"] = self.side.value
        data["gold"] = self.gold
        return data


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Action, ...]
    notes: tuple[str, ...]
    # Lote -> está "travado" (sem venda com lucro / acima do teto) agora? O runner guarda desde
    # quando.
    flags: Mapping[int, bool]


# --- book ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """Uma linha da tela: ordens iguais do mesmo jogador viram uma linha ("x3" na tela)."""

    price: float
    diamonds: int
    seller: str
    count: int


def rows(orders: Iterable[ExchangeOrder], side: Side) -> list[Row]:
    grouped: Counter[tuple[float, int, str]] = Counter(
        (o.price, o.diamonds, o.seller) for o in orders if o.side is side and o.active
    )
    out = [Row(p, d, s, n) for (p, d, s), n in grouped.items()]
    out.sort(key=lambda r: r.price, reverse=side is Side.BID)
    return out


def best(orders: Iterable[ExchangeOrder], side: Side, accessible: bool = True) -> float | None:
    prices = [
        o.price
        for o in orders
        if o.side is side and o.active and (not accessible or o.diamonds <= WALL)
    ]
    if not prices:
        return None
    return min(prices) if side is Side.ASK else max(prices)


def mid(orders: Sequence[ExchangeOrder]) -> float | None:
    ask, bid = best(orders, Side.ASK), best(orders, Side.BID)
    if ask is None or bid is None:
        return None
    return (ask + bid) / 2


def competitive_unit(
    market: Sequence[ExchangeOrder],
    side: Side,
    size: int,
    friends: frozenset[str] = frozenset(),
) -> int | None:
    """O preço por 💎 que põe um lote no topo acessível do lado: 1 melhor que o melhor lote de até
    30💎 de outro jogador (regra 9 e memória da trade 1: o topo que o jogador pequeno alcança; a
    parede de baleia não define preço nem se disputa). Fica na página 1 e nunca cruza o outro lado.

    Amigo (`friends`, em minúsculas; o acais em 25/11: "deixa igual, somos amigos") nunca é
    ultrapassado: no máximo empata. Sem piso nem teto: isso é do chamador. `size` fica na assinatura
    para a regra por tamanho que o Claude pode propor (F5)."""
    del size
    rivals = [o for o in market if o.side is side and o.active and not o.mine]
    if not rivals:
        return None
    small = [o.price for o in rivals if o.diamonds <= WALL]
    walls = [o.price for o in rivals if o.diamonds > WALL]
    pals = [o.price for o in rivals if o.seller.casefold() in friends]
    page = rows(market, side)
    other_side = best(market, Side.BID if side is Side.ASK else Side.ASK, accessible=False)
    if side is Side.ASK:
        target = math.ceil(min(small or walls)) - 1
        if len(page) >= PAGE_ROWS:
            target = min(target, math.ceil(page[PAGE_ROWS - 1].price) - 1)
        if pals:
            target = max(target, math.ceil(min(pals)))
        if other_side is not None:
            target = max(target, math.floor(other_side) + 1)
    else:
        target = math.floor(max(small or walls)) + 1
        if len(page) >= PAGE_ROWS:
            target = max(target, math.floor(page[PAGE_ROWS - 1].price) + 1)
        if pals:
            target = min(target, math.floor(max(pals)))
        if other_side is not None:
            target = min(target, math.ceil(other_side) - 1)
    return target if target > 0 else None


def on_page_one(market: Sequence[ExchangeOrder], side: Side, unit: int) -> bool:
    """Um lote nosso a `unit` por 💎 entraria nas 10 primeiras linhas? Empate fica atrás de quem já
    estava (a ordem mais nova entra depois)."""
    page = rows(market, side)
    if side is Side.ASK:
        ahead = sum(1 for r in page if r.price <= unit)
    else:
        ahead = sum(1 for r in page if r.price >= unit)
    return ahead < PAGE_ROWS


# --- tendência -------------------------------------------------------------------------------


def trend(points: Sequence[PricePoint], now: float, days: int = 3) -> Trend:
    """Mediana diária do menor ask acessível nas últimas `days` janelas de 24 h."""
    medians: list[float] = []
    for i in range(days, 0, -1):
        lo, hi = now - i * DAY_S, now - (i - 1) * DAY_S
        window = [p.best_ask for p in points if lo <= p.at < hi and p.best_ask]
        if not window:
            return Trend()
        medians.append(float(statistics.median(window)))
    per_day = (medians[-1] / medians[0]) ** (1 / (days - 1)) - 1 if days > 1 else 0.0
    down = 0
    for prev, cur in zip(medians[-2::-1], medians[:0:-1], strict=False):
        if cur / prev - 1 < PIVOT_SELL_DROP_PER_DAY:
            down += 1
        else:
            break
    return Trend(per_day=per_day, down_days=down)


# --- plano -----------------------------------------------------------------------------------


def plan(snap: Snapshot) -> Plan:
    robot_ids = {o.listing_id for o in snap.robot_orders}
    market = tuple(o for o in snap.book if o.active and o.id not in robot_ids)
    notes: list[str] = []
    flags: dict[int, bool] = {}
    if best(market, Side.ASK, accessible=False) is None or best(market, Side.BID, False) is None:
        return Plan((), ("book sem os dois lados: nada a fazer",), {})

    lots = {lot.id: lot for lot in snap.lots}
    actions: list[Action] = []
    free_diamonds = snap.wallet.diamonds - snap.base.diamonds
    free_gold = snap.wallet.gold - snap.base.gold
    per_side: Counter[Side] = Counter(o.side for o in snap.robot_orders)
    sell_pivots = snap.pivots_today.get("venda", 0)
    buy_pivots = snap.pivots_today.get("compra", 0)

    # 1. Ordens abertas do robô: renovar antes de vencer, reposicionar fora da página 1.
    for order in snap.robot_orders:
        lot = lots.get(order.lot_id) if order.lot_id is not None else None
        target, pivot = _target(snap, market, order.side, order.diamonds, lot, sell_pivots,
                                buy_pivots, flags)  # fmt: skip
        if target is None:
            continue
        expiring = order.expires_ms and order.expires_ms / 1000 - snap.now < RENEW_BEFORE_S
        off_page = not on_page_one(market, order.side, order.unit)
        if not expiring and (not off_page or target == order.unit):
            continue
        reason = "vence em menos de 30 min" if expiring else "saiu da página 1"
        actions.append(Action(Kind.CANCEL, order.side, order.diamonds, order.unit, reason,
                              lot_id=order.lot_id, listing_id=order.listing_id))  # fmt: skip
        actions.append(Action(Kind.POST, order.side, order.diamonds, target, reason,
                              lot_id=order.lot_id, pivot=pivot))  # fmt: skip

    # 2. Venda: lotes em estoque, do mais barato para o mais caro.
    stock = sorted(
        (lot for lot in snap.lots if lot.state is LotState.STOCK and lot.cost_unit is not None),
        key=lambda lot: lot.cost_unit or 0,
    )
    left = {lot.id: lot.diamonds for lot in stock}
    for size in SIZE_PRIORITY:
        if per_side[Side.ASK] >= MAX_PER_SIDE:
            break
        lot = next((s for s in stock if left[s.id] >= size), None)
        if lot is None or free_diamonds < size + snap.deposit:
            continue
        target, pivot = _target(snap, market, Side.ASK, size, lot, sell_pivots, buy_pivots, flags)
        if target is None:
            continue
        actions.append(Action(Kind.POST, Side.ASK, size, target,
                              f"vender lote {lot.id} (custo {lot.cost_unit})", lot_id=lot.id,
                              pivot=pivot))  # fmt: skip
        left[lot.id] -= size
        free_diamonds -= size + snap.deposit
        per_side[Side.ASK] += 1
        sell_pivots += int(pivot)

    # 3. Recompra dos lotes vendidos (teto = venda - 1) e depois ouro novo.
    buying = [lot for lot in snap.lots if lot.state is LotState.BUYING and lot.listing_id is None]
    for lot in buying:
        if per_side[Side.BID] >= MAX_PER_SIDE:
            break
        target, pivot = _target(snap, market, Side.BID, lot.diamonds, lot, sell_pivots,
                                buy_pivots, flags)  # fmt: skip
        if target is None or target * lot.diamonds > free_gold or free_diamonds < snap.deposit:
            continue
        actions.append(Action(Kind.POST, Side.BID, lot.diamonds, target,
                              f"recomprar lote {lot.id} (vendido a {lot.sale_unit})",
                              lot_id=lot.id, pivot=pivot))  # fmt: skip
        free_gold -= target * lot.diamonds
        free_diamonds -= snap.deposit
        per_side[Side.BID] += 1
        buy_pivots += int(pivot)
    for size in SIZE_PRIORITY:
        if per_side[Side.BID] >= MAX_PER_SIDE:
            break
        target = competitive_unit(market, Side.BID, size, snap.friends)
        if target is None:
            continue
        if snap.fresh_ceiling is not None:
            target = min(target, snap.fresh_ceiling)
        if target * size > free_gold or free_diamonds < snap.deposit:
            continue
        actions.append(Action(Kind.POST, Side.BID, size, target, "comprar com ouro de giro"))
        free_gold -= target * size
        free_diamonds -= snap.deposit
        per_side[Side.BID] += 1

    if not actions:
        notes.append("nada a fazer: ordens no lugar ou sem capital de giro livre")
    if free_gold < 0 or free_diamonds < 0:  # o laço acima não deixa, mas fica o registro
        notes.append("saldo de giro negativo no plano")
    return Plan(tuple(actions), tuple(notes), flags)


def _target(
    snap: Snapshot,
    market: Sequence[ExchangeOrder],
    side: Side,
    size: int,
    lot: Lot | None,
    sell_pivots: int,
    buy_pivots: int,
    flags: dict[int, bool],
) -> tuple[int | None, bool]:
    """Preço alvo com piso (venda) ou teto (recompra) e a regra de pivô. (preço, é pivô?)"""
    competitive = competitive_unit(market, side, size, snap.friends)
    if competitive is None:
        return None, False
    if side is Side.ASK:
        if lot is None or lot.cost_unit is None:
            return None, False
        floor = lot.cost_unit + 1
        stuck = competitive < floor
        flags[lot.id] = stuck
        if stuck and _sell_pivot_ok(snap, lot, sell_pivots):
            pivot_floor = math.ceil(lot.cost_unit * (1 - PIVOT_SELL_LOSS))
            return max(competitive, pivot_floor), True
        return max(competitive, floor), False
    # compra
    if lot is not None and lot.sale_unit is not None:
        ceiling = lot.sale_unit - 1
        stuck = competitive > ceiling
        flags[lot.id] = stuck
        if stuck and _buy_pivot_ok(snap, lot, competitive, buy_pivots):
            return competitive, True
        return min(competitive, ceiling), False
    if snap.fresh_ceiling is not None:
        return min(competitive, snap.fresh_ceiling), False
    return competitive, False


def _sell_pivot_ok(snap: Snapshot, lot: Lot, done_today: int) -> bool:
    t = snap.trend
    return (
        done_today < PIVOT_SELL_PER_DAY
        and t.per_day is not None
        and t.down_days >= 2
        and lot.flag_since is not None
        and snap.now - lot.flag_since >= PIVOT_SELL_AFTER_S
    )


def _buy_pivot_ok(snap: Snapshot, lot: Lot, competitive: int, done_today: int) -> bool:
    t = snap.trend
    sale = lot.sale_unit or 0
    return (
        done_today < PIVOT_BUY_PER_DAY
        and t.per_day is not None
        and t.per_day > 0
        and lot.flag_since is not None
        and snap.now - lot.flag_since >= PIVOT_BUY_AFTER_S
        and competitive <= math.floor(sale * (1 + PIVOT_BUY_LOSS))
    )
