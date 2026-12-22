"""Moedas do jogo no painel lateral do keeper (dono, 08/12/2026: "um painel novo ... que vai ficar
na lateral" com diamante, ouro, Pedra de Encantamento, Núcleo do Monarca, as pedras da mineração —
rubra, âmbar e lunar — e as chaves). As insígnias e os núcleos entraram em 22/12 (dono: "é uma
currency importante tbm" e "o inventario ainda nao exibe as currencys novas"): a cadeia inteira,
de `model.CORE_ITEMS`.

Só leitura do que o feed já decodifica na vaga do mercado: a carteira e os materiais do
`character_state`/`character_patch` e as entregas da mochila (`inventory_delta`). Nada novo vai ao
jogo. Ids e nomes do `/locales/pt-BR/content.json` público do jogo (08/12).

Quantidade `None` = o jogo ainda não mandou esse item desde que o keeper entrou: o resumo de
materiais traz os itens dele até com zero, mas o que vai para a mochila (as pedras da mina, "Tudo
foi para a sua mochila") pode só chegar na entrega. O painel mostra "—", nunca um zero inventado.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.market import model

if TYPE_CHECKING:
    from app.market.feed import MarketView

ITEMS: Mapping[str, str] = {model.STONE: model.STONE_NAME, **model.CORE_ITEMS}
MINING: Mapping[str, str] = {
    "pedra-rubra": "Pedra Rubra",
    "ambar-profundo": "Âmbar Profundo",
    "lagrima-lunar": "Lágrima Lunar",
}
# Só do painel: o feed também os segue nas entregas da mochila e não os esquece quando o resumo de
# materiais vem sem eles. A Pedra e as chaves ficam como o mercado sempre leu (fora daqui).
PANEL_ONLY = frozenset({*model.CORE_ITEMS, *MINING})
KEY_PREFIX = "chave-"
# Nome de cada chave sem o "Chave do/da" (cabe na lateral). Chave nova do jogo: o nome sai do id.
KEY_NAMES: Mapping[str, str] = {
    "chave-ninho-sombrio": "Ninho Sombrio",
    "chave-toca-arruinada": "Toca Arruinada",
    "chave-toca-do-rei": "Toca do Rei",
    "chave-comandante": "Comandante",
    "chave-conde": "Conde",
    "chave-ogro-tirano": "Ogro Tirano",
    "chave-matriarca-tumular": "Matriarca Tumular",
    "chave-minotauro-do-labirinto": "Minotauro do Labirinto",
    "chave-colosso-glacial": "Colosso Glacial",
    "chave-covil-naga": "Covil da Naga",
    "chave-toca-do-urso-alfa": "Toca do Urso Alfa",
    "chave-fortaleza-orc": "Fortaleza Orc",
    "chave-ninho-de-kaisel": "Ninho da Tormenta",
    "chave-covil-de-kamish": "Colmeia Rubra",
    "chave-exercito-do-monarca": "Exército do Monarca",
    "chave-cripta-sem-eco": "Cripta Sem Eco",
    "chave-observatorio-do-tempo-quebrado": "Observatório do Tempo Quebrado",
    "chave-abismo-do-eclipse": "Abismo do Eclipse",
    "chave-ninho-do-wyrm-estilhacado": "Ninho do Wyrm Estilhaçado",
    "chave-fornalha-da-brecha": "Fornalha da Brecha",
    "chave-cemiterio-dos-dragoes-ancioes": "Cemitério dos Dragões Anciões",
}


def key_name(def_id: str) -> str:
    known = KEY_NAMES.get(def_id)
    if known is not None:
        return known
    return def_id.removeprefix(KEY_PREFIX).replace("-", " ").capitalize()


@dataclass(frozen=True, slots=True)
class Owned:
    """As ordens que o robô criou, pelos ids do jogo: `listings` em "Minhas vendas" (câmbio e
    anúncio de Pedra), `requests` em "Meus pedidos" (chaves). O resto é do dono, feito à mão."""

    listings: frozenset[int] = frozenset()
    requests: frozenset[int] = frozenset()


def snapshot(view: MarketView, now: float, owned: Owned | None = None) -> dict[str, Any]:
    """O cartão de moedas, pronto para o painel. `age_s` = segundos desde o último dado do jogo."""
    known: Mapping[str, int] = view.materials if view.materials_at else {}
    wallet = view.wallet
    keys = sorted(
        ((d, n) for d, n in known.items() if d.startswith(KEY_PREFIX) and n > 0),
        key=lambda item: (-item[1], key_name(item[0])),
    )
    latest = max(view.wallet_at, view.materials_at)
    return {
        "diamonds": None if wallet is None else wallet.diamonds,
        "gold": None if wallet is None else wallet.gold,
        "items": [_coin(d, name, known) for d, name in ITEMS.items()],
        "mining": [_coin(d, name, known) for d, name in MINING.items()],
        "keys": {
            "total": sum(n for _, n in keys) if view.materials_at else None,
            "list": [{"id": d, "name": key_name(d), "qty": n} for d, n in keys],
        },
        "age_s": None if latest <= 0 else max(0, round(now - latest)),
        "market": in_market(view, now, owned or Owned()),
    }


def in_market(view: MarketView, now: float, owned: Owned) -> dict[str, Any] | None:
    """O que está no mercado e não na bolsa (dono, 15/12: "não consigo ver a currency que está
    dentro do mercado nem as ordens que estão abertas"): os anúncios ativos de "Minhas vendas" e os
    pedidos abertos de "Meus pedidos", como o jogo mandou na última olhada. Venda de câmbio segura
    o 💎; compra de câmbio, o ouro; anúncio, o item; pedido, a moeda do que falta chegar. None =
    o jogo ainda não mandou nenhuma das duas listas (só manda com o mercado aberto)."""
    if view.mine_at <= 0 and view.my_orders_at <= 0:
        return None
    held = {"diamonds": 0, "gold": 0}
    items: dict[str, int] = {}
    orders: list[dict[str, Any]] = []
    for x in view.mine:
        if not x.active or x.quantity <= 0:
            continue
        row: dict[str, Any] = {"id": x.id, "robot": x.id in owned.listings,
                               "created_ms": x.created_ms, "expires_ms": x.expires_ms}  # fmt: skip
        exchange = model.exchange_order({"kind": x.kind, "currency": x.currency,
                                         "quantity": x.quantity, "total": x.total})  # fmt: skip
        if exchange is not None:
            # Venda de 💎 por ouro ou compra de 💎 com ouro: o preço é sempre em ouro por 💎.
            selling = exchange.side is model.Side.ASK
            held["diamonds" if selling else "gold"] += x.quantity
            row.update(kind="venda" if selling else "compra", name="💎",
                       qty=exchange.diamonds, unit=exchange.gold // exchange.diamonds,
                       total=exchange.gold, currency="ouro")  # fmt: skip
        else:
            # No resumo só o que é moeda do cartão (Pedra, insígnias, núcleos, pedras da mina); o
            # resto (essência, sombra) aparece só na lista de ordens.
            if x.def_id in ITEMS or x.def_id in MINING:
                items[x.def_id] = items.get(x.def_id, 0) + x.quantity
            row.update(kind="anuncio", name=x.name or _name(x.def_id, ""), qty=x.quantity,
                       unit=x.unit_price, total=x.unit_price * x.quantity,
                       currency=_currency(x.currency))  # fmt: skip
        orders.append(row)
    for o in view.my_orders:
        if not o.open or o.remaining <= 0:
            continue
        currency = _currency(o.currency)
        held["diamonds" if currency == "diamante" else "gold"] += o.unit_price * o.remaining
        orders.append({"id": o.id, "robot": o.id in owned.requests, "kind": "pedido",
                       "name": o.name or _name(o.def_id, ""), "qty": o.remaining,
                       "of": o.quantity,
                       "unit": o.unit_price, "total": o.unit_price * o.remaining,
                       "currency": currency, "created_ms": o.created_ms,
                       "expires_ms": o.expires_ms})  # fmt: skip
    orders.sort(key=_order_key)
    latest = max(view.mine_at, view.my_orders_at)
    return {
        "diamonds": held["diamonds"],
        "gold": held["gold"],
        "items": [{"id": d, "name": _name(d, ""), "qty": n} for d, n in sorted(items.items())],
        "orders": orders,
        "listings": {"active": view.listing_active, "limit": view.listing_limit},
        "age_s": max(0, round(now - latest)),
    }


def _order_key(row: Mapping[str, Any]) -> tuple[int, str, int]:
    """Câmbio como no book (vendas do menor preço, compras do maior); o resto por nome e preço."""
    rank = {"venda": 0, "compra": 1, "anuncio": 2, "pedido": 3}[row["kind"]]
    if row["kind"] == "compra":
        return rank, "", -row["unit"]
    return rank, row["name"] if rank > 1 else "", row["unit"]


def _currency(currency: str) -> str:
    return "diamante" if currency == model.DIAMOND else "ouro"


def _name(def_id: str, name: str) -> str:
    if def_id.startswith(KEY_PREFIX):
        return key_name(def_id)
    return ITEMS.get(def_id) or MINING.get(def_id) or name or def_id


def _coin(def_id: str, name: str, known: Mapping[str, int]) -> dict[str, Any]:
    return {"id": def_id, "name": name, "qty": known.get(def_id)}
