"""Materiais (30/11): Pedra à venda no preço do momento e chaves até 200 com o ouro que sobra."""

from __future__ import annotations

from dataclasses import replace

from app.market import materials
from app.market.materials import Action, Kind, Mine, Offer, Plan, Snapshot
from app.market.model import DIAMOND, GOLD

NOW = 1_800_000_000.0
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


def snap(**kw: object) -> Snapshot:
    base = Snapshot(
        now=NOW,
        gold_budget=50_000_000,
        stones=0,
        keys=dict.fromkeys(NAMES, 0),
        key_names=NAMES,
        offers=(Offer(255_000, 212, "leozinho"), Offer(270_000, 30, "x")),
        key_bids={OGRO: 175_000, MINOTAURO: 225_000},
        listing_headroom=10,
        order_headroom=20,
        free_diamonds=50,
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def mine(
    ref: int, def_id: str, unit: int, quantity: int, hours_ago: float, currency: str = GOLD
) -> Mine:
    return Mine(ref, def_id, NAMES.get(def_id, "Pedra de Encantamento"), unit, quantity,
                int((NOW - hours_ago * 3600) * 1000), currency)  # fmt: skip


def kinds(plan: Plan) -> list[tuple[str, str, int, int]]:
    return [(a.kind.value, a.def_id, a.quantity, a.unit) for a in plan.actions]


def test_stone_price_is_one_below_the_cheapest_other_listing_with_a_floor() -> None:
    assert materials.stone_price((Offer(255_000, 212, "a"), Offer(250_000, 1, "b"))) == 249_999
    assert materials.stone_price((Offer(120_000, 5, "troll"),)) == materials.STONE_FLOOR
    assert materials.stone_price(()) is None
    assert materials.stone_price(None) is None


def test_an_isolated_cheap_stone_listing_does_not_set_the_price() -> None:
    # 30/11: um anúncio barato isolado (mesmo de 1 pedra, ou dois iguais) puxaria a bolsa inteira.
    bait = (Offer(160_000, 1, "isca"), Offer(160_000, 1, "isca"), Offer(250_000, 9, "a"),
            Offer(252_000, 4, "b"), Offer(255_000, 30, "c"))  # fmt: skip
    assert materials.stone_price(bait) == 249_999
    assert materials.stone_price((Offer(180_000, 1, "x"), Offer(250_000, 3, "a"))) == 249_999
    # Mercado caindo de verdade (todos perto): o mais barato vale.
    falling = (Offer(238_000, 5, "a"), Offer(240_000, 5, "b"), Offer(246_000, 5, "c"))
    assert materials.stone_price(falling) == 237_999


def test_key_ceiling() -> None:
    assert materials.key_ceiling(254_999) == 208_589  # 0,9 / 1,1 da Pedra
    assert materials.key_ceiling(254_999, 0.6) == 152_999  # o cérebro só baixa a fração
    assert materials.key_ceiling(254_999, 0.95) == 208_589


def test_stones_in_the_bag_go_to_the_vitrine_at_one_diamond_in_lots_of_ten() -> None:
    # Dono, 04/12: "vamos sempre vender a 1 diamante cada". A taxa de 10% em 💎 arredonda para
    # cima por anúncio (formulário lido em 04/12: 7 pedras rendem 6💎, 1 rende 0💎): vão 20, as 5
    # que sobram esperam juntar 10.
    plan = materials.plan(snap(stones=25, keys=None))
    sell = plan.actions[0]
    assert (sell.kind, sell.def_id, sell.quantity, sell.unit, sell.currency) == (
        Kind.SELL, "pedra-encantamento", 20, 1, DIAMOND)  # fmt: skip
    assert sell.reason == "vender 20 pedras a 1💎 (rende 18💎)" and sell.gold == 0
    assert (
        "5 pedras ficam na bolsa até juntar 10 (a taxa em 💎 arredonda para cima: 5 "
        "renderiam 4💎)" in plan.notes
    )
    assert "sem a mochila: não sei quantas chaves há" in plan.notes
    few = materials.plan(snap(stones=7, keys=None))
    assert not [a for a in few.actions if a.kind is Kind.SELL]
    no_room = materials.plan(snap(stones=25, keys=None, listing_headroom=0))
    assert not [a for a in no_room.actions if a.kind is Kind.SELL]
    assert "25 pedras na bolsa e nenhuma vaga de anúncio" in no_room.notes
    # O preço em 💎 não depende da vitrine: sem a busca, a Pedra vai assim mesmo (as chaves não).
    no_search = materials.plan(snap(stones=30, offers=None))
    assert kinds(no_search) == [("anunciar", "pedra-encantamento", 30, 1)]
    assert materials.diamond_net(10) == 9 and materials.diamond_net(7) == 6
    assert materials.diamond_net(1) == 0 and materials.diamond_net(30) == 27
    # Conta inteira (revisão de 04/12): o lote de 10 paga 10% exatos em qualquer tamanho, e
    # fora dele a taxa sobe para o inteiro de cima.
    assert all(materials.diamond_net(n * 10) == n * 9 for n in range(1, 5001))
    assert materials.diamond_net(11) == 9 and materials.diamond_net(19) == 17


def test_stones_wait_for_a_free_diamond_for_the_listing_deposit() -> None:
    # O anúncio em 💎 prende 1💎 de garantia: com a carteira sem cristal livre (tudo à venda no
    # câmbio) o jogo recusaria, e uma janela de erro pararia o mercado. A Pedra espera.
    broke = materials.plan(snap(stones=25, keys=None, free_diamonds=0))
    assert not [a for a in broke.actions if a.kind is Kind.SELL]
    assert "20 pedras esperam 1💎 livre na carteira (garantia do anúncio)" in broke.notes
    one = materials.plan(snap(stones=25, keys=None, free_diamonds=1))
    assert kinds(one)[0] == ("anunciar", "pedra-encantamento", 20, 1)
    # Sem saber da carteira (o padrão do instantâneo), não vai.
    assert materials.Snapshot(now=NOW, gold_budget=0, stones=20, keys=None, key_names={},
                              offers=None, listing_headroom=5).free_diamonds == 0  # fmt: skip


def test_robot_stone_listing_in_gold_leaves_the_vitrine_one_per_look() -> None:
    listings = (mine(7, "pedra-encantamento", 258_496, 20, 1), mine(8, "pedra-encantamento",
                297_999, 1, 30), mine(9, "pedra-encantamento", 1, 10, 50, DIAMOND))  # fmt: skip
    plan = materials.plan(snap(listings=listings))
    delist = [a for a in plan.actions if a.kind is Kind.DELIST]
    # O mais antigo em ouro sai (as pedras voltam pelo correio e vão a 1💎); o em 💎 fica.
    assert [(a.ref, a.reason) for a in delist] == [(8, "a 297.999 em ouro; Pedra agora só a 1💎")]
    only_diamond = materials.plan(snap(listings=listings[2:]))
    assert not [a for a in only_diamond.actions if a.kind is Kind.DELIST]


def test_keys_split_the_deficit_all_at_the_ceiling_within_the_spare_gold() -> None:
    # Dono, 01/12: "nossa busca por chave segue o valor de lucro, não o valor das chaves" e "nosso
    # piso de compra de chave é igual pras 4 chaves": todas no teto, sem pesca nem 1 acima do rival
    # (o rival do Ogro a 175.000 e o do Minotauro a 225.000 não mudam nada).
    plan = materials.plan(snap(keys={OGRO: 20, MATRIARCA: 0, MINOTAURO: 0, COLOSSO: 0}))
    asked = [(a.def_id, a.quantity, a.unit) for a in plan.actions if a.kind is Kind.REQUEST]
    # Faltam 180: 45 para cada, da chave que temos menos para a que temos mais.
    assert asked == [
        (COLOSSO, 45, 208_589),
        (MATRIARCA, 45, 208_589),
        (MINOTAURO, 45, 208_589),
        (OGRO, 45, 208_589),
    ]
    tight = materials.plan(snap(gold_budget=10_000_000))
    sizes = [(a.def_id, a.quantity) for a in tight.actions if a.kind is Kind.REQUEST]
    assert sizes == [(COLOSSO, 47)]  # 47 x 208.589 = 9,8M: acabou o ouro de sobra
    assert "chaves: sem ouro sobrando para mais pedidos" in tight.notes
    broke = materials.plan(snap(gold_budget=0))
    assert not broke.actions


def test_open_requests_count_toward_the_200_and_only_confirmed_keys_are_bought() -> None:
    open_requests = (mine(1, OGRO, 175_001, 150, 0.5), mine(2, MATRIARCA, 146_012, 50, 0.5))
    covered = materials.plan(snap(requests=open_requests))
    assert not [a for a in covered.actions if a.kind is Kind.REQUEST]
    unconfirmed = materials.plan(snap(key_names={OGRO: NAMES[OGRO]}))
    assert {a.def_id for a in unconfirmed.actions} == {OGRO}


def test_keys_in_the_bag_without_a_confirmed_id_count_toward_the_200() -> None:
    # Dono, 03/12: "pedidos de chaves de no máximo 200 chaves, contando o que já tem em estoque".
    # Só o Ogro com o id confirmado (a busca das outras falhou depois de um reinício) e 150 chaves
    # das outras na bolsa: a bolsa delas valia 0 e o robô pedia 180 de Ogro (350 no total).
    only_ogro = {"key_names": {OGRO: NAMES[OGRO]}, "keys": {OGRO: 20}, "keys_unconfirmed": 150}
    assert kinds(materials.plan(snap(**only_ogro))) == [("pedir", OGRO, 30, 208_589)]
    assert check([ask(OGRO, 30, 208_589)], **only_ogro) == ["ok"]
    assert check([ask(OGRO, 31, 208_589)], **only_ogro) == ["G4"]
    assert materials.keys_total(snap(requests=(mine(1, OGRO, 208_589, 30, 1),), **only_ogro)) == 200
    assert materials.keys_total(snap(keys=None, keys_unconfirmed=150)) is None  # sem a mochila


def test_a_request_shrinks_when_bag_plus_requests_pass_200() -> None:
    # Chave que chegou por fora do robô (caiu jogando, compra do dono) com os pedidos abertos:
    # 100 na bolsa + 130 pedidas. O menor pedido que cobre o excesso de 30 volta com o que cabe.
    bag = {OGRO: 100, MATRIARCA: 0, MINOTAURO: 0, COLOSSO: 0}
    open_requests = (mine(1, OGRO, 208_589, 70, 2), mine(2, MATRIARCA, 208_589, 60, 2))
    over = snap(keys=bag, requests=open_requests)
    plan = materials.plan(over)
    why = "passou de 200 chaves (100 na bolsa + 130 pedidas)"
    assert [(a.kind, a.def_id, a.quantity, a.ref, a.after, a.reason) for a in plan.actions] == [
        (Kind.UNREQUEST, MATRIARCA, 60, 2, None, why),
        (Kind.REQUEST, MATRIARCA, 30, None, 2, why),
    ]
    assert "chaves: 100 na bolsa + 130 pedidas passam de 200" in plan.notes
    allowed, refused = materials.check(plan, over)
    assert len(allowed) == 2 and not refused
    # Sem a leitura de "Meus pedidos" nesta olhada o que falta de cada pedido pode estar velho
    # (chave já entregue contada de novo): a conta serve para não pedir a mais, não para encolher.
    stale = materials.plan(replace(over, requests_fresh=False))
    assert stale.actions == ()
    assert "chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora" in stale.notes
    # Nenhum pedido cobre o excesso (190 + 130): o maior sai inteiro, o resto na próxima olhada.
    far = replace(over, keys={**bag, OGRO: 190})
    assert kinds(materials.plan(far)) == [("cancelar pedido", OGRO, 70, 208_589)]
    # O que voltaria é menos que um pedido mínimo (32 - 28 = 4): sai sem voltar.
    crumbs = snap(keys={**bag, OGRO: 196}, requests=(mine(3, OGRO, 208_589, 32, 2),))
    assert kinds(materials.plan(crumbs)) == [("cancelar pedido", OGRO, 32, 208_589)]
    # A bolsa sozinha acima de 200, sem pedido: nada a cancelar, nada a pedir nem a comprar.
    cheap = {OGRO: (materials.KeyOffer(9, 150_000, 20, "lanres"),)}
    full = materials.plan(snap(keys={**bag, MATRIARCA: 101}, key_offers=cheap))
    assert full.actions == () and "chaves: 201 na bolsa + 0 pedidas passam de 200" in full.notes
    # Exatamente 200: nada muda.
    exact = snap(keys={**bag, OGRO: 70}, requests=open_requests)
    assert materials.plan(exact).actions == ()


def test_requests_follow_the_stone_price_and_the_rivals() -> None:
    # A Pedra caiu: o teto desceu para 163.599 e o pedido de 175.001 sai.
    cheap = (Offer(200_000, 50, "y"),)
    over = materials.plan(snap(offers=cheap, requests=(mine(7, OGRO, 175_001, 100, 3),)))
    cancel = next(a for a in over.actions if a.kind is Kind.UNREQUEST)
    assert (cancel.ref, cancel.reason) == (7, "acima do teto (163.599)")
    # Pedido abaixo do teto (o de 100.000 do Colosso, 30/11): sobe para o teto, com 1 h de pedido
    # no book, um por olhada; o rival não importa.
    low = snap(key_bids={OGRO: 120_000}, requests=(mine(8, OGRO, 175_001, 100, 2),
                                                   mine(9, COLOSSO, 100_000, 50, 20)))  # fmt: skip
    moved = materials.plan(low)
    assert [(a.kind, a.ref, a.unit, a.after, a.reason) for a in moved.actions[:2]] == [
        (Kind.UNREQUEST, 8, 175_001, None, "abaixo do teto (208.589)"),
        (Kind.REQUEST, None, 208_589, 8, "abaixo do teto (208.589)"),
    ]
    assert not [a for a in moved.actions if a.ref == 9 or a.after == 9]  # o outro, na próxima
    fresh = materials.plan(replace(low, requests=(mine(8, OGRO, 175_001, 100, 0.5),)))
    assert not [a for a in fresh.actions if a.ref == 8 or a.after == 8]
    # A menos de 2% do teto fica (o teto anda com a Pedra a cada olhada).
    near = materials.plan(replace(low, requests=(mine(8, OGRO, 205_000, 100, 2),)))
    assert not [a for a in near.actions if a.ref == 8 or a.after == 8]
    # Sem ouro para a diferença, não cancela (o pedido novo não sairia).
    poor = materials.plan(replace(low, gold_budget=1_000_000))
    assert not [a for a in poor.actions if a.ref == 8 or a.after == 8]


def test_any_robot_stone_listing_in_gold_leaves_young_or_near_the_market() -> None:
    # Até 04/12 só saía o anúncio parado 6 h mais de 5% acima do mercado; agora a Pedra é só em
    # 💎, e o em ouro sai mesmo novo e no preço. O em 💎 não sai nunca (1💎 é o menor preço).
    for listing in (mine(30, "pedra-encantamento", 290_000, 20, 2),
                    mine(30, "pedra-encantamento", 260_000, 20, 7)):  # fmt: skip
        delist = next(a for a in materials.plan(snap(listings=(listing,))).actions
                      if a.kind is Kind.DELIST)  # fmt: skip
        assert (delist.ref, delist.quantity) == (30, 20)
    old = materials.plan(snap(listings=(mine(31, "pedra-encantamento", 1, 20, 40, DIAMOND),)))
    assert not [a for a in old.actions if a.kind is Kind.DELIST]


def check(actions: list[Action], **kw: object) -> list[str]:
    s = snap(**kw)
    allowed, refused = materials.check(Plan(tuple(actions), (), None, None), s)
    return ["ok" for _ in allowed] + [r.code for r in refused]


def sell(quantity: int, unit: int = 1, currency: str = DIAMOND) -> Action:
    return Action(Kind.SELL, "pedra-encantamento", "Pedra de Encantamento", quantity, unit, "t",
                  currency=currency)  # fmt: skip


def ask(def_id: str, quantity: int, unit: int, after: int | None = None) -> Action:
    return Action(Kind.REQUEST, def_id, NAMES.get(def_id, def_id), quantity, unit, "t",
                  after=after)  # fmt: skip


def test_guard_on_stones() -> None:
    assert check([sell(20)], stones=25) == ["ok"]
    assert check([sell(20, 254_999, GOLD)], stones=25) == ["G4"]  # em ouro, não mais
    assert check([sell(20, 2)], stones=25) == ["G4"]  # só a 1💎
    assert check([sell(25)], stones=25) == ["G4"]  # fora do lote de 10 (taxa arredondada)
    assert check([sell(30)], stones=25) == ["G4"]  # mais do que há na bolsa
    assert check([sell(20)], stones=25, listing_headroom=0) == ["G8"]
    assert check([sell(20)], stones=25, free_diamonds=0) == ["G3"]  # sem 1💎 para a garantia
    other = Action(Kind.SELL, "cinto-de-mago", "Cinto de Mago", 1, 1_000_000, "t")
    assert check([other], stones=25) == ["G6"]


def test_guard_on_keys() -> None:
    assert check([ask(OGRO, 50, 175_001)]) == ["ok"]
    assert check([ask(OGRO, 50, 208_590)]) == ["G4"]  # acima do teto pela Pedra
    assert check([ask(OGRO, 201, 100_000)]) == ["G4"]  # passaria de 200
    assert check([ask(OGRO, 50, 175_001)], gold_budget=1_000_000) == ["G3"]
    assert check([ask("chave-rei-da-ruina", 50, 1_000)]) == ["G4"]  # não é chave de Pedra
    assert check([ask(OGRO, 50, 175_001)], keys=None) == ["G4"]  # sem a mochila
    assert check([ask(OGRO, 50, 175_001)], order_headroom=0) == ["G8"]
    assert check([ask(OGRO, 50, 175_001)], offers=None) == ["G4"]  # sem cotação da Pedra
    assert check([ask(OGRO, 50, 175_001, after=9)]) == ["G5"]  # repostagem sem o cancelamento


def test_guard_cancels_only_what_the_robot_created_and_caps_the_look() -> None:
    robot = (mine(5, OGRO, 175_001, 100, 3),)
    cancel = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 100, 175_001, "t", ref=5)
    stranger = Action(Kind.UNREQUEST, OGRO, NAMES[OGRO], 100, 175_001, "t", ref=6)
    assert check([cancel], requests=robot) == ["ok"]
    assert check([stranger], requests=robot) == ["G5"]
    # Cancelar e repostar mais alto devolve o ouro e a vaga do pedido antes de conferir: com 1M
    # de sobra, os 17,5M devolvidos pagam a repostagem de 18M; sem sobra, não pagam.
    pair = [cancel, ask(OGRO, 100, 180_001, after=5)]
    assert check(pair, requests=robot, gold_budget=1_000_000, order_headroom=0) == ["ok", "ok"]
    assert check(pair, requests=robot, gold_budget=0, order_headroom=0) == ["ok", "G3"]
    many = [ask(OGRO, 5, 100_000), ask(MATRIARCA, 5, 100_000), ask(COLOSSO, 5, 100_000),
            ask(MINOTAURO, 5, 100_000)]  # fmt: skip
    assert check(many) == ["ok", "ok", "ok", "G7"]


# --- vitrine e o câmbio primeiro (30/11) --------------------------------------------------------

KeyOffer = materials.KeyOffer


def test_keys_listed_below_the_ceiling_are_bought_cheapest_first() -> None:
    offers = {
        OGRO: (KeyOffer(901, 150_000, 30, "lanres"), KeyOffer(902, 260_000, 50, "caro")),
        MATRIARCA: (KeyOffer(903, 120_000, 10, "monarch"),),
    }
    plan = materials.plan(snap(key_offers=offers, keys={OGRO: 170, MATRIARCA: 0}))
    buys = [(a.ref, a.quantity, a.unit, a.seller) for a in plan.actions if a.kind is Kind.BUY]
    # Faltam 30: os 10 da Matriarca a 120k e 20 dos 30 do Ogro a 150k; o de 260k passa do teto.
    assert buys == [(903, 10, 120_000, "monarch"), (901, 20, 150_000, "lanres")]
    assert not [a for a in plan.actions if a.kind is Kind.REQUEST]  # a falta acabou nas compras


def test_a_cheaper_listing_takes_the_place_of_our_dearer_request() -> None:
    offers = {OGRO: (KeyOffer(901, 150_000, 30, "lanres"),)}
    ours = (mine(7, OGRO, 175_001, 200, 0.5),)  # o pedido já cobre os 200
    plan = materials.plan(snap(key_offers=offers, requests=ours))
    cancel, buy = plan.actions[:2]
    assert (cancel.kind, cancel.ref) == (Kind.UNREQUEST, 7)
    assert (buy.kind, buy.ref, buy.quantity, buy.after) == (Kind.BUY, 901, 30, 7)
    # O resto volta como pedido novo, também depois do cancelamento.
    rest = next(a for a in plan.actions if a.kind is Kind.REQUEST and a.def_id == OGRO)
    assert rest.after == 7
    allowed, refused = materials.check(plan, snap(key_offers=offers, requests=ours))
    assert [a.kind for a in allowed][:2] == [Kind.UNREQUEST, Kind.BUY]
    assert {r.code for r in refused} <= {"G7"}  # o resto fica para a próxima olhada (3 por vez)


def test_the_exchange_comes_first() -> None:
    ours = (mine(7, OGRO, 175_001, 100, 3), mine(8, MATRIARCA, 146_012, 40, 3))
    offers = {OGRO: (KeyOffer(901, 120_000, 30, "lanres"),)}
    for hungry in ({"rebuy_shortfall": 5_000_000}, {"exchange_short": True}):
        plan = materials.plan(snap(requests=ours, key_offers=offers, **hungry))
        assert [(a.kind, a.ref) for a in plan.actions] == [(Kind.UNREQUEST, 7)]  # o que mais segura
        assert any(n.startswith("chaves esperam: ouro para") for n in plan.notes)
    # A Pedra continua indo para a vitrine.
    plan = materials.plan(snap(stones=10, exchange_short=True))
    assert [a.kind for a in plan.actions] == [Kind.SELL]
    assert check([ask(OGRO, 50, 175_001)], exchange_short=True) == ["G3"]


def test_guard_on_buys() -> None:
    offers = {OGRO: (KeyOffer(901, 150_000, 30, "lanres"),)}

    def buy(ref: int, quantity: int, unit: int) -> Action:
        return Action(Kind.BUY, OGRO, NAMES[OGRO], quantity, unit, "t", ref=ref, seller="lanres")

    assert check([buy(901, 30, 150_000)], key_offers=offers) == ["ok"]
    assert check([buy(901, 31, 150_000)], key_offers=offers) == ["G6"]  # mais do que o anúncio tem
    assert check([buy(901, 30, 140_000)], key_offers=offers) == ["G6"]  # outro preço
    assert check([buy(999, 30, 150_000)], key_offers=offers) == ["G6"]  # anúncio que não existe
    assert check([buy(901, 30, 150_000)], key_offers=offers, rebuy_shortfall=1) == ["G3"]
    assert check([buy(901, 30, 150_000)], key_offers=offers, gold_budget=1_000_000) == ["G3"]
    costly = {OGRO: (KeyOffer(902, 260_000, 30, "caro"),)}
    assert check([buy(902, 30, 260_000)], key_offers=costly) == ["G4"]  # acima do teto


def test_without_a_stone_in_gold_the_owner_fixed_rule_prices_keys_and_stones() -> None:
    # Dono, 01/12: vitrine lida e sem Pedra em ouro de outro jogador para dar o preço: chave a
    # 180.000 e Pedra a 350.000. Os pedidos de 185.001 (feito com a Pedra a ~269k) saem do teto.
    empty = snap(offers=(), stones=10, requests=(mine(5, MATRIARCA, 185_001, 34, 3),))
    plan = materials.plan(empty)
    assert (plan.stone_price, plan.key_ceiling, plan.fixed) == (350_000, 180_000, True)
    assert "sem Pedra em ouro na vitrine: regra fixa (chave até 180.000)" in plan.notes
    assert kinds(plan)[0] == ("anunciar", "pedra-encantamento", 10, 1)  # a Pedra, sempre a 1💎
    cancel = next(a for a in plan.actions if a.kind is Kind.UNREQUEST)
    assert (cancel.ref, cancel.reason) == (5, "acima do teto (180.000)")
    assert {a.unit for a in plan.actions if a.kind is Kind.REQUEST} == {180_000}
    # Anúncio de chave até o teto fixo entra; acima dele, não.
    listed = {OGRO: (materials.KeyOffer(71, 179_000, 10, "a"), materials.KeyOffer(72, 181_000, 9,
                                                                              "b"))}  # fmt: skip
    bought = materials.plan(snap(offers=(), key_offers=listed))
    assert [(a.ref, a.unit) for a in bought.actions if a.kind is Kind.BUY] == [(71, 179_000)]
    # Com Pedra em ouro de outro jogador, vale a regra pela Pedra (a fixa não entra).
    priced = materials.plan(snap())
    assert (priced.stone_price, priced.key_ceiling, priced.fixed) == (254_999, 208_589, False)


def test_a_vitrine_search_that_failed_does_not_use_the_fixed_rule() -> None:
    # Busca que não voltou: não se sabe se há Pedra em ouro, então nada de chave (a Pedra vai a
    # 1💎, que não depende da busca).
    plan = materials.plan(snap(offers=None, stones=10))
    assert kinds(plan) == [("anunciar", "pedra-encantamento", 10, 1)] and not plan.fixed
    assert "chaves esperam a cotação da Pedra" in plan.notes


def test_guard_uses_the_fixed_ceiling_without_a_stone_in_gold() -> None:
    assert check([ask(OGRO, 50, 180_000)], offers=()) == ["ok"]
    assert check([ask(OGRO, 50, 180_001)], offers=()) == ["G4"]
    assert check([sell(10)], offers=(), stones=10) == ["ok"]
    assert check([ask(OGRO, 50, 180_000)], offers=None) == ["G4"]  # busca que não voltou
