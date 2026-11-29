"""Trava dura (G1 a G10 do plano): o que o motor ou o Claude propõem passa por aqui antes de virar
clique. Função pura; nenhuma regra daqui é desligável por quem propõe.

- G1 venda ≥ custo + 1 (pivô de venda: perda ≤ 5%, 1 por dia);
- G2 recompra ≤ teto (pivô de compra: ≤ 3% acima da venda, 2 por dia);
- G3 o saldo livre nunca fica abaixo da base (100💎 + 30M de ouro), garantias incluídas;
- G5 cancelar só ordem que o robô criou;
- G7 até 6 ações por ciclo;
- G8 tamanhos 5/10/15/50, até 6 ordens por lado, dentro do limite de anúncios;
- G9 preço dentro de ±15% do meio do book e sem cruzar o outro lado.
(G4/G6 são das chaves e da vitrine, fora do câmbio; G10 é do runner: estado desconhecido não age.)
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from app.market.engine import (
    MAX_PER_SIDE,
    PIVOT_BUY_LOSS,
    PIVOT_BUY_PER_DAY,
    PIVOT_SELL_LOSS,
    PIVOT_SELL_PER_DAY,
    SIZES,
    Action,
    Kind,
    Plan,
    Snapshot,
    best,
    mid,
)
from app.market.ledger import Lot, LotState
from app.market.model import Side

MAX_ACTIONS = 6
PRICE_BAND = 0.15


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"code": self.code, "detail": self.detail, "action": self.action.to_dict()}


def check(proposed: Plan, snap: Snapshot) -> tuple[list[Action], list[Refusal]]:
    robot = {o.listing_id: o for o in snap.robot_orders}
    market = [o for o in snap.book if o.active and o.id not in robot]
    reference = mid(market)
    best_ask = best(market, Side.ASK, accessible=False)
    best_bid = best(market, Side.BID, accessible=False)

    diamonds_left = snap.wallet.diamonds - snap.base.diamonds
    gold_left = snap.wallet.gold - snap.base.gold
    per_side: Counter[Side] = Counter(o.side for o in snap.robot_orders)
    listings_left = snap.listing_headroom
    pivots = Counter({"venda": snap.pivots_today.get("venda", 0),
                      "compra": snap.pivots_today.get("compra", 0)})  # fmt: skip

    allowed: list[Action] = []
    refused: list[Refusal] = []
    canceled: set[int] = set()

    # Cancelamentos primeiro: liberam cristal, ouro, garantia e vaga para as postagens.
    for action in proposed.actions:
        if action.kind is not Kind.CANCEL:
            continue
        order = robot.get(action.listing_id or -1)
        if order is None or action.listing_id in canceled:
            refused.append(Refusal(action, "G5", "ordem que o robô não criou"))
            continue
        if len(allowed) >= MAX_ACTIONS:
            refused.append(Refusal(action, "G7", f"mais de {MAX_ACTIONS} ações no ciclo"))
            continue
        allowed.append(action)
        canceled.add(order.listing_id)
        per_side[order.side] -= 1
        listings_left += 1
        diamonds_left += snap.deposit
        if order.side is Side.ASK:
            diamonds_left += order.diamonds
        else:
            gold_left += order.gold

    for action in proposed.actions:
        if action.kind is not Kind.POST:
            continue
        code, detail = _post_problem(action, snap, reference, best_ask, best_bid, pivots)
        if code is None:
            if len(allowed) >= MAX_ACTIONS:
                code, detail = "G7", f"mais de {MAX_ACTIONS} ações no ciclo"
            elif per_side[action.side] >= MAX_PER_SIDE:
                code, detail = "G8", f"já há {MAX_PER_SIDE} ordens do lado de {action.side.value}"
            elif listings_left <= 0:
                code, detail = "G8", "sem vaga de anúncio"
            elif action.side is Side.ASK and action.diamonds + snap.deposit > diamonds_left:
                code, detail = "G3", "o cristal livre ficaria abaixo da base"
            elif action.side is Side.BID and (
                action.gold > gold_left or snap.deposit > diamonds_left
            ):
                code, detail = "G3", "o ouro (ou a garantia) ficaria abaixo da base"
        if code is not None:
            refused.append(Refusal(action, code, detail))
            continue
        allowed.append(action)
        per_side[action.side] += 1
        listings_left -= 1
        diamonds_left -= snap.deposit
        if action.side is Side.ASK:
            diamonds_left -= action.diamonds
        else:
            gold_left -= action.gold
        if action.pivot:
            pivots[action.side.value] += 1
    return allowed, refused


def _post_problem(
    action: Action,
    snap: Snapshot,
    reference: float | None,
    best_ask: float | None,
    best_bid: float | None,
    pivots: Counter[str],
) -> tuple[str | None, str]:
    if action.diamonds not in SIZES:
        return "G8", f"tamanho {action.diamonds} fora de 5/10/15/50"
    if action.unit <= 0:
        return "G9", "preço inválido"
    if reference is None:
        return "G9", "book sem referência de preço"
    if not (1 - PRICE_BAND) * reference <= action.unit <= (1 + PRICE_BAND) * reference:
        return "G9", f"preço {action.unit} fora de ±15% do meio ({round(reference)})"
    if action.side is Side.ASK and best_bid is not None and action.unit <= best_bid:
        return "G9", "venda abaixo da melhor compra (cruza o book)"
    if action.side is Side.BID and best_ask is not None and action.unit >= best_ask:
        return "G9", "compra acima da melhor venda (cruza o book)"

    lot = _lot(snap, action.lot_id)
    if action.side is Side.ASK:
        if lot is None or lot.cost_unit is None:
            return "G1", "venda sem lote com custo"
        if lot.state is not LotState.STOCK and lot.listing_id is None:
            return "G1", "lote não está em estoque"
        if action.pivot:
            if pivots["venda"] >= PIVOT_SELL_PER_DAY:
                return "G1", "limite de pivô de venda do dia"
            if action.unit < math.ceil(lot.cost_unit * (1 - PIVOT_SELL_LOSS)):
                return "G1", "pivô de venda com perda acima de 5%"
        elif action.unit < lot.cost_unit + 1:
            return "G1", f"venda abaixo do custo ({lot.cost_unit})"
        return None, ""
    # compra
    if lot is not None and lot.sale_unit is not None:
        if action.pivot:
            if pivots["compra"] >= PIVOT_BUY_PER_DAY:
                return "G2", "limite de pivô de compra do dia"
            if action.unit > math.floor(lot.sale_unit * (1 + PIVOT_BUY_LOSS)):
                return "G2", "pivô de compra acima de 3% da venda"
        elif action.unit > lot.sale_unit - 1:
            return "G2", f"recompra acima da venda ({lot.sale_unit})"
    elif snap.fresh_ceiling is not None and action.unit > snap.fresh_ceiling:
        return "G2", f"compra acima da média das vendas ({snap.fresh_ceiling})"
    return None, ""


def _lot(snap: Snapshot, lot_id: int | None) -> Lot | None:
    if lot_id is None:
        return None
    return next((lot for lot in snap.lots if lot.id == lot_id), None)
