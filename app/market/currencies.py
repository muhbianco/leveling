"""Moedas do jogo no painel lateral do keeper (dono, 08/12/2026: "um painel novo ... que vai ficar
na lateral" com diamante, ouro, Pedra de Encantamento, Núcleo do Monarca, as pedras da mineração —
rubra, âmbar e lunar — e as chaves).

Só leitura do que o feed já decodifica na vaga do mercado: a carteira e os materiais do
`character_state`/`character_patch` e as entregas da mochila (`inventory_delta`). Nada novo vai ao
jogo. Ids e nomes do `/locales/pt-BR/content.json` público do jogo (08/12).

Quantidade `None` = o jogo ainda não mandou esse item desde que o keeper entrou: o resumo de
materiais traz os itens dele até com zero, mas o que vai para a mochila (as pedras da mina, "Tudo
foi para a sua mochila") pode só chegar na entrega. O painel mostra "—", nunca um zero inventado.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from app.market import model

if TYPE_CHECKING:
    from app.market.feed import MarketView

CORE = "nucleo-monarca"
ITEMS: Mapping[str, str] = {model.STONE: model.STONE_NAME, CORE: "Núcleo do Monarca"}
MINING: Mapping[str, str] = {
    "pedra-rubra": "Pedra Rubra",
    "ambar-profundo": "Âmbar Profundo",
    "lagrima-lunar": "Lágrima Lunar",
}
# Só do painel: o feed também os segue nas entregas da mochila e não os esquece quando o resumo de
# materiais vem sem eles. A Pedra e as chaves ficam como o mercado sempre leu (fora daqui).
PANEL_ONLY = frozenset({CORE, *MINING})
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


def snapshot(view: MarketView, now: float) -> dict[str, Any]:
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
    }


def _coin(def_id: str, name: str, known: Mapping[str, int]) -> dict[str, Any]:
    return {"id": def_id, "name": name, "qty": known.get(def_id)}
