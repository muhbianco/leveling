"""Trava dura (G1 a G10 do plano): o que o motor ou o Claude propõem passa por aqui antes de virar
clique. Função pura; nenhuma regra daqui é desligável por quem propõe.

- G1 venda ≥ custo + 1 (pivô de venda: perda ≤ 5%, 1 por dia);
- G2 recompra ≤ teto (pivô de compra: ≤ 3% acima da venda, 2 por dia);
- G3 nenhuma ordem gasta mais do que o saldo livre, garantias incluídas. Sem base desde 03/12
  (dono: "o keeper pode usar todo meu dinheiro"), o saldo livre é a carteira inteira; com
  `MARKET_BASE_*` acima de 0, é o que passa dela;
- G5 cancelar só ordem que o robô criou;
- G7 até 6 ações por ciclo, 40 por hora e 12 cancelamentos por hora (30/11: na madrugada de
  29-30/11 foram 72 cancelamentos para 24 fills); renovar a ordem que vai vencer passa do teto de
  cancelamentos (senão ela vence e volta pelo correio);
- G8 tamanhos 5/10/15/50 (a recompra com lucro em cristal sai maior: o que o ouro da venda paga),
  até 6 ordens por lado, dentro do limite de anúncios;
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
    PRICE_NUDGE,
    RENEW_REASON,
    SIZES,
    Action,
    Kind,
    Plan,
    Snapshot,
    best,
    mid,
    rebuy_budget,
    size_class,
)
from app.market.ledger import Lot, LotState
from app.market.model import Side

MAX_ACTIONS = 6
# Teto por hora (plano, G7; o de cancelamentos veio da madrugada de 29-30/11). O runner conta o que
# foi feito na última hora (`Snapshot.actions_last_hour`/`cancels_last_hour`).
MAX_ACTIONS_HOUR = 40
MAX_CANCELS_HOUR = 12
PRICE_BAND = 0.15


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str

    def to_dict(self) -> dict[str, object]:
        return {"code": self.code, "detail": self.detail, "action": self.action.to_dict()}


@dataclass
class _Room:
    """O que ainda cabe no ciclo: ações, cristal e ouro livres, vagas por lado e anúncios."""

    actions: int
    diamonds: int
    gold: int
    per_side: Counter[Side]
    listings: int
    pivots: Counter[str]

    def copy(self) -> _Room:
        return _Room(self.actions, self.diamonds, self.gold, Counter(self.per_side),
                     self.listings, Counter(self.pivots))  # fmt: skip


def check(proposed: Plan, snap: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Ordem de execução (29/11): primeiro as postagens que não dependem de cancelamento (lote
    sem ordem nenhuma vale mais que reposicionar), conferidas com o saldo de agora; depois cada
    cancelamento junto com a sua repostagem, que só entram se as duas couberem (nunca cancela sem
    conseguir repor); por fim as repostagens. Antes, todos os cancelamentos vinham na frente e
    gastavam o limite de ações, deixando as ordens canceladas sem repostar."""
    robot = {o.listing_id: o for o in snap.robot_orders}
    market = [o for o in snap.book if o.active and o.id not in robot]
    reference = mid(market)
    best_ask = best(market, Side.ASK, accessible=False)
    best_bid = best(market, Side.BID, accessible=False)
    hour_left = max(0, MAX_ACTIONS_HOUR - snap.actions_last_hour)
    over = (
        f"mais de {MAX_ACTIONS} ações no ciclo"
        if hour_left >= MAX_ACTIONS
        else f"limite de {MAX_ACTIONS_HOUR} ações por hora"
    )
    cancels_left = max(0, MAX_CANCELS_HOUR - snap.cancels_last_hour)
    room = _Room(
        actions=min(MAX_ACTIONS, hour_left),
        diamonds=snap.wallet.diamonds - snap.base.diamonds,
        gold=snap.wallet.gold - snap.base.gold,
        per_side=Counter(o.side for o in snap.robot_orders),
        listings=snap.listing_headroom,
        pivots=Counter(
            {
                "venda": snap.pivots_today.get("venda", 0),
                "compra": snap.pivots_today.get("compra", 0),
            }
        ),
    )
    refused: list[Refusal] = []

    def fits(action: Action, r: _Room) -> tuple[str | None, str]:
        code, detail = _post_problem(action, snap, reference, best_ask, best_bid, r.pivots)
        if code is not None:
            return code, detail
        if r.actions <= 0:
            return "G7", over
        if r.per_side[action.side] >= MAX_PER_SIDE:
            return "G8", f"já há {MAX_PER_SIDE} ordens do lado de {action.side.value}"
        if r.listings <= 0:
            return "G8", "sem vaga de anúncio"
        if action.side is Side.ASK and action.diamonds + snap.deposit > r.diamonds:
            return "G3", "sem cristal livre para a venda e a garantia"
        if action.side is Side.BID and (action.gold > r.gold or snap.deposit > r.diamonds):
            return "G3", "sem ouro livre para a compra (ou sem cristal para a garantia)"
        return None, ""

    def take(action: Action, r: _Room) -> None:
        r.actions -= 1
        r.per_side[action.side] += 1
        r.listings -= 1
        r.diamonds -= snap.deposit
        if action.side is Side.ASK:
            r.diamonds -= action.diamonds
        else:
            r.gold -= action.gold
        if action.pivot:
            r.pivots[action.side.value] += 1

    # 1. Postagens independentes, na ordem do plano.
    posts: list[Action] = []
    for action in proposed.actions:
        if action.kind is not Kind.POST or action.after is not None:
            continue
        code, detail = fits(action, room)
        if code is not None:
            refused.append(Refusal(action, code, detail))
            continue
        take(action, room)
        posts.append(action)

    # 2. Cancelamentos com a sua repostagem (as duas ou nenhuma).
    reposts = {a.after: a for a in proposed.actions if a.kind is Kind.POST and a.after is not None}
    cancels: list[Action] = []
    following: list[Action] = []
    canceled: set[int] = set()
    for action in proposed.actions:
        if action.kind is not Kind.CANCEL:
            continue
        order = robot.get(action.listing_id or -1)
        repost = reposts.pop(action.listing_id or -1, None)
        if order is None or order.listing_id in canceled:
            refused.append(Refusal(action, "G5", "ordem que o robô não criou"))
            if repost is not None:
                refused.append(Refusal(repost, "G5", "repostagem de ordem que o robô não criou"))
            continue
        problem = (
            f"limite de {MAX_CANCELS_HOUR} cancelamentos por hora"
            if cancels_left <= 0 and action.reason != RENEW_REASON  # renovar não pode esperar
            else over if room.actions < (2 if repost is not None else 1)
            else None
        )  # fmt: skip
        if problem is not None:
            refused.append(Refusal(action, "G7", problem))
            if repost is not None:
                refused.append(Refusal(repost, "G7", problem))
            continue
        draft = room.copy()
        draft.actions -= 1
        draft.per_side[order.side] -= 1
        draft.listings += 1
        draft.diamonds += snap.deposit
        if order.side is Side.ASK:
            draft.diamonds += order.diamonds
        else:
            draft.gold += order.gold
        if repost is not None:
            code, detail = fits(repost, draft)
            if code is not None:
                # Sem conseguir repor, não cancela: a ordem fica onde está.
                refused.append(Refusal(repost, code, detail))
                refused.append(Refusal(action, code, f"a repostagem não passaria ({detail})"))
                continue
            take(repost, draft)
            following.append(repost)
        room = draft
        cancels_left -= 1
        canceled.add(order.listing_id)
        cancels.append(action)
    for orphan in reposts.values():
        refused.append(Refusal(orphan, "G5", "repostagem sem o cancelamento da ordem"))
    return posts + cancels + following, refused


def _post_problem(
    action: Action,
    snap: Snapshot,
    reference: float | None,
    best_ask: float | None,
    best_bid: float | None,
    pivots: Counter[str],
) -> tuple[str | None, str]:
    if action.diamonds not in SIZES and not _crystal_rebuy(action, snap):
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


def _crystal_rebuy(action: Action, snap: Snapshot) -> bool:
    """Recompra com todo o ouro da venda (lucro em cristal, 02/12): a única ordem fora de
    5/10/15/50. Maior que o lote vendido, na mesma classe de tamanho, e o que ela paga cabe no que
    a venda rendeu mais o crédito do lote (com a folga do desempate de preço)."""
    lot = _lot(snap, action.lot_id)
    return (
        action.side is Side.BID
        and not snap.gold_profit
        and lot is not None
        and lot.state is LotState.BUYING
        and lot.sale_unit is not None
        and lot.diamonds in SIZES
        and action.diamonds > lot.diamonds
        and size_class(action.diamonds) == size_class(lot.diamonds)
        and action.diamonds * max(0, action.unit - PRICE_NUDGE) <= rebuy_budget(lot)
    )


def _lot(snap: Snapshot, lot_id: int | None) -> Lot | None:
    if lot_id is None:
        return None
    return next((lot for lot in snap.lots if lot.id == lot_id), None)
