from __future__ import annotations

from app.market import currencies
from app.market.feed import MarketFeed
from tests.market_fixtures import encode, frame, schema


def feed_at(now: float = 1_000.0) -> tuple[MarketFeed, list[float]]:
    clock = [now]
    feed = MarketFeed(lambda: clock[0])
    feed.schema = schema()
    return feed, clock


def test_nothing_read_yet_shows_unknown_not_zero() -> None:
    feed, _ = feed_at()
    card = currencies.snapshot(feed.view, 1_000.0)
    assert card["diamonds"] is None and card["gold"] is None
    assert [c["qty"] for c in card["items"] + card["mining"]] == [None] * 5
    assert card["keys"] == {"total": None, "list": []}
    assert card["age_s"] is None


def test_card_from_the_real_capture() -> None:
    # Resumo de materiais de verdade (laboratório, 29/11): Pedra 25, Núcleo do Monarca 1 e as
    # chaves de masmorra com quantidade (as zeradas vêm na lista e não aparecem).
    feed, clock = feed_at()
    feed.on_frame(frame("character_patch_inventory"))
    card = currencies.snapshot(feed.view, clock[0] + 42)
    assert (card["diamonds"], card["gold"]) == (323, 38_516_201)
    assert {c["id"]: c["qty"] for c in card["items"]} == {
        "pedra-encantamento": 25,
        "nucleo-monarca": 1,
    }
    assert [c["name"] for c in card["items"]] == ["Pedra de Encantamento", "Núcleo do Monarca"]
    # A mina é de dezembro: a captura de 29/11 não traz as pedras. Sem leitura, "—" e não zero.
    assert [(c["id"], c["qty"]) for c in card["mining"]] == [
        ("pedra-rubra", None),
        ("ambar-profundo", None),
        ("lagrima-lunar", None),
    ]
    assert card["keys"]["total"] == 181 + 104 + 49 + 49 + 37 + 37
    assert [(k["name"], k["qty"]) for k in card["keys"]["list"]] == [
        ("Toca do Rei", 181),
        ("Ninho Sombrio", 104),
        ("Exército do Monarca", 49),
        ("Toca Arruinada", 49),
        ("Colmeia Rubra", 37),
        ("Cripta Sem Eco", 37),
    ]
    assert card["age_s"] == 42


def test_mining_stones_from_the_bag_and_unknown_key_names() -> None:
    feed, clock = feed_at()
    feed.on_frame(frame("character_patch_inventory"))
    clock[0] += 10
    feed.on_frame(encode({"inventory_delta": {"scope": "INVENTORY_SCOPE_BAG", "added": [
        {"uid": "31", "def_id": "pedra-rubra", "qty": 18},
        {"uid": "32", "def_id": "lagrima-lunar", "qty": 2},
        {"uid": "33", "def_id": "chave-covil-nova", "qty": 3},
    ]}}))  # fmt: skip
    card = currencies.snapshot(feed.view, clock[0])
    assert {c["id"]: c["qty"] for c in card["mining"]} == {
        "pedra-rubra": 18,
        "ambar-profundo": None,
        "lagrima-lunar": 2,
    }
    assert ("Covil nova", 3) in [(k["name"], k["qty"]) for k in card["keys"]["list"]]
    assert card["age_s"] == 0


def test_key_name_strips_the_chave_prefix() -> None:
    assert currencies.key_name("chave-ogro-tirano") == "Ogro Tirano"
    assert currencies.key_name("chave-ninho-de-kaisel") == "Ninho da Tormenta"
    assert currencies.key_name("chave-sala-do-trono") == "Sala do trono"
