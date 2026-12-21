"""Chaves e pedras (20/12): preços pelo histórico, 30% das pedras na bolsa e chaves até 400."""

from __future__ import annotations

from dataclasses import replace

from app.market import materials
from app.market.materials import Action, History, Kind, Mine, Offer, Plan, Snapshot, Trade
from app.market.model import DIAMOND, GOLD

NOW = 1_800_000_000.0
HOUR = 3600.0
OGRO, MATRIARCA, MINOTAURO, COLOSSO = (
    "chave-ogro-tirano",
    "chave-matriarca-tumular",
    "chave-minotauro-do-labirinto",
    "chave-colosso-glacial",
)
NAMES = {
    OGRO: "Chave do Ogro Tirano",
    MATRIARCA: "Chave da Matriarca Tumular",
    MINOTAURO: "Chave do Minotauro do Labirinto",
    COLOSSO: "Chave do Colosso Glacial",
}
STONE = "pedra-encantamento"
KeyOffer = materials.KeyOffer


def trades(units: tuple[int, ...], quantity: int = 10, hours_ago: float = 1) -> tuple[Trade, ...]:
    return tuple(Trade(u, quantity, NOW - hours_ago * HOUR) for u in units)


# Pedra vendida a 100-120 mil (mediana 110.000, 1º quartil 105.000) e chaves a 90-100 mil (mediana
# 95.000). Teto da chave: 0,818 x 110.000 = 89.980; piso do pedido: 0,9 x 95.000 = 85.500.
STONE_SALES = trades((100_000, 105_000, 110_000, 115_000, 120_000))
KEY_SALES = trades((90_000, 92_000, 95_000, 98_000, 100_000), hours_ago=2)
CEILING, FLOOR = 89_980, 85_500


def snap(**kw: object) -> Snapshot:
    base = Snapshot(
        now=NOW,
        gold_budget=50_000_000,
        stones=0,
        keys=dict.fromkeys(NAMES, 0),
        key_names=NAMES,
        offers=(Offer(112_000, 50, "leozinho"), Offer(113_000, 30, "x")),
        key_bids={OGRO: 86_000},
        listing_headroom=10,
        order_headroom=20,
        history=History(STONE_SALES, KEY_SALES),
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def mine(
    ref: int, def_id: str, unit: int, quantity: int, hours_ago: float, currency: str = GOLD
) -> Mine:
    return Mine(ref, def_id, NAMES.get(def_id, "Pedra de Encantamento"), unit, quantity,
                int((NOW - hours_ago * HOUR) * 1000), currency)  # fmt: skip


def kinds(plan: Plan) -> list[tuple[str, str, int, int]]:
    return [(a.kind.value, a.def_id, a.quantity, a.unit) for a in plan.actions]


def sell(quantity: int, unit: int) -> Action:
    return Action(Kind.SELL, STONE, "Pedra de Encantamento", quantity, unit, "t")


def ask(def_id: str, quantity: int, unit: int, after: int | None = None) -> Action:
    return Action(Kind.REQUEST, def_id, NAMES.get(def_id, def_id), quantity, unit, "t",
                  after=after)  # fmt: skip


def check(actions: list[Action], **kw: object) -> list[str]:
    s = snap(**kw)
    allowed, refused = materials.check(Plan(tuple(actions), ()), s)
    codes = {id(r.action): r.code for r in refused}
    return ["ok" if any(a is x for x in allowed) else codes[id(a)] for a in actions]


# --- preços pelo histórico ----------------------------------------------------------------------


def test_prices_come_from_the_history() -> None:
    p = materials.prices(snap())
    assert (p.stone_ref, p.stone_floor, p.stone_low, p.stone_sell) == (110_000, 105_000, 112_000,
                                                                       111_999)  # fmt: skip
    assert (p.key_ref, p.key_ceiling, p.key_floor) == (95_000, CEILING, FLOOR)
    plan = materials.plan(snap())
    assert plan.stone_price == 111_999 and plan.key_ceiling == CEILING
    assert "Pedra: vendas a 110.000 (piso 105.000); menor anúncio 112.000" in plan.notes
    assert "chaves: vendas a 95.000, pedido a partir de 85.500, teto 89.980" in plan.notes


def test_a_dump_is_one_sale_and_does_not_pull_the_price() -> None:
    # 11/12: 98 chaves a 10.000 num pedido. Com o peso da quantidade, o despejo viraria a mediana.
    dump = (*KEY_SALES, Trade(10_000, 98, NOW - 30 * HOUR))
    assert materials.prices(snap(history=History(STONE_SALES, dump))).key_ref == 95_000
    # Pedra despejada a 30-36 mil (vista em 12/2026): fora da faixa, o piso não cai.
    stone = (*STONE_SALES, Trade(30_000, 40, NOW - HOUR), Trade(36_000, 20, NOW - HOUR))
    p = materials.prices(snap(history=History(stone, KEY_SALES)))
    assert (p.stone_ref, p.stone_floor) == (110_000, 105_000)


def test_few_recent_sales_use_the_week_and_none_give_no_price() -> None:
    recent = trades((200_000, 210_000), hours_ago=10)
    week = trades((100_000, 105_000, 110_000, 115_000), hours_ago=100)
    assert materials.recent((*recent, *week), NOW, 72) == (*recent, *week)
    assert materials.recent(recent, NOW, 72) == ()  # 2 vendas na semana: poucas
    old = trades((100_000,) * 5, hours_ago=8 * 24)
    assert materials.recent(old, NOW, 72) == ()
    p = materials.prices(snap(history=History()))
    assert p == materials.Prices(stone_low=112_000)


def test_the_floor_follows_a_market_that_falls_for_days_but_not_below_the_minimum() -> None:
    # Dono, 20/12: "o valor da pedra ta oscilando bastante, podendo cair até 90k ou quem sabe até
    # menos". O piso é o 1º quartil das vendas: segue a queda que dura.
    falling = trades((88_000, 89_000, 90_000, 91_000, 92_000))
    p = materials.prices(snap(history=History(falling, KEY_SALES),
                              offers=(Offer(91_000, 20, "a"),)))  # fmt: skip
    assert (p.stone_ref, p.stone_floor, p.stone_sell) == (90_000, 89_000, 90_999)
    assert p.key_ceiling == 73_620  # 0,818 x 90.000
    crashed = trades((40_000, 41_000, 42_000, 43_000, 44_000))
    assert materials.prices(snap(history=History(crashed, KEY_SALES))).stone_floor == 50_000


def test_the_ceiling_never_passes_the_cheapest_stone_now_or_the_key_sales() -> None:
    # A Pedra caiu agora (todos os anúncios a 70.000): o teto usa no máximo 10% acima dele.
    cheap = tuple(Offer(70_000, 10, f"v{n}") for n in range(3))
    assert materials.prices(snap(offers=cheap)).key_ceiling == 62_985  # 0,818 x 77.000, para baixo
    # Chaves vendidas a 60.000: o teto não passa de 66.000.
    keys = trades((58_000, 59_000, 60_000, 61_000, 62_000))
    p = materials.prices(snap(history=History(STONE_SALES, keys)))
    assert (p.key_ref, p.key_ceiling, p.key_floor) == (60_000, 66_000, 54_000)


def test_the_brain_only_lowers_the_ceiling_and_moves_the_floor() -> None:
    assert materials.prices(snap(ceiling_share=0.6)).key_ceiling == 66_000
    assert materials.prices(snap(ceiling_share=0.6)).key_floor == 66_000  # nunca acima do teto
    assert materials.prices(snap(ceiling_share=0.95)).key_ceiling == CEILING
    assert materials.prices(snap(fish_share=0.7)).key_floor == 66_500


def test_key_ceiling() -> None:
    assert materials.key_ceiling(110_000) == CEILING  # 0,9 / 1,1 da Pedra
    assert materials.key_ceiling(110_000, 0.6) == 66_000  # o cérebro só baixa a fração
    assert materials.key_ceiling(110_000, 0.95) == CEILING


def test_an_isolated_cheap_stone_listing_does_not_set_the_price() -> None:
    # 30/11: um anúncio barato isolado (mesmo de 1 pedra, ou dois iguais) puxaria a bolsa inteira.
    bait = (Offer(160_000, 1, "isca"), Offer(160_000, 1, "isca"), Offer(250_000, 9, "a"),
            Offer(252_000, 4, "b"), Offer(255_000, 30, "c"))  # fmt: skip
    assert materials.stone_low(bait) == 250_000
    assert materials.stone_low((Offer(180_000, 1, "x"), Offer(250_000, 3, "a"))) == 250_000
    # Mercado caindo de verdade (todos perto): o mais barato vale.
    falling = (Offer(238_000, 5, "a"), Offer(240_000, 5, "b"), Offer(246_000, 5, "c"))
    assert materials.stone_low(falling) == 238_000
    assert materials.stone_low(()) is None and materials.stone_low(None) is None


# --- Pedra à venda: 30% ficam na bolsa ----------------------------------------------------------


def test_thirty_percent_of_the_stones_stay_in_the_bag() -> None:
    # Dono, 20/12: "deixa 30% das pedras na bag, pois agora o repair automatico do jogo, gasta
    # pedra de encantamento".
    plan = materials.plan(snap(stones=100))
    stones = [a for a in plan.actions if a.kind is Kind.SELL]
    assert [(a.quantity, a.unit, a.currency) for a in stones] == [(70, 111_999, GOLD)]
    assert stones[0].reason == "1 abaixo do menor anúncio; ficam 30 na guarda"
    # As anunciadas pelo robô contam: 30% de 120 = 36 ficam.
    listed = (mine(9, STONE, 120_000, 20, 5),)
    plan = materials.plan(snap(stones=100, listings=listed))
    assert [a.quantity for a in plan.actions if a.kind is Kind.SELL] == [64]
    # Pouca pedra: nada a anunciar.
    plan = materials.plan(snap(stones=6))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert "6 pedras na bolsa (0 à venda), 2 na guarda: nada a anunciar" in plan.notes


def test_the_guard_written_in_the_book_decides_what_stays() -> None:
    # 21/12: com a guarda gravada, fica ela, não 30% da olhada.
    plan = materials.plan(snap(stones=100, stone_guard=55))
    assert [a.quantity for a in plan.actions if a.kind is Kind.SELL] == [45]
    assert materials.stones_kept(snap(stones=20, stone_guard=55)) == 20  # nunca mais que a bolsa
    plan = materials.plan(snap(stones=55 + materials.MIN_LISTING - 1, stone_guard=55))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert check([sell(46, 111_999)], stones=100, stone_guard=55) == ["G4"]


def test_the_guard_grows_thirty_percent_of_each_entry_and_never_shrinks_by_itself() -> None:
    # Dono, 21/12: "hoje entrou na bag 100. eu vendi 70 e fiquei com 30. desses 30 o keeper nao
    # mexe nunca mais. é guarda. amanha entrou mais 500, eu vendo 70% e deixo a sobra guardada
    # junto com os 30 de ontem".
    day1 = materials.guard_start(100, 0, at=1.0)
    assert day1.stones == 30
    # Vendeu as 70 (saíram da bolsa para o anúncio e venderam): nada entrou, a guarda segue 30.
    sold = materials.guard_step(day1, 30, 0, 70, at=2.0)
    assert (sold.stones, sold.seen) == (30, 30)
    # Amanhã entram 500: a guarda vai a 30 + 150.
    day2 = materials.guard_step(sold, 530, 0, 0, at=3.0)
    assert day2.stones == 180
    assert materials.stones_sellable(snap(stones=530, stone_guard=day2.stones)) == 350
    # O reparo do jogo gastou 20 e a bolsa ficou abaixo da guarda: a guarda é o que há.
    spent = materials.guard_step(replace(day2, seen=180), 160, 0, 0, at=4.0)
    assert spent.stones == 160
    # Entradas de 1 pedra somam a fração: 10 entradas de 1 = 3 na guarda, não 10.
    g = materials.guard_start(0, 0, at=0.0)
    for n in range(1, 11):
        g = materials.guard_step(g, n, 0, 0, at=float(n))
    assert g.stones == 3


def test_stones_back_from_an_expired_listing_are_not_an_entry() -> None:
    # A olhada em que o anúncio do robô venceu e a pedra ainda está no correio não grava
    # (`guard_peek`): na olhada seguinte, a pedra de volta na bolsa empata com o anúncio de antes.
    g = materials.guard_start(100, 0, at=1.0)  # 30 de guarda
    g = materials.guard_step(g, 30, 70, 0, at=2.0)  # o robô anunciou 70
    assert materials.guard_peek(g, 30, 0, 0) == 30  # venceu, as 70 no correio: nada muda
    back = materials.guard_step(g, 100, 0, 0, at=3.0)  # chegaram na bolsa
    assert back.stones == 30
    assert materials.stones_sellable(snap(stones=100, stone_guard=back.stones)) == 70
    # O que entra numa olhada que não grava já conta nela.
    assert materials.guard_peek(g, 130, 70, 0) == 60


def test_the_first_guard_is_rebuilt_from_the_book_since_the_30_percent_rule() -> None:
    # A vaga 1 de 20/12 20:42 a 21/12 13:49 (o livro do mercado): 129 na bolsa e o robô anunciou
    # 90; a regra antiga anunciou depois 29 e 6 e 6 da guarda; às 13:21 entraram 202.
    h = 3600.0
    points = [(0.0, 129, 0), (0.2 * h, 39, 90), (1.2 * h, 40, 90), (1.6 * h, 41, 90),
              (2.0 * h, 41, 0), (2.2 * h, 42, 0), (2.5 * h, 12, 29), (3.0 * h, 13, 29),
              (4.2 * h, 22, 29), (4.3 * h, 16, 35), (4.4 * h, 16, 29), (4.6 * h, 17, 29),
              (5.0 * h, 18, 29), (5.1 * h, 19, 29), (5.4 * h, 21, 29), (5.5 * h, 15, 35),
              (5.6 * h, 15, 29), (7.4 * h, 16, 29), (8.1 * h, 17, 29), (16.7 * h, 219, 29),
              (17.1 * h, 220, 29)]  # fmt: skip
    sold = [(1.9 * h, 90), (4.35 * h, 6), (5.55 * h, 6)]
    g = materials.guard_replay(points, sold)
    assert g is not None and g.at == 17.1 * h and g.seen == 249
    # 39 do começo + 30% de 223 entradas (as 202 e as de 1 em 1).
    assert g.stones == 106
    assert materials.guard_replay([], sold) is None


def test_stones_wait_below_the_floor_without_history_or_the_vitrine() -> None:
    low = (Offer(100_000, 50, "a"), Offer(101_000, 50, "b"))
    plan = materials.plan(snap(stones=100, offers=low))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert ("100 pedras na bolsa (0 à venda), 30 na guarda: venda espera (menor anúncio abaixo do "
            "piso de 105.000)") in plan.notes  # fmt: skip
    plan = materials.plan(snap(stones=100, offers=None))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert any(n.endswith("a vitrine da Pedra não voltou, a venda espera") for n in plan.notes)
    plan = materials.plan(snap(stones=100, history=History()))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert any(n.endswith("venda espera (sem histórico de vendas para o piso)") for n in plan.notes)
    # Sem anúncio de outro jogador: o preço das vendas.
    plan = materials.plan(snap(stones=100, offers=()))
    sold = next(a for a in plan.actions if a.kind is Kind.SELL)
    assert (sold.unit, sold.reason) == (110_000, "sem anúncio de outro jogador: preço das vendas; "
                                                 "ficam 30 na guarda")  # fmt: skip


def test_robot_stone_listings_stay_until_they_expire() -> None:
    # Dono, 20/12: "nao precisa reposcionar pedra, a gente esperar 1 dia vencer e a rotina cuida
    # de por de novo".
    listed = (mine(9, STONE, 130_000, 30, 20), mine(10, STONE, 1, 10, 20, currency=DIAMOND))
    plan = materials.plan(snap(stones=0, listings=listed))
    assert not [a for a in plan.actions if a.kind in (Kind.DELIST, Kind.SELL)]


# --- chaves até 400 -----------------------------------------------------------------------------


def test_keys_fill_the_400_with_requests_at_the_bid() -> None:
    plan = materials.plan(snap())
    requests = [(a.def_id, a.quantity, a.unit) for a in plan.actions if a.kind is Kind.REQUEST]
    # O Ogro tem um pedido de outro jogador a 86.000: o nosso sai 1 acima. Os outros, no piso.
    assert requests == [(COLOSSO, 100, FLOOR), (MATRIARCA, 100, FLOOR), (MINOTAURO, 100, FLOOR),
                        (OGRO, 100, 86_001)]  # fmt: skip
    assert plan.hold_gold == 0 and plan.key_bids[OGRO] == 86_001
    assert check(list(plan.actions)) == ["ok", "ok", "ok", "G7"]  # 3 por olhada


def test_spending_50_keys_asks_for_50_more() -> None:
    # Dono, 20/12: "teto de 400 chaves no total. se eu gastar 50. tu compra mais 50".
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 350}
    plan = materials.plan(snap(keys=keys))
    asked = [(a.def_id, a.quantity) for a in plan.actions if a.kind is Kind.REQUEST]
    assert asked == [(COLOSSO, 13), (MATRIARCA, 13), (MINOTAURO, 13), (OGRO, 11)]
    plan = materials.plan(snap(keys={**keys, OGRO: 400}))
    assert plan.actions == () and "chaves: 400 na bolsa + 0 pedidas de 400" in plan.notes
    # Falta pequena: vai inteira para a primeira chave, nunca em pedidos abaixo de 5.
    plan = materials.plan(snap(keys={**keys, OGRO: 394}))
    assert [(a.def_id, a.quantity) for a in plan.actions] == [(COLOSSO, 6)]
    plan = materials.plan(snap(keys={**keys, OGRO: 397}))
    assert plan.actions == () and plan.hold_gold == 3 * FLOOR


def test_a_small_budget_holds_the_gold_the_keys_still_need() -> None:
    plan = materials.plan(snap(gold_budget=1_000_000))
    assert kinds(plan) == [("pedir", COLOSSO, 11, FLOOR)]
    assert plan.hold_gold == 389 * FLOOR  # o câmbio não abre compra nova com esse ouro
    assert "chaves: sem ouro livre para mais pedidos agora" in plan.notes


def test_open_requests_and_unconfirmed_keys_count_toward_the_400() -> None:
    ours = (mine(5, OGRO, 86_001, 300, 3),)
    plan = materials.plan(snap(requests=ours, keys_unconfirmed=95))
    assert kinds(plan) == [("pedir", COLOSSO, 5, FLOOR)]
    assert materials.keys_total(snap(requests=ours, keys_unconfirmed=95)) == 395
    assert materials.plan(snap(requests=ours, keys_unconfirmed=100)).actions == ()
    # Só a chave com o id confirmado recebe pedido.
    plan = materials.plan(snap(key_names={OGRO: NAMES[OGRO]}, keys={OGRO: 0}))
    assert {a.def_id for a in plan.actions} == {OGRO}


def test_a_request_shrinks_when_bag_plus_requests_pass_400() -> None:
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 380}
    ours = (mine(5, MATRIARCA, FLOOR, 40, 3), mine(6, COLOSSO, FLOOR, 10, 3))
    plan = materials.plan(snap(keys=keys, requests=ours))
    # 30 a mais: o menor pedido que cobre os 30 (o de 40) sai e volta com 10.
    assert [(a.kind, a.ref, a.after, a.quantity) for a in plan.actions] == [
        (Kind.UNREQUEST, 5, None, 40), (Kind.REQUEST, None, 5, 10)]  # fmt: skip
    assert "chaves: 380 na bolsa + 50 pedidas passam de 400" in plan.notes
    plan = materials.plan(snap(keys=keys, requests=ours, requests_fresh=False))
    assert plan.actions == ()
    assert "chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora" in plan.notes


def test_requests_above_the_ceiling_leave_and_old_low_ones_go_up() -> None:
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 250}
    ours = (mine(5, OGRO, 95_000, 50, 3), mine(6, MATRIARCA, 80_000, 50, 2),
            mine(7, COLOSSO, 80_000, 50, 0.5))  # fmt: skip
    plan = materials.plan(snap(keys=keys, requests=ours))
    first = [(a.kind, a.ref, a.after, a.unit, a.reason) for a in plan.actions[:3]]
    assert first == [
        (Kind.UNREQUEST, 5, None, 95_000, "acima do teto (89.980)"),
        (Kind.UNREQUEST, 6, None, 80_000, "abaixo do preço de agora (85.500)"),
        (Kind.REQUEST, None, 6, FLOOR, "abaixo do preço de agora (85.500)"),
    ]
    # O de 30 min fica; os 50 do Ogro que saiu voltam como pedidos novos no preço de agora.
    assert 7 not in {a.ref for a in plan.actions}
    rest = [(a.def_id, a.quantity, a.unit, a.after) for a in plan.actions[3:]]
    assert rest == [(MINOTAURO, 25, FLOOR, None), (OGRO, 25, 86_001, 5)]


def test_the_bid_follows_rivals_to_the_ceiling_and_stays_below_the_cheapest_ask() -> None:
    p = materials.prices(snap())
    assert materials.key_bid(snap(key_bids={OGRO: 89_000}), p, OGRO) == 89_001
    assert materials.key_bid(snap(key_bids={OGRO: 120_000}), p, OGRO) == CEILING
    assert materials.key_bid(snap(key_bids={}), p, OGRO) == FLOOR
    listed = {OGRO: (KeyOffer(1, 84_000, 2, "x"),)}
    assert materials.key_bid(snap(key_offers=listed), p, OGRO) == 83_999


def test_keys_listed_below_the_ceiling_are_bought_cheapest_first() -> None:
    offers = {
        OGRO: (KeyOffer(901, 88_000, 30, "lanres"), KeyOffer(902, 95_000, 50, "caro")),
        MATRIARCA: (KeyOffer(903, 80_000, 10, "monarch"),),
    }
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 360}
    plan = materials.plan(snap(key_offers=offers, keys=keys))
    buys = [(a.ref, a.quantity, a.unit, a.seller) for a in plan.actions if a.kind is Kind.BUY]
    # Faltam 40: os 10 da Matriarca a 80k e os 30 do Ogro a 88k; o de 95k passa do teto.
    assert buys == [(903, 10, 80_000, "monarch"), (901, 30, 88_000, "lanres")]
    assert not [a for a in plan.actions if a.kind is Kind.REQUEST]  # a falta acabou nas compras


def test_a_cheaper_listing_takes_the_place_of_our_dearer_request() -> None:
    offers = {OGRO: (KeyOffer(901, 84_000, 30, "lanres"),)}
    ours = (mine(7, OGRO, 86_001, 400, 0.5),)  # o pedido já cobre os 400
    plan = materials.plan(snap(key_offers=offers, requests=ours))
    cancel, buy = plan.actions[:2]
    assert (cancel.kind, cancel.ref, cancel.reason) == (Kind.UNREQUEST, 7,
                                                        "anúncio a 84.000 na vitrine")  # fmt: skip
    assert (buy.kind, buy.ref, buy.quantity, buy.after) == (Kind.BUY, 901, 30, 7)
    # O resto volta como pedido novo, também depois do cancelamento. O anúncio comprado inteiro
    # não segura mais o preço do pedido.
    rest = next(a for a in plan.actions if a.kind is Kind.REQUEST and a.def_id == OGRO)
    assert (rest.after, rest.unit) == (7, 86_001)
    allowed, refused = materials.check(plan, snap(key_offers=offers, requests=ours))
    assert [a.kind for a in allowed][:2] == [Kind.UNREQUEST, Kind.BUY]
    assert {r.code for r in refused} <= {"G7"}  # o resto fica para a próxima olhada (3 por vez)
    # Anúncio maior que a falta: a compra cobre tudo e não sobra pedido.
    big = {OGRO: (KeyOffer(901, 84_000, 500, "lanres"),)}
    plan = materials.plan(snap(key_offers=big, requests=ours))
    assert [(a.kind, a.quantity) for a in plan.actions] == [(Kind.UNREQUEST, 400), (Kind.BUY, 400)]


def test_without_the_stone_vitrine_the_key_vitrine_or_history_no_key_is_asked() -> None:
    # Dono, 20/12: "olhe o 'menor preço' antes de comprar chave e/ou vender pedra".
    for kw in ({"offers": None}, {"history": History()}):
        plan = materials.plan(snap(**kw))  # type: ignore[arg-type]
        assert not [a for a in plan.actions if a.kind in (Kind.REQUEST, Kind.BUY)]
        assert "chaves esperam a cotação da Pedra" in plan.notes
    # Só a chave com a vitrine lida nesta olhada recebe pedido.
    plan = materials.plan(snap(key_seen=frozenset({OGRO})))
    assert [(a.def_id, a.quantity) for a in plan.actions] == [(OGRO, 100)]  # a parte dele
    assert plan.hold_gold == 300 * 86_001  # no preço do pedido mais barato de agora


# --- a trava ------------------------------------------------------------------------------------


def test_guard_on_stones() -> None:
    assert check([sell(70, 111_999)], stones=100) == ["ok"]
    assert check([sell(70, 104_999)], stones=100) == ["G4"]  # abaixo do piso do histórico
    assert check([sell(71, 111_999)], stones=100) == ["G4"]  # passaria da guarda
    assert check([sell(70, 111_999)], stones=100, history=History()) == ["G4"]  # sem piso
    assert check([sell(70, 111_999)], stones=100, listing_headroom=0) == ["G8"]
    in_diamonds = Action(Kind.SELL, STONE, "Pedra de Encantamento", 20, 120_000, "t",
                         currency=DIAMOND)  # fmt: skip
    assert check([in_diamonds], stones=100) == ["G6"]
    other = Action(Kind.SELL, "cinto-de-mago", "Cinto de Mago", 1, 1_000_000, "t")
    assert check([other], stones=100) == ["G6"]


def test_guard_on_keys() -> None:
    assert check([ask(OGRO, 50, 86_001)]) == ["ok"]
    assert check([ask(OGRO, 50, CEILING + 1)]) == ["G4"]  # acima do teto
    assert check([ask(OGRO, 401, 80_000)]) == ["G4"]  # passaria de 400
    assert check([ask(OGRO, 50, 86_001)], gold_budget=1_000_000) == ["G3"]
    assert check([ask("chave-rei-da-ruina", 50, 1_000)]) == ["G4"]  # não é chave de Pedra
    assert check([ask(OGRO, 50, 86_001)], keys=None) == ["G4"]  # sem a mochila
    assert check([ask(OGRO, 50, 86_001)], order_headroom=0) == ["G8"]
    assert check([ask(OGRO, 50, 86_001)], offers=None) == ["G4"]  # sem a vitrine da Pedra
    assert check([ask(OGRO, 50, 86_001, after=9)]) == ["G5"]  # repostagem sem o cancelamento
    assert check([ask(OGRO, 50, 86_001)], key_seen=frozenset()) == ["G6"]  # sem o menor preço
    listed = {OGRO: (KeyOffer(1, 86_001, 2, "x"),)}
    assert check([ask(OGRO, 50, 86_001)], key_offers=listed) == ["G4"]  # no preço do anúncio


def test_guard_cancels_only_what_the_robot_created_and_caps_the_look() -> None:
    robot = (mine(5, OGRO, 86_001, 100, 3),)
    cancel = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 100, 86_001, "t", ref=5)
    stranger = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 100, 86_001, "t", ref=6)
    assert check([cancel], requests=robot) == ["ok"]
    assert check([stranger], requests=robot) == ["G5"]
    # Cancelar e repostar mais alto devolve o ouro e a vaga do pedido antes de conferir: com 1M de
    # sobra, os 8,6M devolvidos pagam a repostagem de 8,8M; sem sobra, não pagam.
    pair = [cancel, ask(OGRO, 100, 88_000, after=5)]
    assert check(pair, requests=robot, gold_budget=1_000_000, order_headroom=0) == ["ok", "ok"]
    assert check(pair, requests=robot, gold_budget=0, order_headroom=0) == ["ok", "G3"]
    many = [ask(OGRO, 5, 80_000), ask(MATRIARCA, 5, 80_000), ask(COLOSSO, 5, 80_000),
            ask(MINOTAURO, 5, 80_000)]  # fmt: skip
    assert check(many) == ["ok", "ok", "ok", "G7"]


def test_guard_lets_a_request_pass_a_listing_bought_whole_in_the_same_look() -> None:
    offers = {OGRO: (KeyOffer(901, 84_000, 30, "lanres"),)}
    whole = Action(Kind.BUY, OGRO, NAMES[OGRO], 30, 84_000, "t", ref=901, seller="lanres")
    part = Action(Kind.BUY, OGRO, NAMES[OGRO], 10, 84_000, "t", ref=901, seller="lanres")
    assert check([whole, ask(OGRO, 50, 86_001)], key_offers=offers) == ["ok", "ok"]
    assert check([part, ask(OGRO, 50, 86_001)], key_offers=offers) == ["ok", "G4"]


def test_guard_on_buys() -> None:
    offers = {OGRO: (KeyOffer(901, 88_000, 30, "lanres"),)}

    def buy(ref: int, quantity: int, unit: int) -> Action:
        return Action(Kind.BUY, OGRO, NAMES[OGRO], quantity, unit, "t", ref=ref, seller="lanres")

    assert check([buy(901, 30, 88_000)], key_offers=offers) == ["ok"]
    assert check([buy(901, 31, 88_000)], key_offers=offers) == ["G6"]  # mais do que o anúncio tem
    assert check([buy(901, 30, 87_000)], key_offers=offers) == ["G6"]  # outro preço
    assert check([buy(999, 30, 88_000)], key_offers=offers) == ["G6"]  # anúncio que não existe
    assert check([buy(901, 30, 88_000)], key_offers=offers, gold_budget=1_000_000) == ["G3"]
    costly = {OGRO: (KeyOffer(902, 95_000, 30, "caro"),)}
    assert check([buy(902, 30, 95_000)], key_offers=costly) == ["G4"]  # acima do teto


def test_diamond_net_rounds_the_fee_up_per_listing() -> None:
    # A taxa de 10% arredonda para cima por anúncio (formulário lido em 04/12); o formulário em 💎
    # confere esse líquido (`ui.sell_item`).
    assert materials.diamond_net(10) == 9 and materials.diamond_net(7) == 6
    assert materials.diamond_net(1) == 0 and materials.diamond_net(11) == 9
    assert all(materials.diamond_net(n * 10) == n * 9 for n in range(1, 5001))
