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
- G8 tamanhos 5/10/15/50 (a recompra é do tamanho do lote, que pode ser outro quando veio de uma
  tomada), até 10 ordens por lado (6 até 15/12), dentro do limite de anúncios; a venda que junta
  lotes confere cada um (em estoque, com o cristal e com lucro no preço: junção não pivota);
- G9 preço dentro de ±15% do meio do book e sem cruzar o outro lado;
- G11 tomada (13/12) só de ordem cruzada: no book, de outro jogador (nem amigo nem da conta), até
  50💎, com o total que o motor viu, do lado errado do nível de verdade (venda abaixo do lance,
  lance acima da venda), dentro de ±15% do meio, uma por ciclo, 2 por hora e 6 por dia.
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
    RENEW_REASON,
    SIZES,
    TAKE_MAX_DIAMONDS,
    TAKE_PER_DAY,
    TAKE_PER_HOUR,
    Action,
    Kind,
    Plan,
    Snapshot,
    best,
    mid,
    real_levels,
)
from app.market.ledger import Lot, LotState
from app.market.model import ExchangeOrder, Side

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

    # 0. Tomada de ordem cruzada (G11), antes das postagens: some rápido e usa o saldo de agora.
    takes: list[Action] = []
    for action in proposed.actions:
        if action.kind is not Kind.TAKE:
            continue
        code, detail = _take_problem(action, snap, market, reference, len(takes))
        if code is None and room.actions <= 0:
            code, detail = "G7", over
        if code is None and action.side is Side.BID and action.gold > room.gold:
            code, detail = "G3", "sem ouro livre para levar a venda"
        if code is None and action.side is Side.ASK and action.diamonds > room.diamonds:
            code, detail = "G3", "sem cristal livre para vender no lance"
        if code is not None:
            refused.append(Refusal(action, code, detail))
            continue
        room.actions -= 1
        if action.side is Side.BID:
            room.gold -= action.gold
        else:
            room.diamonds -= action.diamonds
        takes.append(action)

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
    return takes + posts + cancels + following, refused


def _take_problem(
    action: Action,
    snap: Snapshot,
    market: list[ExchangeOrder],
    reference: float | None,
    done: int,
) -> tuple[str | None, str]:
    if done >= 1:
        return "G11", "uma tomada por ciclo"
    if snap.takes_last_hour >= TAKE_PER_HOUR:
        return "G11", f"limite de {TAKE_PER_HOUR} tomadas por hora"
    if snap.takes_today >= TAKE_PER_DAY:
        return "G11", f"limite de {TAKE_PER_DAY} tomadas por dia"
    order = next((o for o in market if o.id == action.listing_id), None)
    if order is None:
        return "G11", "ordem que não está no book"
    if order.mine:
        return "G11", "ordem da própria conta"
    if order.seller.casefold() in snap.friends:
        return "G11", "ordem de amigo"
    wanted = Side.ASK if action.side is Side.BID else Side.BID
    if order.side is not wanted:
        return "G11", "lado da ordem errado"
    if order.diamonds != action.diamonds or order.gold != action.gold:
        return "G11", "a ordem não tem mais os números que o motor viu"
    if order.diamonds > TAKE_MAX_DIAMONDS:
        return "G11", f"ordem acima de {TAKE_MAX_DIAMONDS}💎"
    if reference is None:
        return "G9", "book sem referência de preço"
    if not (1 - PRICE_BAND) * reference <= order.price <= (1 + PRICE_BAND) * reference:
        return "G9", f"ordem a {round(order.price)} fora de ±15% do meio ({round(reference)})"
    real_bid, real_ask = real_levels(market)
    if action.side is Side.BID:
        if real_bid is None or order.price >= real_bid:
            return "G11", "venda que não está abaixo do lance de verdade"
        if snap.gold_profit:
            return "G11", "lucro em ouro: sem compra nova de cristal"
        if snap.fresh_ceiling is not None and order.price > snap.fresh_ceiling:
            return "G2", f"compra acima da média das vendas ({snap.fresh_ceiling})"
        return None, ""
    if real_ask is None or order.price <= real_ask:
        return "G11", "lance que não está acima da venda de verdade"
    problem = _parts_problem(action, snap, action.gold // action.diamonds)
    return ("G1", problem) if problem else (None, "")


def _parts_problem(action: Action, snap: Snapshot, unit: int) -> str | None:
    """A venda que junta lotes: cada parte em estoque, com o cristal e com lucro a `unit`."""
    parts = action.parts
    if not parts:
        return "venda sem lotes"
    if sum(n for _, n in parts) != action.diamonds or any(n <= 0 for _, n in parts):
        return "as partes não somam a venda"
    if len({lot_id for lot_id, _ in parts}) != len(parts):
        return "lote repetido na junção"
    for lot_id, n in parts:
        lot = _lot(snap, lot_id)
        if lot is None or lot.state is not LotState.STOCK or lot.cost_unit is None:
            return f"lote {lot_id} não está em estoque"
        if lot.diamonds < n:
            return f"lote {lot_id} menor que a parte"
        if unit < lot.cost_unit + 1:
            return f"lote {lot_id} sem lucro a {unit} (custo {lot.cost_unit})"
    return None


def _post_problem(
    action: Action,
    snap: Snapshot,
    reference: float | None,
    best_ask: float | None,
    best_bid: float | None,
    pivots: Counter[str],
) -> tuple[str | None, str]:
    if action.diamonds not in SIZES and not _lot_rebuy(action, snap):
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
    if action.side is Side.ASK and action.parts:
        if action.pivot:
            return "G1", "venda que junta lotes não pivota"
        problem = _parts_problem(action, snap, action.unit)
        return ("G1", problem) if problem else (None, "")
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


def _lot_rebuy(action: Action, snap: Snapshot) -> bool:
    """Recompra do tamanho exato do lote vendido: a única ordem fora de 5/10/15/50 (o lote que veio
    de uma tomada pode ter outro tamanho, 13/12; o que sobrou de uma ordem trocada em parte também,
    28/12: o tamanho é o que ainda falta recomprar). A recompra maior que o lote (lucro em cristal
    de 02 a 13/12) saiu: o lucro em cristal tem a ordem própria."""
    lot = _lot(snap, action.lot_id)
    return (
        action.side is Side.BID
        and lot is not None
        and lot.state is LotState.BUYING
        and lot.sale_unit is not None
        and action.diamonds == lot.open_diamonds
    )


def _lot(snap: Snapshot, lot_id: int | None) -> Lot | None:
    if lot_id is None:
        return None
    return next((lot for lot in snap.lots if lot.id == lot_id), None)
