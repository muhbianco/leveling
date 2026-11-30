"""Materiais (dono, 29-30/11): chaves das 4 masmorras de Pedra e venda das Pedras.

- **Chaves:** alvo de 200 no total, as 4 somadas (na bolsa + o que ainda falta chegar dos pedidos do
  robô). Compra por pedido de compra: 1 acima do melhor pedido alheio daquela chave, até o teto pelo
  piso garantido (1 Pedra por chave): 0,9 * Pedra (taxa da vitrine) ÷ 1,1 (10% de margem) =
  0,818 * Pedra. Sem pedido alheio, pesca a 70% do teto. A falta é dividida entre as chaves, da mais
  barata para a mais cara. Só com o ouro que sobra: o ciclo só olha materiais quando o câmbio não
  agiu, e as recompras que esperam ficam de fora (`gold_budget`).
- **Pedras:** tudo o que está na bolsa vai à vitrine por 2 dias, a 1 abaixo do menor anúncio em
  ouro de outro jogador, com piso de 150k. Anúncio do robô parado mais de 5% acima disso por 6 h
  sai da vitrine (as pedras voltam pelo correio e são anunciadas de novo no preço do momento).
- Chave cujo id na bolsa ainda não foi confirmado pelo protocolo (nome e id juntos num pedido ou
  anúncio) não é comprada: com o id errado a bolsa leria 0 e o robô compraria sem parar.

Função pura, como `engine.py`; `check` é a trava (G4/G5 do plano) e confere tudo de novo.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from app.market.model import STONE, STONE_NAME

KEY_TARGET = 200
KEY_CEILING_SHARE = 0.818
KEY_FISH_SHARE = 0.70
STONE_FLOOR = 150_000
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


@dataclass(frozen=True, slots=True)
class Offer:
    """Anúncio de Pedra de outro jogador na vitrine (em ouro, não "só oferta")."""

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
    """1 abaixo do menor anúncio em ouro de outro jogador, nunca abaixo do piso."""
    if offers is None:
        return None
    units = [o.unit for o in offers if o.unit > 0 and o.quantity > 0]
    if not units:
        return None
    return max(STONE_FLOOR, min(units) - 1)


def key_ceiling(price: int) -> int:
    """Teto da chave pelo piso garantido (1 Pedra por chave), com a taxa e 10% de margem."""
    return math.floor(price * KEY_CEILING_SHARE)


def key_unit(best: int | None, ceiling: int) -> int:
    """1 acima do melhor pedido alheio, até o teto; sem rival, pesca a 70% do teto."""
    if best is None:
        return math.floor(ceiling * KEY_FISH_SHARE)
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
    ceiling = key_ceiling(price)
    leaving: set[int] = set()
    for mine in s.requests:
        if mine.unit > ceiling:
            actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                                  f"acima do teto ({_br(ceiling)})", ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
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
    if deficit < MIN_REQUEST:
        return _done(actions, notes, price, ceiling)
    asked = {m.def_id for m in s.requests}
    candidates = sorted(
        ((key_unit(s.key_bids.get(d), ceiling), d) for d in s.key_names if d not in asked),
    )
    if not candidates:
        return _done(actions, notes, price, ceiling)
    budget = s.gold_budget
    headroom = s.order_headroom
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
                              f"faltam {deficit} chaves para {KEY_TARGET}"))  # fmt: skip
        budget -= quantity * unit
        deficit -= quantity
        headroom -= 1
    if poor:
        notes.append("chaves: sem ouro sobrando para mais pedidos")
    return _done(actions, notes, price, ceiling)


def _done(actions: list[Action], notes: list[str], price: int | None, ceiling: int | None) -> Plan:
    return Plan(tuple(actions), tuple(notes), price, ceiling)


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str


def check(proposed: Plan, s: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Trava dos materiais, de novo e por conta própria (o plano pode vir de outro lugar):
    G4 chave só até o teto, total até 200 e dentro do ouro que sobra; Pedra nunca abaixo de 150k nem
    além do que há na bolsa; G5 cancela só o que o robô criou; até 3 ações por olhada."""
    allowed: list[Action] = []
    refused: list[Refusal] = []
    price = stone_price(s.offers)
    ceiling = None if price is None else key_ceiling(price)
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
        elif action.kind is Kind.REQUEST:
            budget -= action.gold
            orders -= 1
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
    # pedido de chave
    if action.def_id not in s.key_names:
        return "G4", "chave fora das 4 de Pedra (ou com o id não confirmado)"
    if ceiling is None or action.unit > ceiling:
        return "G4", "chave acima do teto pela Pedra"
    if action.after is not None and action.after not in canceled:
        return "G5", "repostagem sem o cancelamento do pedido"
    if keys_total is None or keys_total + action.quantity > KEY_TARGET:
        return "G4", f"passaria de {KEY_TARGET} chaves"
    if action.gold > budget:
        return "G3", "sem ouro sobrando para o pedido"
    if orders < 1:
        return "G8", "sem vaga de pedido de compra"
    return None


def _br(value: int) -> str:
    return f"{value:,}".replace(",", ".")
