from __future__ import annotations

import base64
import gzip
from dataclasses import dataclass, field

import pytest

from app.market import model
from app.market.feed import MarketFeed
from app.market.model import (
    BuyOrderFilled,
    ListingCanceled,
    ListingCreated,
    MailArrived,
    Side,
    Sold,
)
from app.market.proto import Schema, SchemaError, descriptors_from_bundle
from tests.market_fixtures import FIXTURES, encode, frame, schema, wrap_batch, wrap_lz4


@dataclass
class Clock:
    now: float = 1_000.0
    calls: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now


def feed_with_schema(clock: Clock | None = None) -> MarketFeed:
    feed = MarketFeed(clock or Clock())
    feed.schema = schema()
    return feed


def fake_bundle() -> str:
    """Como o cliente grava: cada descritor em base64 sem `=`, numa string de template."""
    raw = gzip.decompress((FIXTURES / "leveling_v1.binpb.gz").read_bytes())
    from google.protobuf import descriptor_pb2

    file_set = descriptor_pb2.FileDescriptorSet()
    file_set.ParseFromString(raw)
    parts = []
    for fd in file_set.file:
        text = base64.b64encode(fd.SerializeToString()).decode().rstrip("=")
        parts.append(f"i=t(`{text}`)")
    junk = "`" + "A" * 120 + "`"  # base64 válido que não é descritor
    return ";".join([*parts, junk, "`curto`"])


def test_schema_from_the_bundle_text_matches_the_file_set() -> None:
    files = descriptors_from_bundle(fake_bundle())
    assert len(files) == 45
    assert all(f.name.startswith("leveling/v1/") for f in files)
    assert Schema(files).version == schema().version


def test_schema_needs_descriptors() -> None:
    with pytest.raises(SchemaError):
        Schema.from_bundle("const x = `nada aqui`;")


def test_load_bundle_reports_failure_without_raising() -> None:
    feed = MarketFeed()
    assert not feed.load_bundle("sem esquema")
    assert feed.schema is None and feed.schema_error
    assert feed.load_bundle(fake_bundle())
    assert feed.schema is not None and feed.schema_error == ""


def test_book_from_the_real_capture() -> None:
    feed = feed_with_schema()
    feed.on_frame(frame("market_exchange_book"))
    book = feed.view.book
    asks = [o for o in book if o.side is Side.ASK]
    bids = [o for o in book if o.side is Side.BID]
    assert (len(book), len(asks), len(bids)) == (137, 54, 83)
    assert feed.view.book_at == 1_000.0
    best_ask = min(o.price for o in asks if o.diamonds <= 30)
    best_bid = max(o.price for o in bids if o.diamonds <= 30)
    assert best_ask == 718_000  # nawkz, 9💎 (laboratório, 11:17)
    assert best_bid == 650_000  # parede do torazinho, 30💎
    wall = next(o for o in bids if o.seller == "torazinho")
    assert (wall.diamonds, wall.gold) == (30, 19_500_000)


def test_mine_config_wallet_and_materials() -> None:
    feed = feed_with_schema()
    for name in ("market_mine", "market_config", "character_patch_inventory"):
        feed.on_frame(frame(name))
    v = feed.view
    assert (v.listing_active, v.listing_limit) == (4, 50)
    assert sum(1 for x in v.mine if x.active) == 4
    assert all(x.kind != model.EXCHANGE for x in v.mine if x.active)  # só itens do dono
    assert v.config is not None
    assert (v.config.order_limit, v.config.diamond_deposit, v.config.sale_fee) == (20, 1, 0.1)
    assert v.wallet is not None and v.wallet.diamonds == 323
    assert v.materials["pedra-encantamento"] == 25


def test_envelope_batches_and_lz4_are_opened() -> None:
    feed = feed_with_schema()
    feed.on_frame(wrap_batch(frame("character_patch_wallet"), wrap_lz4(frame("market_config"))))
    assert feed.view.wallet is not None and feed.view.config is not None
    assert feed.stats.messages == 2 and feed.stats.decoded == 2


def test_uninteresting_and_broken_frames_never_raise() -> None:
    feed = feed_with_schema()
    feed.on_frame(encode({"pong": {}}))  # campo fora da lista: nem decodifica
    feed.on_frame(b"\x00\x01\x32abc")  # lote truncado
    feed.on_frame(b"\x92\x0d\x05\x01\x02")  # campo 210 com bytes que não fecham a mensagem
    assert feed.stats.decoded == 0
    assert feed.stats.wire_errors == 1
    assert feed.stats.decode_errors == 1


def test_frames_before_the_schema_are_kept_and_replayed() -> None:
    feed = MarketFeed()
    feed.on_frame(
        encode({"character_state": {"identity": {"name": "mear"}, "wallet": {"gold": "5"}}})
    )
    feed.on_frame(frame("market_exchange_book"))
    feed.on_frame(encode({"pong": {}}))  # fora da lista: nem guarda
    assert feed.view.book == () and feed.view.hunter is None
    assert feed.load_bundle(fake_bundle())
    assert feed.view.hunter == "mear" and feed.view.wallet is not None
    assert len(feed.view.book) == 137
    assert feed.stats.decoded == 2


def test_pushes_become_events() -> None:
    clock = Clock()
    feed = feed_with_schema(clock)
    sold = {
        "market_push": {
            "sold": {
                "listing_id": "900",
                "kind": "MARKET_KIND_EXCHANGE",
                "name": "Diamante",
                "quantity": "10",
                "currency": "MARKET_CURRENCY_GOLD",
                "total": "7180000",
                "net": "7180000",
                "def_id": "cambio:diamante",
                "deposit": "1",
            }
        }
    }
    order = {
        "market_push": {
            "order": {
                "order": {"id": "77", "def_id": "chave-ogro-tirano", "unit_price": "150000",
                          "quantity": "100", "remaining": "90", "mine": True},
                "quantity": "10",
                "total": "1500000",
            }
        }
    }  # fmt: skip
    mail = {
        "mail_push": {
            "arrived": {"id": "5", "kind": "market", "gold": "7180000", "unclaimed": 3},
        }
    }
    created = {
        "market_response": {
            "created": {"listing": {"id": "901", "kind": "MARKET_KIND_EXCHANGE",
                                    "currency": "MARKET_CURRENCY_GOLD", "quantity": "5",
                                    "total": "3600000", "mine": True}}
        }
    }  # fmt: skip
    canceled = {"market_response": {"canceled": {"id": "901", "to_mail": True}}}
    for message in (sold, order, mail, created, canceled):
        feed.on_frame(encode(message))
    events = [e for _, e in feed.drain_events()]
    assert isinstance(events[0], Sold) and events[0].net == 7_180_000
    assert isinstance(events[1], BuyOrderFilled) and events[1].order.remaining == 90
    assert isinstance(events[2], MailArrived) and events[2].gold == 7_180_000
    assert isinstance(events[3], ListingCreated) and events[3].order.id == 901
    assert events[4] == ListingCanceled(901, True)
    assert feed.view.mail_unclaimed == 3
    assert feed.drain_events() == []


def test_inventory_delta_tracks_stones_and_keys_only() -> None:
    feed = feed_with_schema()
    feed.on_frame(
        encode(
            {"inventory_delta": {"added": [
                {"uid": "11", "def_id": "chave-ogro-tirano", "qty": 12},
                {"uid": "12", "def_id": "runa-necromantica", "qty": 1},
            ]}}
        )
    )  # fmt: skip
    assert feed.view.materials == {"chave-ogro-tirano": 12}
    feed.on_frame(encode({"inventory_delta": {"removed": ["11", "12"]}}))
    assert feed.view.materials == {"chave-ogro-tirano": 0}


def test_one_pile_of_two_is_not_the_total_of_the_bag() -> None:
    # 30/12: 226 pedras em duas pilhas. A entrega de uma virava o total (e a pilha vendida inteira
    # zerava a conta). Vale o resumo do jogo, que vem a cada mudança; até ele, a conta é incerta.
    feed = feed_with_schema()
    stone = model.STONE

    def summary(*piles: int) -> None:
        rows = [{"def_id": stone, "qty": n} for n in piles]
        feed.on_frame(encode({"character_patch": {"inventory": {"materials": rows}}}))

    def pile(uid: str, qty: int) -> None:
        feed.on_frame(encode({"inventory_delta": {"updated": [
            {"uid": uid, "def_id": stone, "qty": qty}]}}))  # fmt: skip

    summary(226)
    assert feed.view.materials[stone] == 226 and not feed.view.unsure
    pile("2", 27)
    assert feed.view.materials[stone] == 226 and feed.view.unsure == {stone}
    summary(227)
    assert feed.view.materials[stone] == 227 and not feed.view.unsure
    # Vendida a pilha de 200 inteira.
    pile("1", 200)
    feed.on_frame(encode({"inventory_delta": {"removed": ["1"]}}))
    assert feed.view.materials[stone] == 227 and feed.view.unsure == {stone}
    summary(27)
    assert feed.view.materials[stone] == 27 and not feed.view.unsure
    # O resumo antes da entrega: as pilhas batem com ele, a conta é certa.
    summary(28)
    pile("2", 28)
    assert feed.view.materials[stone] == 28 and not feed.view.unsure
    # Uma linha por pilha no resumo: soma, como o cliente do jogo.
    summary(200, 28)
    assert feed.view.materials[stone] == 228


def test_panel_items_follow_the_bag_and_survive_a_summary_without_them() -> None:
    # Painel de moedas (08/12): núcleo e pedras da mina também são seguidos na mochila; o resumo de
    # materiais que não os traz não apaga o que a entrega disse.
    feed = feed_with_schema()
    feed.on_frame(encode({"inventory_delta": {"added": [
        {"uid": "41", "def_id": "pedra-rubra", "qty": 7},
        {"uid": "42", "def_id": "ambar-profundo", "qty": 1},
        {"uid": "43", "def_id": "chave-ogro-tirano", "qty": 30},
    ]}}))  # fmt: skip
    feed.on_frame(frame("character_patch_inventory"))  # resumo de 29/11: sem pedras da mina
    m = feed.view.materials
    assert (m["pedra-rubra"], m["ambar-profundo"]) == (7, 1)
    assert m["nucleo-monarca"] == 1 and m["pedra-encantamento"] == 25  # o resumo manda nesses
    # O que o mercado lê fica como sempre: a chave sabida só pela entrega sai com o resumo.
    assert "chave-ogro-tirano" not in m
    feed.on_frame(encode({"inventory_delta": {"removed": ["41"]}}))
    assert feed.view.materials["pedra-rubra"] == 0


def test_a_mining_stone_the_summary_stops_listing_is_gone() -> None:
    feed = feed_with_schema()

    def summary(*rows: tuple[str, int]) -> None:
        feed.on_frame(encode({"character_patch": {"inventory": {"materials": [
            {"def_id": d, "qty": n} for d, n in rows]}}}))  # fmt: skip

    feed.on_frame(encode({"inventory_delta": {"added": [
        {"uid": "31", "def_id": "pedra-rubra", "qty": 18}]}}))  # fmt: skip
    summary((model.STONE, 5), ("pedra-rubra", 18))
    feed.on_frame(encode({"inventory_delta": {"removed": ["31"]}}))
    summary((model.STONE, 5))
    assert feed.view.materials["pedra-rubra"] == 0
    summary((model.STONE, 5))
    assert feed.view.materials["pedra-rubra"] == 0


def test_a_summary_with_the_panel_item_wins_over_the_bag() -> None:
    feed = feed_with_schema()
    feed.on_frame(encode({"inventory_delta": {"added": [
        {"uid": "51", "def_id": "nucleo-monarca", "qty": 9}]}}))  # fmt: skip
    assert feed.view.materials == {"nucleo-monarca": 9}
    feed.on_frame(frame("character_patch_inventory"))
    assert feed.view.materials["nucleo-monarca"] == 1


def test_vitrine_and_open_orders_searches_are_kept() -> None:
    # Materiais (30/11): a tela só dispara a busca; o resultado vem pelo protocolo.
    clock = Clock()
    feed = feed_with_schema(clock)
    feed.on_frame(frame("market_page"))
    page = feed.view.page
    assert len(page) == 24 and feed.view.page_at == clock.now
    assert page[0].seller == "pairosouza" and page[0].kind == model.ITEM
    assert not page[0].offer_only and not page[0].mine
    clock.now += 5
    feed.on_frame(frame("market_order_page"))
    assert len(feed.view.order_page) == 24 and feed.view.order_page_at == clock.now
    assert feed.view.order_page[0].open


def test_inventory_delta_tracks_any_key_id() -> None:
    # O id na bolsa da chave do Colosso e do Minotauro ainda não foi visto: toda chave é seguida.
    feed = feed_with_schema()
    feed.on_frame(encode({"inventory_delta": {"added": [
        {"uid": "21", "def_id": "chave-colosso-de-gelo", "qty": 3}]}}))  # fmt: skip
    assert feed.view.materials == {"chave-colosso-de-gelo": 3}


def test_a_vitrine_purchase_becomes_an_event_and_the_page_keeps_its_total() -> None:
    feed = feed_with_schema()
    feed.on_frame(frame("market_page"))
    assert feed.view.page_total == 5794  # a busca achou 5.794; a página traz 24
    feed.on_frame(encode({"market_response": {"bought": {
        "id": "901", "quantity": "20", "total": "3000000", "remaining": "10"}}}))  # fmt: skip
    events = [e for _, e in feed.drain_events() if isinstance(e, model.Bought)]
    assert [(e.listing_id, e.quantity, e.total, e.remaining) for e in events] == [
        (901, 20, 3_000_000, 10)
    ]


def test_my_orders_follow_the_new_request_and_each_delivery() -> None:
    # Revisão de 30/11: "Meus pedidos" só é lido a cada 30 min; o pedido criado entra na tela e a
    # entrega atualiza o que falta (sem perder nome e status, que o push pode não trazer).
    feed = feed_with_schema()
    created = {"id": "77", "status": "MARKET_ORDER_STATUS_OPEN", "def_id": "chave-ogro-tirano",
               "name": "Chave do Ogro Tirano", "unit_price": "150000", "quantity": "100",
               "remaining": "100", "mine": True}  # fmt: skip
    feed.on_frame(encode({"market_response": {"order_created": {"order": created}}}))
    delivered = {"id": "77", "def_id": "chave-ogro-tirano", "unit_price": "150000",
                 "quantity": "100", "remaining": "90", "mine": True}  # fmt: skip
    feed.on_frame(encode({"market_push": {"order": {"order": delivered, "quantity": "10",
                                                    "total": "1500000"}}}))  # fmt: skip
    (order,) = feed.view.my_orders
    assert (order.id, order.remaining, order.open) == (77, 90, True)
    assert order.name == "Chave do Ogro Tirano"


def test_the_mailbox_counts_only_letters_with_goods() -> None:
    feed = feed_with_schema()
    letters = [
        {"id": "1", "kind": "reward"},  # só a Bless
        {"id": "2", "kind": "market", "gold": "5"},
        {"id": "3", "kind": "return", "items": [{"uid": "7", "def_id": "x", "qty": 1}]},
        {"id": "4", "kind": "market", "gold": "9", "claimed_at_ms": "1"},  # já recolhida
    ]
    page = {"page": {"entries": letters, "total": 9, "unclaimed": 3}}
    feed.on_frame(encode({"mail_response": page}))
    assert (feed.view.mail_left, feed.view.mail_unclaimed, feed.view.mail_gains) == (2, 3, 0)
    feed.on_frame(encode({"mail_response": {"claimed": {"unclaimed": 1}}}))  # não veio nada
    assert (feed.view.mail_left, feed.view.mail_gains) == (None, 0)
    feed.on_frame(encode({"mail_response": {"claimed": {"gold": "5", "items": 1}}}))
    assert (feed.view.mail_left, feed.view.mail_gains) == (0, 1)
    # Cartas fora desta página: não dá para saber o que trazem.
    page = {"page": {"entries": letters[:1], "total": 30, "unclaimed": 4}}
    feed.on_frame(encode({"mail_response": page}))
    assert feed.view.mail_left == 3
