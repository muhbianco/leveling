"""Materiais (dono, 29-30/11): chaves das 4 masmorras de Pedra e venda das Pedras.

- **Chaves:** alvo de 200 no total, as 4 somadas (na bolsa + o que ainda falta chegar dos pedidos do
  robô). Compra por pedido de compra: 1 acima do melhor pedido alheio daquela chave, até o teto pelo
  piso garantido (1 Pedra por chave): 0,9 * Pedra (taxa da vitrine) ÷ 1,1 (10% de margem) =
  0,818 * Pedra. Sem pedido alheio, pesca a 70% do teto. A falta é dividida entre as chaves, da mais
  barata para a mais cara. Só com o ouro que sobra: o ciclo só olha materiais quando o câmbio não
  agiu, e as recompras que esperam ficam de fora (`gold_budget`).
- **Chave anunciada na vitrine** (a única compra de anúncio alheio que o robô faz, G6): até o teto,
  do mais barato para o mais caro, dentro da falta para 200 e do ouro que sobra. Anúncio mais
  barato que o nosso pedido da mesma chave tira o pedido (a falta volta para a compra).
- **O câmbio vem primeiro:** com recompra esperando ouro, ou com o câmbio sem ouro para as compras
  dele, o pedido de chave que mais segura ouro sai (um por olhada) e nada de chave é comprado.
- **Pedras:** tudo o que está na bolsa vai à vitrine por 2 dias, a 1 abaixo do menor anúncio em
  ouro de outro jogador (o isolado mais de 10% abaixo da mediana dos 5 mais baratos não conta),
  com piso de 150k. Anúncio do robô parado mais de 5% acima disso por 6 h
  sai da vitrine (as pedras voltam pelo correio e são anunciadas de novo no preço do momento).
- Chave cujo id na bolsa ainda não foi confirmado pelo protocolo (nome e id juntos num pedido ou
  anúncio) não é comprada: com o id errado a bolsa leria 0 e o robô compraria sem parar.

Função pura, como `engine.py`; `check` é a trava (G4/G5 do plano) e confere tudo de novo.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from app.market.model import STONE, STONE_NAME

KEY_TARGET = 200
KEY_CEILING_SHARE = 0.818
KEY_FISH_SHARE = 0.70
STONE_FLOOR = 150_000
# Anúncio de Pedra mais de 10% abaixo da mediana dos 5 mais baratos não dá o preço (30/11): um
# anúncio isolado barato (despejo ou isca, mesmo de 1 pedra) puxaria a bolsa inteira para baixo, e
# a retirada depois de 6 h seguiria a queda. É a mesma ideia da isca no câmbio.
STONE_REFERENCE_ROWS = 5
STONE_OUTLIER_SHARE = 0.10
# Pedido de chave fora do topo sobe para 1 acima do rival, no máximo 1 vez por hora por pedido.
REQUEST_MIN_AGE_S = 60 * 60.0
# Anúncio de Pedra do robô mais de 5% acima do preço do momento por 6 h sai da vitrine.
LISTING_REPRICE_SHARE = 0.05
LISTING_MIN_AGE_S = 6 * 60 * 60.0
# Por olhada de materiais (um par cancelar + postar conta 2).
MAX_ACTIONS = 3
# Pedido menor que isso não vale o clique.
MIN_REQUEST = 5


class Kind(StrEnum):
    SELL = "anunciar"
    DELIST = "retirar anúncio"
    REQUEST = "pedir"
    UNREQUEST = "cancelar pedido"
    BUY = "comprar"


@dataclass(frozen=True, slots=True)
class Offer:
    """Anúncio de Pedra de outro jogador na vitrine (em ouro, não "só oferta")."""

    unit: int
    quantity: int
    seller: str


@dataclass(frozen=True, slots=True)
class KeyOffer:
    """Chave de Pedra anunciada na vitrine por outro jogador (em ouro)."""

    ref: int
    unit: int
    quantity: int
    seller: str


@dataclass(frozen=True, slots=True)
class Mine:
    """Anúncio de Pedra (`ref` = id do anúncio) ou pedido de chave (`ref` = id do pedido) que o
    robô criou. `quantity` é o que falta: pedras à venda ou chaves por chegar."""

    ref: int
    def_id: str
    name: str
    unit: int
    quantity: int
    created_ms: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    now: float
    gold_budget: int
    # Na bolsa; None = o jogo ainda não mandou a mochila.
    stones: int | None
    # def_id da chave -> quantas na bolsa; None = mochila desconhecida.
    keys: Mapping[str, int] | None
    # def_id -> nome, só das chaves com o id confirmado pelo protocolo.
    key_names: Mapping[str, str]
    # None = a busca da vitrine não voltou nesta olhada.
    offers: tuple[Offer, ...] | None
    # def_id -> melhor pedido de compra alheio aberto (em ouro, por chave).
    key_bids: Mapping[str, int] = field(default_factory=dict)
    listings: tuple[Mine, ...] = ()
    requests: tuple[Mine, ...] = ()
    listing_headroom: int = 0
    order_headroom: int = 0
    # def_id -> anúncios de outros jogadores na vitrine (lidos com a busca em "Menor preço").
    key_offers: Mapping[str, tuple[KeyOffer, ...]] = field(default_factory=dict)
    # O câmbio vem primeiro: ouro que as recompras esperando ainda não têm, e se o câmbio tem vaga
    # de compra sem ouro para ela.
    rebuy_shortfall: int = 0
    exchange_short: bool = False
    # Cérebro (F5): fração do preço da Pedra para o teto da chave (nunca acima de 0,818, o piso
    # garantido) e fração do teto para pescar sem rival. O padrão é o de sempre.
    ceiling_share: float = KEY_CEILING_SHARE
    fish_share: float = KEY_FISH_SHARE

    @property
    def hungry(self) -> bool:
        return self.rebuy_shortfall > 0 or self.exchange_short


@dataclass(frozen=True, slots=True)
class Action:
    kind: Kind
    def_id: str
    name: str
    quantity: int
    unit: int
    reason: str
    ref: int | None = None
    # Postagem que só vale se o cancelamento deste `ref` acontecer.
    after: int | None = None
    seller: str = ""

    @property
    def gold(self) -> int:
        return self.unit * self.quantity


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Action, ...]
    notes: tuple[str, ...]
    stone_price: int | None
    key_ceiling: int | None


def stone_price(offers: Sequence[Offer] | None) -> int | None:
    """1 abaixo do menor anúncio em ouro de outro jogador que não esteja isolado bem abaixo dos
    outros (mais de 10% abaixo da mediana dos 5 mais baratos), nunca abaixo do piso."""
    if offers is None:
        return None
    units = sorted(o.unit for o in offers if o.unit > 0 and o.quantity > 0)
    if not units:
        return None
    reference = statistics.median(units[:STONE_REFERENCE_ROWS])
    valid = [u for u in units if u >= reference * (1 - STONE_OUTLIER_SHARE)]
    return max(STONE_FLOOR, min(valid) - 1)


def key_ceiling(price: int, share: float = KEY_CEILING_SHARE) -> int:
    """Teto da chave pelo piso garantido (1 Pedra por chave), com a taxa e 10% de margem. O
    cérebro só baixa a fração (o teto da trava continua 0,818)."""
    return math.floor(price * min(share, KEY_CEILING_SHARE))


def key_unit(best: int | None, ceiling: int, fish: float = KEY_FISH_SHARE) -> int:
    """1 acima do melhor pedido alheio, até o teto; sem rival, pesca a 70% do teto."""
    if best is None:
        return math.floor(ceiling * fish)
    return min(ceiling, best + 1)


def plan(s: Snapshot) -> Plan:
    actions: list[Action] = []
    notes: list[str] = []
    price = stone_price(s.offers)

    # 1. Pedras da bolsa: todas à venda no preço do momento.
    if s.stones:
        if price is None:
            notes.append(f"{s.stones} pedras na bolsa esperam a cotação da vitrine")
        elif s.listing_headroom < 1:
            notes.append(f"{s.stones} pedras na bolsa e nenhuma vaga de anúncio")
        else:
            actions.append(Action(Kind.SELL, STONE, STONE_NAME, s.stones, price,
                                  f"vender {s.stones} pedras a {_br(price)}"))  # fmt: skip

    # 2. Anúncio do robô parado acima do mercado sai da vitrine (um por olhada).
    if price is not None:
        for mine in sorted(s.listings, key=lambda m: m.created_ms):
            age = s.now - mine.created_ms / 1000
            if mine.unit > price * (1 + LISTING_REPRICE_SHARE) and age >= LISTING_MIN_AGE_S:
                actions.append(Action(Kind.DELIST, mine.def_id, mine.name, mine.quantity,
                                      mine.unit, f"a {_br(mine.unit)}, acima do mercado "
                                      f"({_br(price)})", ref=mine.ref))  # fmt: skip
                break

    # 3. Chaves.
    if price is None:
        notes.append("chaves esperam a cotação da Pedra")
        return _done(actions, notes, price, None)
    ceiling = key_ceiling(price, s.ceiling_share)
    leaving: set[int] = set()
    for mine in s.requests:
        if mine.unit > ceiling:
            actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                                  f"acima do teto ({_br(ceiling)})", ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
    if s.hungry:
        # O câmbio vem primeiro: o pedido que mais segura ouro sai e nada de chave entra agora.
        why = ("ouro para a recompra que espera" if s.rebuy_shortfall > 0
               else "ouro para as compras do câmbio")  # fmt: skip
        holding = [m for m in s.requests if m.ref not in leaving]
        if holding:
            big = max(holding, key=lambda m: m.unit * m.quantity)
            actions.append(Action(Kind.UNREQUEST, big.def_id, big.name, big.quantity, big.unit,
                                  why, ref=big.ref))  # fmt: skip
        notes.append(f"chaves esperam: {why}")
        return _done(actions, notes, price, ceiling)
    moved = False
    for mine in s.requests:
        if moved or mine.ref in leaving:
            continue
        best = s.key_bids.get(mine.def_id)
        if best is None or best < mine.unit or best + 1 > ceiling:
            continue
        if s.now - mine.created_ms / 1000 < REQUEST_MIN_AGE_S:
            continue
        reason = f"o pedido de {_br(best)} passou o nosso"
        actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                              reason, ref=mine.ref))  # fmt: skip
        actions.append(Action(Kind.REQUEST, mine.def_id, mine.name, mine.quantity, best + 1,
                              reason, after=mine.ref))  # fmt: skip
        moved = True
    if s.keys is None:
        notes.append("sem a mochila: não sei quantas chaves há")
        return _done(actions, notes, price, ceiling)
    owned = sum(s.keys.get(d, 0) for d in s.key_names)
    coming = sum(m.quantity for m in s.requests)
    deficit = KEY_TARGET - owned - coming
    budget = s.gold_budget + sum(m.unit * m.quantity for m in s.requests if m.ref in leaving)
    deficit += sum(m.quantity for m in s.requests if m.ref in leaving)
    # Chave anunciada na vitrine até o teto, da mais barata para a mais cara.
    offers = sorted(
        ((o, d) for d in s.key_names for o in s.key_offers.get(d, ()) if o.unit <= ceiling),
        key=lambda pair: pair[0].unit,
    )
    for offer, def_id in offers:
        if deficit < 1:
            # Anúncio mais barato que o nosso pedido da mesma chave: o pedido sai e a falta volta.
            dearer = [
                m for m in s.requests
                if m.def_id == def_id and m.ref not in leaving and m.unit > offer.unit
            ]  # fmt: skip
            if not dearer:
                continue
            mine = max(dearer, key=lambda m: m.unit)
            why = f"anúncio a {_br(offer.unit)} na vitrine"
            actions.append(Action(Kind.UNREQUEST, def_id, mine.name, mine.quantity, mine.unit,
                                  why, ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
            deficit += mine.quantity
            budget += mine.unit * mine.quantity
        quantity = min(offer.quantity, deficit, budget // offer.unit)
        if quantity < 1:
            continue
        # Se a falta veio de um pedido nosso saindo, a compra só vale com ele cancelado.
        after = _leaving_for(s.requests, leaving, def_id)
        actions.append(Action(Kind.BUY, def_id, s.key_names[def_id], quantity, offer.unit,
                              f"anúncio de {offer.seller} abaixo do teto ({_br(ceiling)})",
                              ref=offer.ref, after=after, seller=offer.seller))  # fmt: skip
        deficit -= quantity
        budget -= quantity * offer.unit
    if deficit < MIN_REQUEST:
        return _done(actions, notes, price, ceiling)
    asked = {m.def_id for m in s.requests if m.ref not in leaving}
    candidates = sorted(
        (
            (key_unit(s.key_bids.get(d), ceiling, s.fish_share), d)
            for d in s.key_names
            if d not in asked
        ),
    )
    if not candidates:
        return _done(actions, notes, price, ceiling)
    headroom = s.order_headroom + sum(1 for m in s.requests if m.ref in leaving)
    share = math.ceil(deficit / len(candidates))
    poor = False
    for unit, def_id in candidates:
        if headroom < 1 or deficit < MIN_REQUEST:
            break
        quantity = min(share, deficit, budget // unit if unit > 0 else 0)
        if quantity < MIN_REQUEST:
            poor = True
            continue
        actions.append(Action(Kind.REQUEST, def_id, s.key_names[def_id], quantity, unit,
                              f"faltam {deficit} chaves para {KEY_TARGET}",
                              after=_leaving_for(s.requests, leaving, def_id)))  # fmt: skip
        budget -= quantity * unit
        deficit -= quantity
        headroom -= 1
    if poor:
        notes.append("chaves: sem ouro sobrando para mais pedidos")
    return _done(actions, notes, price, ceiling)


def _leaving_for(requests: Sequence[Mine], leaving: set[int], def_id: str) -> int | None:
    """O pedido nosso desta chave que sai nesta olhada (a ação nova da chave depende dele)."""
    return next((m.ref for m in requests if m.def_id == def_id and m.ref in leaving), None)


def _done(actions: list[Action], notes: list[str], price: int | None, ceiling: int | None) -> Plan:
    return Plan(tuple(actions), tuple(notes), price, ceiling)


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str


def check(proposed: Plan, s: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Trava dos materiais, de novo e por conta própria (o plano pode vir de outro lugar):
    G4 chave só até o teto, total até 200 e dentro do ouro que sobra; G3 nada de chave com o câmbio
    precisando de ouro; G6 compra só anúncio de chave de Pedra que está na vitrine com esse preço e
    quantidade; Pedra nunca abaixo de 150k nem além do que há na bolsa; G5 cancela só o que o robô
    criou; até 3 ações por olhada."""
    allowed: list[Action] = []
    refused: list[Refusal] = []
    price = stone_price(s.offers)
    ceiling = None if price is None else key_ceiling(price, s.ceiling_share)
    robot = {m.ref for m in s.listings} | {m.ref for m in s.requests}
    owned = sum(s.keys.get(d, 0) for d in s.key_names) if s.keys is not None else None
    keys_total = None if owned is None else owned + sum(m.quantity for m in s.requests)
    budget = s.gold_budget
    room = MAX_ACTIONS
    listings, orders = s.listing_headroom, s.order_headroom
    canceled: set[int] = set()
    for action in proposed.actions:
        problem = _problem(action, s, ceiling, keys_total, budget, room, robot, canceled,
                           listings, orders)  # fmt: skip
        if problem is not None:
            refused.append(Refusal(action, *problem))
            continue
        allowed.append(action)
        room -= 1
        if action.kind is Kind.SELL:
            listings -= 1
        elif action.kind in (Kind.REQUEST, Kind.BUY):
            budget -= action.gold
            orders -= int(action.kind is Kind.REQUEST)
            if keys_total is not None:
                keys_total += action.quantity
        elif action.kind is Kind.UNREQUEST and action.ref is not None:
            canceled.add(action.ref)
            orders += 1
            budget += action.gold
            if keys_total is not None:
                keys_total -= action.quantity
    return allowed, refused


def _problem(
    action: Action, s: Snapshot, ceiling: int | None, keys_total: int | None, budget: int,
    room: int, robot: set[int], canceled: set[int], listings: int, orders: int,
) -> tuple[str, str] | None:  # fmt: skip
    if room <= 0:
        return "G7", f"mais de {MAX_ACTIONS} ações de materiais por olhada"
    if action.kind in (Kind.DELIST, Kind.UNREQUEST):
        if action.ref not in robot:
            return "G5", "anúncio ou pedido que o robô não criou"
        return None
    if action.quantity <= 0 or action.unit <= 0:
        return "G9", "quantidade ou preço inválido"
    if action.kind in (Kind.BUY, Kind.REQUEST) and s.hungry:
        return "G3", "o câmbio vem primeiro (recompra ou compra sem ouro)"
    if action.kind is Kind.SELL:
        if action.def_id != STONE:
            return "G6", "o robô só anuncia Pedra de Encantamento"
        if action.unit < STONE_FLOOR:
            return "G4", f"Pedra abaixo do piso ({_br(STONE_FLOOR)})"
        if s.stones is None or action.quantity > s.stones:
            return "G4", "mais pedras do que há na bolsa"
        if listings < 1:
            return "G8", "sem vaga de anúncio"
        return None
    # pedido de chave ou compra de anúncio de chave
    if action.def_id not in s.key_names:
        return "G4", "chave fora das 4 de Pedra (ou com o id não confirmado)"
    if ceiling is None or action.unit > ceiling:
        return "G4", "chave acima do teto pela Pedra"
    if action.kind is Kind.BUY:
        offer = next((o for o in s.key_offers.get(action.def_id, ()) if o.ref == action.ref), None)
        if offer is None or offer.unit != action.unit or action.quantity > offer.quantity:
            return "G6", "anúncio que não está na vitrine com esse preço e quantidade"
    if action.after is not None and action.after not in canceled:
        return "G5", "repostagem sem o cancelamento do pedido"
    if keys_total is None or keys_total + action.quantity > KEY_TARGET:
        return "G4", f"passaria de {KEY_TARGET} chaves"
    if action.gold > budget:
        return "G3", "sem ouro sobrando para o pedido"
    if action.kind is Kind.REQUEST and orders < 1:
        return "G8", "sem vaga de pedido de compra"
    return None


def _br(value: int) -> str:
    return f"{value:,}".replace(",", ".")
