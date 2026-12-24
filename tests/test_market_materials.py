"""Chaves e pedras (20/12; preço das chaves refeito em 24/12): 30% das pedras na bolsa, chaves até
400 com a vitrine primeiro, e a Pedra à venda perto do preço do dia."""

from __future__ import annotations

import random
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


# Pedra vendida a 100-120 mil (mediana 110.000: vai à venda de 99.000 a 132.000) e chaves a 90-100
# mil (mediana 95.000). Empate da chave: 1,167 x 110.000 = 128.370, então vale o teto de 100.000; o
# pedido sai a 90.000.
STONE_SALES = trades((100_000, 105_000, 110_000, 115_000, 120_000))
KEY_SALES = trades((90_000, 92_000, 95_000, 98_000, 100_000), hours_ago=2)
CEILING, BID = 100_000, 90_000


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


def ask(def_id: str, quantity: int, unit: int, *after: int) -> Action:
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
    assert (p.stone_ref, p.stone_day, p.stone_low) == (110_000, 110_000, 112_000)
    assert (p.stone_floor, p.stone_cap, p.stone_sell) == (99_000, 132_000, 111_999)
    assert (p.key_ref, p.key_ceiling, p.key_request) == (95_000, CEILING, BID)
    plan = materials.plan(snap())
    assert plan.stone_price == 111_999 and plan.key_ceiling == CEILING
    assert ("Pedra: vendas a 110.000 em 72 h e 110.000 no dia (venda de 99.000 a 132.000); menor "
            "anúncio 112.000") in plan.notes  # fmt: skip
    assert "chaves: vendas a 95.000, pedido a 90.000, na vitrine até 100.000" in plan.notes


def test_the_real_market_of_december_24_asks_what_the_owner_paid() -> None:
    # Dono, 24/12: "não estamos conseguindo pescar chave nenhum nesse valor ... manualmente eu
    # conseguia comprar chave a 90k cada". Com a Pedra a 89.000 em 72 h, 115.000 no dia e 131.000
    # no menor anúncio, o pedido saía a 72.802 e chave nenhuma sai na vitrine abaixo de 88.000.
    old = trades((85_000, 87_000, 89_000, 89_000, 89_000), quantity=900, hours_ago=50)
    day = trades((110_000, 115_000, 115_000, 115_000, 125_000), quantity=500, hours_ago=6)
    keys = trades((90_000, 99_800, 99_900, 114_000, 149_000), hours_ago=30)
    s = snap(history=History((*old, *day), keys), offers=(Offer(131_000, 10, "a"),))
    p = materials.prices(s)
    assert (p.stone_ref, p.stone_day, p.key_ref) == (89_000, 115_000, 99_900)
    assert (p.key_ceiling, p.key_request) == (100_000, 90_000)
    # Os 526 Colossos a 99.900 que ficaram 23 h na vitrine em 22-23/12.
    lot = {COLOSSO: (KeyOffer(1, 99_900, 526, "x"),)}
    buy = next(a for a in materials.plan(replace(s, key_offers=lot)).actions if a.kind is Kind.BUY)
    assert (buy.quantity, buy.unit) == (400, 99_900)


def test_a_dump_is_one_sale_and_does_not_pull_the_price() -> None:
    # 11/12: 98 chaves a 10.000 num pedido. Com o peso da quantidade, o despejo viraria a mediana.
    dump = (*KEY_SALES, Trade(10_000, 98, NOW - 30 * HOUR))
    assert materials.prices(snap(history=History(STONE_SALES, dump))).key_ref == 95_000
    # Pedra despejada a 30-36 mil (vista em 12/2026): fora da faixa, o preço não cai.
    stone = (*STONE_SALES, Trade(30_000, 40, NOW - HOUR), Trade(36_000, 20, NOW - HOUR))
    p = materials.prices(snap(history=History(stone, KEY_SALES)))
    assert (p.stone_ref, p.stone_day, p.stone_floor) == (110_000, 110_000, 99_000)


def test_few_recent_sales_use_the_week_and_none_give_no_price() -> None:
    recent = trades((200_000, 210_000), hours_ago=10)
    week = trades((100_000, 105_000, 110_000, 115_000), hours_ago=100)
    assert materials.recent((*recent, *week), NOW, 72) == (*recent, *week)
    assert materials.recent(recent, NOW, 72) == ()  # 2 vendas na semana: poucas
    old = trades((100_000,) * 5, hours_ago=8 * 24)
    assert materials.recent(old, NOW, 72) == ()
    p = materials.prices(snap(history=History()))
    assert p == materials.Prices(stone_low=112_000)


def test_a_falling_stone_takes_the_key_ceiling_down_to_the_break_even() -> None:
    # Dono, 20/12: "o valor da pedra ta oscilando bastante, podendo cair até 90k ou quem sabe até
    # menos". A do dia cai antes da de 72 h, e a menor das duas manda.
    week = trades((108_000, 109_000, 110_000, 111_000, 112_000), quantity=100, hours_ago=40)
    today = trades((78_000, 79_000, 80_000, 81_000, 82_000), hours_ago=2)
    p = materials.prices(snap(history=History((*week, *today), KEY_SALES),
                              offers=(Offer(80_000, 20, "a"),)))  # fmt: skip
    assert (p.stone_ref, p.stone_day) == (110_000, 80_000)
    assert p.key_ceiling == 93_360  # 1,167 x 80.000
    assert (p.key_request, p.stone_floor, p.stone_sell) == (BID, 72_000, 79_999)
    # Mais baixo ainda: o pedido também desce, 3% abaixo do empate.
    low = trades((68_000, 69_000, 70_000, 71_000, 72_000), hours_ago=2)
    p = materials.prices(snap(history=History((*week, *low), KEY_SALES),
                              offers=(Offer(70_000, 20, "a"),)))  # fmt: skip
    assert (p.key_ceiling, p.key_request) == (81_690, 79_239)
    crashed = trades((40_000, 41_000, 42_000, 43_000, 44_000))
    assert materials.prices(snap(history=History(crashed, KEY_SALES))).stone_floor == 50_000


def test_the_ceiling_never_passes_the_cheapest_stone_now_nor_the_owner_limit() -> None:
    # A Pedra caiu agora (todos os anúncios a 81.500) e as vendas ainda dizem 110.000: o robô não
    # paga 100.000 por uma chave cuja Pedra ele mesmo venderia a 81.499 (empate de 95.110).
    cheap = tuple(Offer(81_500, 10, f"v{n}") for n in range(3))
    assert materials.prices(snap(offers=cheap)).key_ceiling == 95_110
    # A Pedra a 190.000 (23/12): a conta daria 221.730, e o teto do dono segura.
    high = trades((185_000, 188_000, 190_000, 192_000, 195_000))
    p = materials.prices(snap(history=History(high, KEY_SALES), offers=(Offer(190_000, 9, "a"),)))
    assert (p.key_ceiling, p.key_request) == (materials.KEY_MAX, BID)
    # Chaves vendidas a 60.000: o pedido não passa do preço delas; a vitrine vai do mais barato.
    keys = trades((58_000, 59_000, 60_000, 61_000, 62_000))
    p = materials.prices(snap(history=History(STONE_SALES, keys)))
    assert (p.key_ref, p.key_ceiling, p.key_request) == (60_000, CEILING, 60_000)


def test_the_brain_only_lowers_the_ceiling_and_the_request() -> None:
    fall = {"history": History(trades((88_000, 89_000, 90_000, 91_000, 92_000)), KEY_SALES),
            "offers": (Offer(91_000, 20, "a"),)}  # fmt: skip
    assert materials.prices(snap(**fall)).key_ceiling == 100_000  # 1,167 x 90.000 = 105.030
    assert materials.prices(snap(ceiling_share=1.0, **fall)).key_ceiling == 90_000
    # Com a Pedra a 86.000, a fração 1,0 daria um teto de 86.000, que não compra chave nenhuma: ele
    # para em 90.000. Só o empate leva abaixo.
    low = {"offers": (Offer(86_000, 20, "a"),)}
    assert materials.prices(snap(ceiling_share=1.0, **low)).key_ceiling == BID
    low = {"offers": (Offer(75_000, 20, "a"),)}
    assert materials.prices(snap(ceiling_share=1.0, **low)).key_ceiling == 87_525
    assert materials.prices(snap(ceiling_share=1.5, **fall)).key_ceiling == 100_000
    assert materials.prices(snap(bid_share=0.9)).key_request == 81_000
    assert materials.prices(snap(bid_share=1.2)).key_request == BID


def test_the_day_price_with_few_sales_is_the_72_hour_one_not_the_week() -> None:
    # Keeper parado um dia: 3 vendas em 24 h. A mediana da semana (110.000) poria as pedras longe.
    week = trades((108_000, 109_000, 110_000, 111_000, 112_000), quantity=100, hours_ago=120)
    near = trades((84_000, 85_000, 85_000, 85_000, 86_000), hours_ago=40)
    few = trades((80_000, 80_000, 81_000), hours_ago=3)
    p = materials.prices(snap(history=History((*week, *near, *few), KEY_SALES),
                              offers=(Offer(82_000, 20, "a"),)))  # fmt: skip
    assert p.stone_day == p.stone_ref == 84_000 and p.stone_sell == 81_999


def test_key_ceiling() -> None:
    assert materials.key_ceiling(80_000) == 93_360  # o empate: 1,297 Pedra menos a taxa
    assert materials.key_ceiling(110_000) == materials.KEY_MAX == 100_000
    assert materials.key_ceiling(80_000, 1.0) == 80_000  # o cérebro só baixa a fração
    assert materials.key_ceiling(80_000, 2.0) == 93_360
    # O empate de verdade: 0,9 x as Pedras por chave.
    assert materials.KEY_CEILING_SHARE <= materials.STONES_PER_KEY * 0.9 + 0.0005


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


def test_stones_wait_below_the_day_band_without_history_or_the_vitrine() -> None:
    # Três anúncios de 1 pedra a 84.500 (isca): o robô não larga as pedras atrás deles.
    low = tuple(Offer(84_500, 1, f"isca{n}") for n in range(3))
    plan = materials.plan(snap(stones=100, offers=(*low, Offer(112_000, 50, "a"))))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert ("100 pedras na bolsa (0 à venda), 30 na guarda: venda espera (menor anúncio abaixo do "
            "piso de 99.000)") in plan.notes  # fmt: skip
    plan = materials.plan(snap(stones=100, offers=None))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert any(n.endswith("a vitrine da Pedra não voltou, a venda espera") for n in plan.notes)
    plan = materials.plan(snap(stones=100, history=History()))
    assert not [a for a in plan.actions if a.kind is Kind.SELL]
    assert any(n.endswith("venda espera (sem histórico de vendas para o piso)") for n in plan.notes)
    # Sem anúncio de outro jogador: o preço das vendas do dia.
    plan = materials.plan(snap(stones=100, offers=()))
    sold = next(a for a in plan.actions if a.kind is Kind.SELL)
    assert (sold.unit, sold.reason) == (110_000, "sem anúncio de outro jogador: preço das vendas "
                                                 "do dia; ficam 30 na guarda")  # fmt: skip


def test_an_absurd_listing_does_not_take_our_stones_with_it() -> None:
    # 23/12: o único anúncio era de 645.000 e o robô pôs 6 pedras a 644.999, presas por 2 dias.
    s = snap(stones=100, offers=(Offer(645_000, 3, "sonhador"),))
    sold = next(a for a in materials.plan(s).actions if a.kind is Kind.SELL)
    assert (sold.unit, sold.quantity) == (132_000, 70)  # 1,20 x 110.000
    assert sold.reason.startswith("menor anúncio a 645.000, longe das vendas do dia: no alto da")
    assert check([sell(70, 132_000)], stones=100) == ["ok"]
    assert check([sell(70, 132_001)], stones=100) == ["G4"]


def test_robot_stone_listings_stay_until_they_expire() -> None:
    # Dono, 20/12: "nao precisa reposcionar pedra, a gente esperar 1 dia vencer e a rotina cuida
    # de por de novo".
    listed = (mine(9, STONE, 130_000, 30, 20), mine(10, STONE, 1, 10, 20, currency=DIAMOND))
    plan = materials.plan(snap(stones=0, listings=listed))
    assert not [a for a in plan.actions if a.kind in (Kind.DELIST, Kind.SELL)]


# --- chaves até 400 -----------------------------------------------------------------------------


def test_requests_leave_gold_for_the_vitrine() -> None:
    plan = materials.plan(snap())
    requests = [(a.def_id, a.quantity, a.unit) for a in plan.actions if a.kind is Kind.REQUEST]
    # O pedido de outro jogador a 86.000 no Ogro não muda o nosso preço.
    assert requests == [(COLOSSO, 50, BID), (MATRIARCA, 50, BID), (MINOTAURO, 50, BID),
                        (OGRO, 50, BID)]  # fmt: skip
    # O ouro das outras 200 fica guardado, no preço máximo da vitrine.
    assert plan.hold_gold == 200 * CEILING and plan.key_bids[OGRO] == BID
    assert check(list(plan.actions)) == ["ok"] * 4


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
    assert plan.actions == () and plan.hold_gold == 3 * CEILING


def test_a_small_budget_holds_the_gold_the_keys_still_need() -> None:
    plan = materials.plan(snap(gold_budget=1_000_000))
    assert kinds(plan) == [("pedir", COLOSSO, 11, BID)]
    assert plan.hold_gold == 389 * CEILING  # o câmbio não abre compra nova com esse ouro
    assert "chaves: sem ouro livre para mais pedidos agora" in plan.notes


def test_open_requests_and_unconfirmed_keys_count_toward_the_400() -> None:
    ours = (mine(5, OGRO, BID, 300, 3),)
    plan = materials.plan(snap(requests=ours, keys_unconfirmed=95))
    assert kinds(plan) == [("pedir", COLOSSO, 5, BID)]
    assert materials.keys_total(snap(requests=ours, keys_unconfirmed=95)) == 395
    assert materials.plan(snap(requests=ours, keys_unconfirmed=100)).actions == ()
    # Só a chave com o id confirmado recebe pedido.
    plan = materials.plan(snap(key_names={OGRO: NAMES[OGRO]}, keys={OGRO: 0}))
    assert {a.def_id for a in plan.actions} == {OGRO}


def test_a_request_shrinks_when_bag_plus_requests_pass_400() -> None:
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 380}
    ours = (mine(5, MATRIARCA, BID, 40, 3), mine(6, COLOSSO, BID, 10, 3))
    plan = materials.plan(snap(keys=keys, requests=ours))
    # 30 a mais: o menor pedido que cobre os 30 (o de 40) sai e volta com 10.
    assert [(a.kind, a.ref, a.after, a.quantity) for a in plan.actions] == [
        (Kind.UNREQUEST, 5, (), 40), (Kind.REQUEST, None, (5,), 10)]  # fmt: skip
    assert "chaves: 380 na bolsa + 50 pedidas passam de 400" in plan.notes
    plan = materials.plan(snap(keys=keys, requests=ours, requests_fresh=False))
    assert plan.actions == ()
    assert "chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora" in plan.notes


def test_requests_above_the_ceiling_leave_and_old_low_ones_go_up() -> None:
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 250}
    ours = (mine(5, OGRO, 101_000, 50, 3), mine(6, MATRIARCA, 80_000, 50, 2),
            mine(7, COLOSSO, 80_000, 50, 0.5))  # fmt: skip
    plan = materials.plan(snap(keys=keys, requests=ours))
    first = [(a.kind, a.ref, a.after, a.unit, a.reason) for a in plan.actions[:3]]
    assert first == [
        (Kind.UNREQUEST, 5, (), 101_000, "acima do teto (100.000)"),
        (Kind.UNREQUEST, 6, (), 80_000, "abaixo do preço de agora (90.000)"),
        (Kind.REQUEST, None, (6,), BID, "abaixo do preço de agora (90.000)"),
    ]
    # O de 30 min fica; os 50 do Ogro que saiu voltam como pedidos novos no preço de agora.
    assert 7 not in {a.ref for a in plan.actions}
    rest = [(a.def_id, a.quantity, a.unit, a.after) for a in plan.actions[3:]]
    assert rest == [(MINOTAURO, 25, BID, ()), (OGRO, 25, BID, (5,))]


def test_the_four_requests_of_december_24_move_to_the_new_price_in_two_looks() -> None:
    # Produção, 24/12 14:02: 400 chaves em 4 pedidos a 72.802, com 29,1 mi presos neles.
    ours = tuple(mine(n, d, 72_802, 100, 2) for n, d in enumerate(NAMES, 1))
    s = snap(requests=ours, gold_budget=3_322_235)
    plan = materials.plan(s)
    assert len(plan.actions) == materials.MAX_ACTIONS  # três pares, cada um com o seu
    assert [a.after for a in plan.actions] == [(), (1,), (), (2,), (), (3,)]
    assert {(a.quantity, a.unit) for a in plan.actions if a.kind is Kind.REQUEST} == {(50, BID)}
    allowed, refused = materials.check(plan, s)
    assert len(allowed) == 6 and not refused
    # O que os pedidos menores deixam descoberto fica guardado para a vitrine.
    assert plan.hold_gold == 150 * CEILING


def test_a_sliding_stone_does_not_cancel_the_requests_every_look() -> None:
    # Com o teto abaixo de 90.000, o pedido colado nele saía a cada queda de alguns ouros.
    s = snap(offers=(Offer(75_000, 9, "a"),))
    bid = materials.prices(s).key_request
    assert bid == 84_899  # 3% abaixo de 87.525
    ours = tuple(mine(n, d, bid, 50, 0.2) for n, d in enumerate(NAMES, 1))
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 200}
    for price in range(75_000, 72_800, -100):
        s = snap(offers=(Offer(price, 9, "a"),), requests=ours, keys=keys)
        assert materials.plan(s).actions == (), price


def test_a_small_request_grows_when_the_gold_comes() -> None:
    # O ouro chega aos poucos: um pedido de 5 chaves por tipo não pode segurar o lugar do de 50.
    small = tuple(mine(n, d, BID, 5, 2) for n, d in enumerate(NAMES, 1))
    s = snap(requests=small, gold_budget=40_000_000)
    plan = materials.plan(s)
    assert [(a.kind, a.quantity, a.after) for a in plan.actions] == [
        (Kind.UNREQUEST, 5, ()), (Kind.REQUEST, 50, (1,)),
        (Kind.UNREQUEST, 5, ()), (Kind.REQUEST, 50, (2,)),
        (Kind.UNREQUEST, 5, ()), (Kind.REQUEST, 50, (3,))]  # fmt: skip
    assert plan.actions[0].reason == "cabem 50 chaves" and not materials.check(plan, s)[1]
    # Menos de 20 a mais, com menos de 1 h, ou sem a leitura dos meus pedidos: fica como está.
    nearly = tuple(mine(n, d, BID, 35, 2) for n, d in enumerate(NAMES, 1))
    fresh = tuple(mine(n, d, BID, 5, 0.5) for n, d in enumerate(NAMES, 1))
    for kw in ({"requests": nearly}, {"requests": fresh},
               {"requests": small, "requests_fresh": False}):  # fmt: skip
        assert materials.plan(snap(**kw)).actions == ()  # type: ignore[arg-type]


def test_the_bid_ignores_rivals_and_stays_below_the_cheapest_ask() -> None:
    # Cobrir por 1 deixaria um pedido de 5 chaves nos levar ao teto, para depois vender a nós.
    p = materials.prices(snap())
    for rival in (89_000, 99_000, 120_000):
        assert materials.key_bid(snap(key_bids={OGRO: rival}), p, OGRO) == BID
    listed = {OGRO: (KeyOffer(1, 84_000, 2, "x"),)}
    assert materials.key_bid(snap(key_offers=listed), p, OGRO) == 83_999


def test_keys_listed_below_the_ceiling_are_bought_cheapest_first() -> None:
    offers = {
        OGRO: (KeyOffer(901, 99_900, 30, "lanres"), KeyOffer(902, 100_001, 50, "caro")),
        MATRIARCA: (KeyOffer(903, 88_000, 10, "monarch"), KeyOffer(904, 60_000, 2, "miúdo")),
    }
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 360}
    plan = materials.plan(snap(key_offers=offers, keys=keys))
    buys = [(a.ref, a.quantity, a.unit, a.seller) for a in plan.actions if a.kind is Kind.BUY]
    # Faltam 40: os 10 da Matriarca e os 30 do Ogro; o de 100.001 passa do teto. O de 2 chaves,
    # mesmo mais barato, fica por último (não gasta ação da olhada) e já não falta nada.
    assert buys == [(903, 10, 88_000, "monarch"), (901, 30, 99_900, "lanres")]
    assert not [a for a in plan.actions if a.kind is Kind.REQUEST]  # a falta acabou nas compras


def test_a_listing_takes_the_place_of_our_requests() -> None:
    # Com as 400 cobertas por pedidos, o anúncio dentro do teto era ignorado (até 24/12).
    ours = tuple(mine(n, d, BID, 50, n) for n, d in enumerate(NAMES, 1))
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 200}
    s = snap(keys=keys, requests=ours, gold_budget=1_000_000,
             key_offers={COLOSSO: (KeyOffer(901, 93_000, 120, "lanres"),)})  # fmt: skip
    plan = materials.plan(s)
    # Três pedidos saem (os mais novos primeiro): vaga para 150 e ouro para as 120.
    assert [(a.kind, a.ref, a.quantity) for a in plan.actions[:4]] == [
        (Kind.UNREQUEST, 1, 50), (Kind.UNREQUEST, 2, 50), (Kind.UNREQUEST, 3, 50),
        (Kind.BUY, 901, 120)]  # fmt: skip
    assert plan.actions[3].after == (1, 2, 3)
    allowed, refused = materials.check(plan, s)
    assert allowed == list(plan.actions) and not refused
    # Sem os três cancelamentos, a compra não vale.
    assert check([plan.actions[0], plan.actions[3]], keys=keys, requests=ours,
                 key_offers=s.key_offers) == ["ok", "G5"]  # fmt: skip


def test_a_few_dearer_keys_do_not_cost_us_a_request() -> None:
    # Anúncio de 4 chaves a 93.000 não vale um pedido de 50 a 90.000; mais barato que ele, vale.
    ours = (mine(7, OGRO, BID, 50, 3),)
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 350}
    dear = {COLOSSO: (KeyOffer(901, 93_000, 4, "x"),)}
    assert materials.plan(snap(keys=keys, requests=ours, key_offers=dear)).actions == ()
    cheap = {OGRO: (KeyOffer(901, 84_000, 30, "lanres"),)}
    s = snap(keys=keys, requests=ours, key_offers=cheap)
    plan = materials.plan(s)
    assert [(a.kind, a.quantity, a.unit, a.after) for a in plan.actions] == [
        (Kind.UNREQUEST, 50, BID, ()), (Kind.BUY, 30, 84_000, (7,)),
        # O resto volta em pedido; o do Ogro depois do cancelamento, e o anúncio comprado inteiro
        # não segura mais o preço dele.
        (Kind.REQUEST, 5, BID, ()), (Kind.REQUEST, 5, BID, ()), (Kind.REQUEST, 5, BID, ()),
        (Kind.REQUEST, 5, BID, (7,)),
    ]  # fmt: skip
    assert not materials.check(plan, s)[1]
    # Um que já falta 180: não se troca um pedido inteiro para levar mais 1 chave.
    more = {COLOSSO: (KeyOffer(901, 93_000, 181, "x"),)}
    plan = materials.plan(snap(keys={**keys, OGRO: 170}, requests=ours, key_offers=more))
    assert (plan.actions[0].kind, plan.actions[0].quantity) == (Kind.BUY, 180)


def test_a_swap_takes_out_only_the_requests_it_needs() -> None:
    # Sem ouro e com as 400 cobertas: só o pedido de 50 já paga os 40; os pequenos ficam.
    ours = (mine(1, OGRO, BID, 50, 9), mine(2, MATRIARCA, BID, 4, 3), mine(3, MINOTAURO, BID, 3, 2),
            mine(4, COLOSSO, BID, 2, 1))  # fmt: skip
    kw = {"keys": {**dict.fromkeys(NAMES, 0), OGRO: 341}, "requests": ours, "gold_budget": 0,
          "key_offers": {OGRO: (KeyOffer(901, 89_000, 40, "x"),)}}  # fmt: skip
    plan = materials.plan(snap(**kw))
    assert [(a.kind, a.ref, a.quantity, a.after) for a in plan.actions[:2]] == [
        (Kind.UNREQUEST, 1, 50, ()), (Kind.BUY, 901, 40, (1,))]  # fmt: skip
    # O pedido que a tela recusou cancelar há pouco não entra: saem os outros, e leva-se menos.
    plan = materials.plan(snap(**{**kw, "stuck": frozenset({1})}))
    assert 1 not in {a.ref for a in plan.actions}
    # Sem ler os meus pedidos, o que falta de cada um pode já ter chegado: nada sai.
    plan = materials.plan(snap(**{**kw, "requests_fresh": False}))
    assert plan.actions == ()


def test_a_request_the_screen_refuses_to_cancel_does_not_count_as_gone() -> None:
    # Teto de 87.525 e um pedido nosso a 90.000 que a tela não cancela: tenta de novo, mas a compra
    # é do tamanho que cabe com ele ainda lá (50 chaves, 4,3 mi), não do dobro.
    ours = (mine(1, OGRO, BID, 50, 3),)
    s = snap(offers=(Offer(75_000, 9, "a"),), requests=ours, stuck=frozenset({1}),
             keys={**dict.fromkeys(NAMES, 0), COLOSSO: 300}, gold_budget=6_000_000,
             key_offers={MATRIARCA: (KeyOffer(901, 86_000, 200, "x"),)})  # fmt: skip
    plan = materials.plan(s)
    assert [(a.kind, a.quantity) for a in plan.actions[:2]] == [
        (Kind.UNREQUEST, 50), (Kind.BUY, 50)]  # fmt: skip
    # Acima das 400, encolhe outro pedido.
    ours = (mine(1, OGRO, BID, 50, 3), mine(2, MATRIARCA, BID, 50, 3))
    s = snap(keys={**dict.fromkeys(NAMES, 0), COLOSSO: 320}, requests=ours, stuck=frozenset({1}))
    assert [a.ref for a in materials.plan(s).actions if a.kind is Kind.UNREQUEST] == [2]


def test_a_bait_listing_does_not_drag_the_request_that_shrinks() -> None:
    # 360 na bolsa e um pedido de 50: ele encolhe. Uma chave anunciada a 10.000 o levaria a 9.999.
    ours = (mine(5, OGRO, BID, 50, 3),)
    bait = {OGRO: (KeyOffer(901, 10_000, 1, "isca"),)}
    keys = {**dict.fromkeys(NAMES, 0), OGRO: 360}
    plan = materials.plan(snap(keys=keys, requests=ours, key_offers=bait))
    assert [(a.kind, a.quantity) for a in plan.actions] == [(Kind.UNREQUEST, 50)]
    # Na olhada seguinte: compra a chave barata e pede o resto no preço certo.
    plan = materials.plan(snap(keys=keys, key_offers=bait))
    assert {(a.kind, a.unit) for a in plan.actions} == {(Kind.REQUEST, BID), (Kind.BUY, 10_000)}
    assert sum(a.quantity for a in plan.actions) == 40


def test_random_markets_never_break_the_rules() -> None:
    rng = random.Random(24_12)
    for n in range(4_000):
        stone = rng.randrange(55_000, 200_000)
        sold = trades(tuple(int(stone * rng.uniform(0.9, 1.1)) for _ in range(6)))
        week = trades(tuple(rng.randrange(60_000, 200_000) for _ in range(6)), hours_ago=50)
        offers = {d: tuple(KeyOffer(rng.randrange(10**9), rng.randrange(60_000, 130_000),
                                    rng.choice((1, 4, 19, 60, 500)), "x")
                           for _ in range(rng.randrange(3))) for d in NAMES}  # fmt: skip
        asked = tuple(mine(i, d, rng.choice((72_802, 85_000, BID, 104_000)),
                           rng.choice((2, 30, 50, 100)), rng.choice((0.2, 5)))
                      for i, d in enumerate(NAMES, 1) if rng.random() < 0.7)  # fmt: skip
        s = snap(history=History((*sold, *week), KEY_SALES), key_offers=offers, requests=asked,
                 keys={d: rng.randrange(120) for d in NAMES}, stones=rng.choice((0, 100)),
                 offers=(Offer(int(stone * rng.uniform(0.85, 1.2)), 9, "a"),),
                 gold_budget=rng.choice((0, 800_000, 7_000_000, 60_000_000)))  # fmt: skip
        p, plan = materials.prices(s), materials.plan(s)
        allowed, refused = materials.check(plan, s)
        assert not refused and len(allowed) <= 6, n
        assert p.key_ceiling is not None and p.stone_low is not None
        gold, total, out = s.gold_budget, materials.keys_total(s) or 0, set()
        for a in allowed:
            assert out.issuperset(a.after), n
            if a.kind is Kind.UNREQUEST:
                out.add(a.ref)
                gold, total = gold + a.gold, total - a.quantity
            elif a.kind is not Kind.SELL:
                gold, total = gold - a.gold, total + a.quantity
                assert gold >= 0 and (total <= 400 or a.quantity == 0), n
                # Nunca acima do dono nem do empate pela Pedra mais barata de agora.
                assert a.unit <= min(100_000, p.stone_low * 1.167), n
                assert a.kind is Kind.BUY or (a.unit <= BID and a.quantity <= 50), n


def test_a_look_never_cancels_without_room_for_what_comes_next() -> None:
    # Seis ações por olhada: pares inteiros, com a venda da Pedra e as compras no meio.
    ours = tuple(mine(n, d, 72_802, 100, 2) for n, d in enumerate(NAMES, 1))
    offers = {OGRO: (KeyOffer(901, 95_000, 40, "a"),), COLOSSO: (KeyOffer(902, 96_000, 40, "b"),)}
    for stones in (0, 100):
        s = snap(stones=stones, requests=ours, key_offers=offers)
        plan = materials.plan(s)
        allowed, refused = materials.check(plan, s)
        assert len(plan.actions) <= materials.MAX_ACTIONS and not refused
        needed = {r for a in allowed for r in a.after}
        assert {a.ref for a in allowed if a.kind is Kind.UNREQUEST} == needed


def test_without_the_stone_vitrine_the_key_vitrine_or_history_no_key_is_asked() -> None:
    # Dono, 20/12: "olhe o 'menor preço' antes de comprar chave e/ou vender pedra".
    for kw in ({"offers": None}, {"history": History()}):
        plan = materials.plan(snap(**kw))  # type: ignore[arg-type]
        assert not [a for a in plan.actions if a.kind in (Kind.REQUEST, Kind.BUY)]
        assert "chaves esperam a cotação da Pedra" in plan.notes
    # Só a chave com a vitrine lida nesta olhada recebe pedido.
    plan = materials.plan(snap(key_seen=frozenset({OGRO})))
    assert [(a.def_id, a.quantity) for a in plan.actions] == [(OGRO, 50)]
    assert plan.hold_gold == 350 * CEILING


# --- a trava ------------------------------------------------------------------------------------


def test_guard_on_stones() -> None:
    assert check([sell(70, 111_999)], stones=100) == ["ok"]
    assert check([sell(70, 98_999)], stones=100) == ["G4"]  # abaixo da faixa do dia
    assert check([sell(71, 111_999)], stones=100) == ["G4"]  # passaria da guarda
    assert check([sell(70, 111_999)], stones=100, history=History()) == ["G4"]  # sem piso
    assert check([sell(70, 111_999)], stones=100, listing_headroom=0) == ["G8"]
    in_diamonds = Action(Kind.SELL, STONE, "Pedra de Encantamento", 20, 120_000, "t",
                         currency=DIAMOND)  # fmt: skip
    assert check([in_diamonds], stones=100) == ["G6"]
    other = Action(Kind.SELL, "cinto-de-mago", "Cinto de Mago", 1, 1_000_000, "t")
    assert check([other], stones=100) == ["G6"]


def test_guard_on_keys() -> None:
    assert check([ask(OGRO, 50, BID)]) == ["ok"]
    assert check([ask(OGRO, 50, BID + 1)]) == ["G4"]  # pedido não passa de 90.000
    assert check([ask(OGRO, 51, 80_000)]) == ["G4"]  # nem de 50 chaves
    full = {**dict.fromkeys(NAMES, 0), OGRO: 351}
    assert check([ask(OGRO, 50, 80_000)], keys=full) == ["G4"]  # passaria de 400
    assert check([ask(OGRO, 50, 86_001)], gold_budget=1_000_000) == ["G3"]
    assert check([ask("chave-rei-da-ruina", 50, 1_000)]) == ["G4"]  # não é chave de Pedra
    assert check([ask(OGRO, 50, 86_001)], keys=None) == ["G4"]  # sem a mochila
    assert check([ask(OGRO, 50, 86_001)], order_headroom=0) == ["G8"]
    assert check([ask(OGRO, 50, 86_001)], offers=None) == ["G4"]  # sem a vitrine da Pedra
    assert check([ask(OGRO, 50, 86_001, 9)]) == ["G5"]  # repostagem sem o cancelamento
    assert check([ask(OGRO, 50, 86_001)], key_seen=frozenset()) == ["G6"]  # sem o menor preço
    listed = {OGRO: (KeyOffer(1, 86_001, 2, "x"),)}
    assert check([ask(OGRO, 50, 86_001)], key_offers=listed) == ["G4"]  # no preço do anúncio


def test_guard_cancels_only_what_the_robot_created_and_caps_the_look() -> None:
    robot = (mine(5, OGRO, 86_001, 50, 3),)
    cancel = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 50, 86_001, "t", ref=5)
    stranger = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 50, 86_001, "t", ref=6)
    assert check([cancel], requests=robot) == ["ok"]
    assert check([stranger], requests=robot) == ["G5"]
    # Cancelar e repostar mais alto devolve o ouro e a vaga do pedido antes de conferir: com 1M de
    # sobra, os 4,3M devolvidos pagam a repostagem de 4,4M; sem sobra, não pagam.
    pair = [cancel, ask(OGRO, 50, 88_000, 5)]
    assert check(pair, requests=robot, gold_budget=1_000_000, order_headroom=0) == ["ok", "ok"]
    assert check(pair, requests=robot, gold_budget=0, order_headroom=0) == ["ok", "G3"]
    many = [ask(OGRO, 5, 80_000) for _ in range(7)]
    assert check(many) == ["ok"] * 6 + ["G7"]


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
    costly = {OGRO: (KeyOffer(902, 100_001, 30, "caro"),)}
    assert check([buy(902, 30, 100_001)], key_offers=costly) == ["G4"]  # acima do teto
    # Com a Pedra a 80.000 o empate é 93.360: a 95.000 a trava recusa, mesmo abaixo de 100.000.
    loss = {OGRO: (KeyOffer(903, 95_000, 30, "x"),)}
    assert check([buy(903, 30, 95_000)], key_offers=loss) == ["ok"]
    assert check([buy(903, 30, 95_000)], key_offers=loss, offers=(Offer(80_000, 9, "a"),)) == ["G4"]


def test_diamond_net_rounds_the_fee_up_per_listing() -> None:
    # A taxa de 10% arredonda para cima por anúncio (formulário lido em 04/12); o formulário em 💎
    # confere esse líquido (`ui.sell_item`).
    assert materials.diamond_net(10) == 9 and materials.diamond_net(7) == 6
    assert materials.diamond_net(1) == 0 and materials.diamond_net(11) == 9
    assert all(materials.diamond_net(n * 10) == n * 9 for n in range(1, 5001))
