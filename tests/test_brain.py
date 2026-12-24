"""Cérebro (F5): faixas dos ajustes, gatilhos, filtro de janela, cliente da API (simulado, sem
rede) e o laço com teto de custo, modo conselho e regras de janela."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
import pytest

from app.brain import advice as adv
from app.brain import triggers as trg
from app.brain.client import SCHEMA, CallResult, ClaudeAdvisor, cost_usd
from app.brain.runner import ADVICE_TTL_S, MERGE_S, REVIEW_WAIT_S, BrainRunner, KnobBoard
from app.market import engine
from app.market.feed import MarketFeed
from app.market.ledger import KnobRow, Ledger, LlmCall, Lot, LotState, PricePoint
from app.market.modals import ModalButton, ModalInfo, ModalRule, ModalRules, rule_for
from app.market.model import ACTIVE, ExchangeOrder, Side
from app.market.runner import RunnerState
from app.routines.flags import FlagStore
from app.routines.manager import Routines
from app.state import StateStore
from tests.market_fixtures import encode, frame, schema

NOW = 1_800_000_000.0  # 15/01/2027 05:20 BRT: antes da revisão das 09:00
HOUR = 3600.0


def lot(lot_id: int, diamonds: int = 10, cost: int | None = 700_000,
        state: LotState = LotState.STOCK, sale: int | None = None,
        flag_since: float | None = None) -> Lot:  # fmt: skip
    return Lot(lot_id, diamonds, state, cost, sale, None, "teste", flag_since, 0.0, 0.0)


def make_advice(**kw: Any) -> adv.Advice:
    base: dict[str, Any] = {"nota": "ok", "ajustes": [], "pausa": None, "teto_compra": None,
                            "pivos": [], "chaves": None, "janela": None}  # fmt: skip
    base.update(kw)
    return adv.Advice.model_validate(base)


# --- faixas e botões ---------------------------------------------------------------------------


def test_rows_are_clamped_to_the_plan_ranges() -> None:
    advice = make_advice(
        ajustes=[{"botao": "degrau_escada", "valor": 0.2, "horas": 48},
                 {"botao": "metade_na_alta", "valor": 0.4, "horas": 3},
                 {"botao": "linha_isca", "valor": float("nan"), "horas": 3}],
        pausa={"lado": "compra", "horas": 30},
        teto_compra={"preco": 900_000, "horas": 4},
        chaves={"teto_fracao": 0.95, "pesca_fracao": 0.1, "horas": 6},
    )  # fmt: skip
    rows, cut = adv.to_rows(advice, NOW, 750_000.0, {})
    by = {(r.kind, r.target): r for r in rows}
    assert by[("degrau_escada", "")].value == 0.05
    assert by[("degrau_escada", "")].until == NOW + 24 * HOUR
    assert by[("metade_na_alta", "")].value == 0.4
    assert ("linha_isca", "") not in by  # NaN some
    assert by[("pausa", "compra")].until == NOW + 12 * HOUR
    assert by[("teto_compra", "")].value == 861_750  # ±14,9% do meio
    # 24/12: o teto vai de 1,0 ao empate (1,167 da Pedra) e o pedido, de 0,90 a 1,0 de 90.000; o
    # conselho gravado antes de `ouro_fracao` vale com o padrão (1,0 = chaves primeiro).
    assert by[("chave_empate", "")].value == pytest.approx(1.0)
    assert by[("chave_pedido", "")].value == pytest.approx(0.90)
    assert by[("chave_ouro", "")].value == pytest.approx(1.0)
    assert any("degrau_escada 0.2 cortado" in c for c in cut)
    assert any("linha_isca: valor inválido" in c for c in cut)


def test_pivot_needs_a_stuck_lot_and_keeps_the_loss_cap() -> None:
    lots = {
        1: lot(1, flag_since=NOW - 80 * HOUR),
        2: lot(2),
        3: lot(3, state=LotState.BUYING, cost=None, sale=780_000, flag_since=NOW - 20 * HOUR),
    }
    advice = make_advice(pivos=[{"lote": 1, "aceita": True, "perda_max": 0.2},
                                {"lote": 2, "aceita": True, "perda_max": 0.01},
                                {"lote": 3, "aceita": True, "perda_max": 0.05},
                                {"lote": 9, "aceita": False, "perda_max": 0}])  # fmt: skip
    rows, cut = adv.to_rows(advice, NOW, None, lots)
    assert {r.target: r.value for r in rows} == {"1": 0.05, "3": 0.03}
    assert any("lote 2: lote não está travado" in c for c in cut)
    assert any("lote 9: lote não existe" in c for c in cut)


def test_brain_pivot_is_cut_when_the_lot_cannot_get_ripe_in_time() -> None:
    # Revisão de 01/12: o motor só pivota venda travada há 24 h (recompra, 6 h). O ajuste vale
    # 12 h: serve para o lote que chega lá nesse prazo; antes disso é cedo para decidir.
    lots = {
        1: lot(1, flag_since=NOW - 5 * HOUR),
        2: lot(2, flag_since=NOW - 14 * HOUR),
        3: lot(3, state=LotState.BUYING, cost=None, sale=780_000, flag_since=NOW - HOUR),
    }
    advice = make_advice(pivos=[{"lote": i, "aceita": True, "perda_max": 0.02} for i in (1, 2, 3)])
    rows, cut = adv.to_rows(advice, NOW, None, lots)
    assert sorted(r.target for r in rows) == ["2", "3"]
    assert any("lote 1: travado há 5 h (o motor pivota com 24 h)" in c for c in cut)
    # Negar o pivô vale a qualquer hora.
    deny = make_advice(pivos=[{"lote": 1, "aceita": False, "perda_max": 0}])
    assert [r.value for r in adv.to_rows(deny, NOW, None, lots)[0]] == [None]


def test_pause_is_capped_at_twelve_hours_per_side_a_day() -> None:
    # Revisão de 01/12: renovar a pausa a cada chamada segurava as recompras sem fim. Somadas, no
    # máximo 12 h por lado em 24 h (pausas sobrepostas contam uma vez).
    past = [KnobRow("pausa", "compra", None, NOW - 10 * HOUR, NOW - 3 * HOUR, 1),
            KnobRow("pausa", "compra", None, NOW - 8 * HOUR, NOW - HOUR, 2),
            KnobRow("pausa", "venda", None, NOW - 30 * HOUR, NOW - 20 * HOUR, 3)]  # fmt: skip
    assert adv.paused_hours(past, "compra", NOW) == pytest.approx(9.0)
    assert adv.paused_hours(past, "venda", NOW) == pytest.approx(4.0)  # só o que cai nas 24 h
    rows, cut = adv.to_rows(make_advice(pausa={"lado": "compra", "horas": 12}), NOW, None, {},
                            recent=past)  # fmt: skip
    assert [(r.kind, r.until - r.at) for r in rows] == [("pausa", 3 * HOUR)]
    assert any("cortada para 3 h" in c for c in cut)
    full = [
        *past,
        KnobRow("pausa", "compra", None, NOW - HOUR, NOW, 4),
        KnobRow("pausa", "compra", None, NOW - 20 * HOUR, NOW - 18 * HOUR, 5),
    ]
    rows, cut = adv.to_rows(make_advice(pausa={"lado": "compra", "horas": 2}), NOW, None, {},
                            recent=full)  # fmt: skip
    assert rows == [] and any("descartada" in c for c in cut)
    rows, _ = adv.to_rows(make_advice(pausa={"lado": "venda", "horas": 12}), NOW, None, {},
                          recent=full)  # fmt: skip
    assert [(r.target, r.until - r.at) for r in rows] == [("venda", 8 * HOUR)]


def test_knobs_take_the_newest_row_and_drop_expired_ones() -> None:
    rows = [
        adv.KnobRow("metade_na_alta", "", 0.4, NOW - 2 * HOUR, NOW + HOUR),
        adv.KnobRow("metade_na_alta", "", 0.6, NOW - HOUR, NOW + HOUR),
        adv.KnobRow("degrau_escada", "", 0.03, NOW - 5 * HOUR, NOW - HOUR),  # venceu
        adv.KnobRow("pausa", "venda", None, NOW - HOUR, NOW + HOUR),
        adv.KnobRow("pivo", "7", None, NOW - HOUR, NOW + HOUR),
        adv.KnobRow("teto_compra", "", 700_000, NOW - HOUR, NOW + HOUR),
    ]
    k = adv.knobs_at(rows, NOW)
    assert k.exchange.hold_share == 0.6
    assert k.exchange.ladder_step == engine.LADDER_STEP
    assert k.exchange.paused == frozenset({Side.ASK})
    assert k.exchange.pivots == {7: None}
    assert k.fresh_ceiling == 700_000 and k.any
    assert not adv.knobs_at([], NOW).any


def test_the_key_knobs_reach_the_materials_and_the_schema_asks_for_all_of_them() -> None:
    # Dono, 20/12: "usar as chamadas do cérebro pra entender, tbm, como dividir o dinheiro e
    # comprar chaves".
    rows = [
        adv.KnobRow("chave_empate", "", 1.05, NOW - HOUR, NOW + HOUR),
        adv.KnobRow("chave_pedido", "", 0.95, NOW - HOUR, NOW + HOUR),
        adv.KnobRow("chave_ouro", "", 0.3, NOW - HOUR, NOW + HOUR),
    ]
    k = adv.knobs_at(rows, NOW)
    assert (k.key_ceiling_share, k.key_bid_share, k.key_gold_share) == (1.05, 0.95, 0.3)
    assert adv.describe_rows(rows) == ["teto da chave 1.050 da Pedra",
                                       "pedido de chave a 95% do preço padrão",
                                       "chaves com até 30% do ouro"]  # fmt: skip
    # Ajuste gravado antes de 24/12, ainda na validade: era fração de outra conta (0,818 da Pedra
    # voltaria ao teto que não compra nada) e não vale mais.
    stale = [adv.KnobRow("chave_teto", "", 0.7, NOW - HOUR, NOW + HOUR),
             adv.KnobRow("chave_pesca", "", 0.6, NOW - HOUR, NOW + HOUR)]  # fmt: skip
    assert not adv.knobs_at(stale, NOW).any and adv.describe_rows(stale) == []
    assert adv.knobs_at([], NOW).key_gold_share == 1.0
    chaves = SCHEMA["$defs"]["Chaves"]
    assert set(chaves["required"]) == {"teto_fracao", "pesca_fracao", "ouro_fracao", "horas"}
    assert all("default" not in prop for prop in chaves["properties"].values())
    # Conselho de antes de 20/12, sem `ouro_fracao`: ainda lê, com o padrão.
    old = adv.Advice.model_validate({"nota": "", "ajustes": [], "pausa": None, "teto_compra": None,
                                     "pivos": [], "janela": None,
                                     "chaves": {"teto_fracao": 0.8, "pesca_fracao": 0.7,
                                                "horas": 6}})  # fmt: skip
    assert old.chaves is not None and old.chaves.ouro_fracao == 1.0
    assert "até 100% do ouro" in adv.describe(old)[0]


# --- janela desconhecida -----------------------------------------------------------------------


def coliseum_like(classes: tuple[str, ...] = ("novoModal",), title: str = "") -> ModalInfo:
    return ModalInfo(classes, title, "NOVIDADE Confira", (
        ModalButton("VER LOJA", "acoes"), ModalButton("CONTINUAR", "acoes", True),
        ModalButton("COMPRAR", "corpo"),
    ))  # fmt: skip


def test_rule_for_accepts_only_a_close_button_of_the_actions() -> None:
    info = coliseum_like()
    rule = rule_for(info, 1, "Novidade")
    assert rule == ModalRule("novoModal", "continuar", "Novidade")
    assert "não é botão de fechar" in str(rule_for(info, 0, "x"))  # Ver loja
    assert "não é botão de ação nem o fechar" in str(rule_for(info, 2, "x"))  # no corpo
    assert "não existe" in str(rule_for(info, 5, "x"))
    assert "preferiu não clicar" in str(rule_for(info, None, "x"))
    # Com classe e título, a regra guarda os dois (a classe pode ser comum a vários avisos).
    pinned = rule_for(coliseum_like(("novoModal",), "Novidade da semana"), 1, "Novidade")
    assert pinned == ModalRule("novoModal", "continuar", "Novidade", "Novidade da semana")
    by_title = rule_for(coliseum_like((), "Novidade da semana"), 1, "")
    assert by_title == ModalRule("", "continuar", "Novidade da semana", "Novidade da semana")
    assert "sem classe nem título" in str(rule_for(coliseum_like((), ""), 1, "x"))


def test_rule_for_accepts_the_modal_own_close_but_not_one_in_the_body() -> None:
    # 01/12: a ficha de sombra só tinha Treinar/Equipar/Adicionar ao time nas ações e o ✕ da
    # caixa (lugar "fechar"); um ✕ no corpo pode ser "remover" e segue recusado.
    info = ModalInfo(("slShModal", "slShSheetModal"), "", "Mastim de Magma Cavaleiro", (
        ModalButton("✕", "fechar"), ModalButton("TREINAR", "acoes"), ModalButton("✕", "corpo"),
    ))  # fmt: skip
    rule = rule_for(info, 0, "Ficha de sombra")
    assert rule == ModalRule("slShModal", "✕", "Ficha de sombra", "", "fechar")
    assert "não é botão de fechar" in str(rule_for(info, 1, "x"))
    assert "não é botão de ação nem o fechar" in str(rule_for(info, 2, "x"))


def test_rules_keep_the_first_per_modal_and_the_builtin_coliseum() -> None:
    rules = ModalRules([ModalRule("a", "ok", "A")])
    assert not rules.add(ModalRule("a", "fechar", "A de novo"))
    assert not rules.add(ModalRule("lcBackModal", "fechar", "Coliseu"))  # a do código vale
    assert rules.add(ModalRule("", "ok", "B", "Título B"))
    assert [r.cls for r in rules.rules()] == [
        "lcBackModal", "slShSheetModal", "mkModalCard", "mkModalCard", "a", "",
    ]  # fmt: skip
    assert rules.as_arg()[-1] == ["", "ok", "B", "Título B", "acoes"]
    assert rules.as_arg()[1] == ["slShSheetModal", "✕", "Ficha de sombra", "", "fechar"]
    # Os formulários do robô dividem a classe: a regra aprendida para outro título ainda entra.
    assert rules.add(ModalRule("mkModalCard", "ok", "Outro", "Outro formulário"))
    assert not rules.add(ModalRule("mkModalCard", "ok", "x", "Novo pedido de compra"))


# --- gatilhos ----------------------------------------------------------------------------------


def book(ask: int, bid: int) -> list[ExchangeOrder]:
    return [
        ExchangeOrder(1, Side.ASK, 10, ask * 10, "rival", False, ACTIVE, 0, 0),
        ExchangeOrder(2, Side.BID, 10, bid * 10, "outro", False, ACTIVE, 0, 0),
    ]


def test_price_move_compares_with_one_hour_ago() -> None:
    points = [PricePoint(NOW - HOUR, 780_000, 700_000), PricePoint(NOW - 60, 830_000, 701_000)]
    found = trg.price_move(points, NOW)
    assert found is not None and "venda de 780.000 para 830.000" in found.detail
    calm = [PricePoint(NOW - HOUR, 780_000, 700_000), PricePoint(NOW - 60, 790_000, 701_000)]
    assert trg.price_move(calm, NOW) is None
    stale = [PricePoint(NOW - HOUR, 780_000, 700_000), PricePoint(NOW - 40 * 60, 900_000, 1)]
    assert trg.price_move(stale, NOW) is None  # sem leitura recente: não dispara


def test_market_triggers_respect_each_wait() -> None:
    fills = [NOW - 60, NOW - 120, NOW - 300]
    lots = [lot(1, flag_since=NOW - 73 * HOUR),
            lot(2, state=LotState.BUYING, sale=780_000, flag_since=NOW - 13 * HOUR),
            lot(3, flag_since=NOW - 10 * HOUR)]  # fmt: skip
    found = trg.market_triggers(NOW, [], fills, book(750_000, 745_000), lots, {})
    assert sorted(t.key for t in found) == ["fills", "isca", "lote:1", "lote:2"]
    marks = {"fills": NOW - 30 * 60, "isca": NOW - 3 * HOUR, "lote:1": NOW - HOUR}
    again = trg.market_triggers(NOW, [], fills, book(750_000, 745_000), lots, marks)
    assert sorted(t.key for t in again) == ["isca", "lote:2"]


def watching(
    hours: float = 6.5, step_min: int = 10, gap_at: float | None = None
) -> list[PricePoint]:
    out: list[PricePoint] = []
    t = NOW - hours * HOUR
    while t <= NOW:
        if gap_at is None or not (gap_at <= t < gap_at + 40 * 60):
            out.append(PricePoint(t, 760_000, 660_000))
        t += step_min * 60
    return out


def test_stall_fires_after_six_hours_without_fills_while_watching() -> None:
    # Revisão de 01/12 (dono: "a ideia do cérebro é principalmente manter o lucro girando").
    found = trg.stalled(watching(), [], NOW)
    assert found is not None and found.key == "giro"
    assert trg.stalled(watching(), [NOW - 2 * HOUR], NOW) is None  # encheu
    assert trg.stalled(watching(hours=3), [], NOW) is None  # olhando há pouco (reinício)
    assert trg.stalled(watching(gap_at=NOW - 3 * HOUR), [], NOW) is None  # masmorra / fora
    assert trg.stalled(watching()[:-4], [], NOW) is None  # sem leitura recente
    # Na lista do mercado, com a espera de 6 h.
    keys = [t.key for t in trg.market_triggers(NOW, watching(), [], [], [], {}, [])]
    assert keys == ["giro"]
    assert trg.market_triggers(NOW, watching(), [], [], [], {"giro": NOW - HOUR}, []) == []


def test_daily_review_once_after_nine() -> None:
    nine = trg.review_start(NOW)
    assert trg.daily_review({}, nine - 60) is None
    assert trg.daily_review({}, nine + 60) is not None
    assert trg.daily_review({"revisao": nine + 60}, nine + 3600) is None
    assert trg.daily_review({"revisao": nine - 86_400 + 60}, nine + 60) is not None
    assert trg.brt_day_start(NOW) == nine - 9 * HOUR
    # 1º do mês em BRT: 01/01/2027 00:00 BRT = 03:00 UTC.
    assert trg.brt_month_start(NOW) == 1_798_772_400.0


# --- cliente (API simulada) --------------------------------------------------------------------


def test_cost_uses_the_measured_tokens() -> None:
    assert cost_usd("claude-opus-5-5", 1000, 2000, 10_000, 500) == pytest.approx(0.0485)


def test_schema_has_no_numeric_limits_and_closed_objects() -> None:
    def walk(node: Any) -> Iterator[dict[str, Any]]:
        if isinstance(node, dict):
            yield node
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)

    nodes = list(walk(SCHEMA))
    assert not any(k in n for n in nodes for k in ("minimum", "maximum", "maxItems"))
    assert all(n.get("additionalProperties") is False for n in nodes if n.get("type") == "object")


@dataclass
class FakeMessages:
    reply: Any
    kwargs: dict[str, Any] = field(default_factory=dict)

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def message(text: str, stop: str = "end_turn") -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=6000, output_tokens=5000, cache_read_input_tokens=0,
                            cache_creation_input_tokens=1200)  # fmt: skip
    return SimpleNamespace(usage=usage, content=[SimpleNamespace(type="text", text=text)],
                           stop_reason=stop, _request_id="req_1")  # fmt: skip


def advisor_with(reply: Any, key: str = "chave-de-teste") -> tuple[ClaudeAdvisor, FakeMessages]:
    advisor = ClaudeAdvisor(lambda: key, "claude-opus-5-5", "xhigh")
    fake = FakeMessages(reply)
    advisor._key = "chave-de-teste"
    advisor._client = SimpleNamespace(messages=fake)  # type: ignore[assignment]
    return advisor, fake


async def test_advisor_without_the_key_in_the_file_does_not_call() -> None:
    advisor, fake = advisor_with(message("{}"), key="")
    result = await advisor.advise("s", "e")
    assert result.advice is None and "secrets.env" in (result.error or "")
    assert fake.kwargs == {} and not advisor.has_key()


async def test_advisor_rereads_the_key_and_swaps_the_client() -> None:
    # A chave vem do arquivo a cada chamada: trocar no secrets.env não pede restart.
    keys = ["sk-ant-um"]
    advisor = ClaudeAdvisor(lambda: keys[0], "claude-opus-5-5", "xhigh")
    first = await advisor._client_for("sk-ant-um")
    assert await advisor._client_for("sk-ant-um") is first
    second = await advisor._client_for("sk-ant-dois")
    assert second is not first
    await second.close()


async def test_advise_sends_effort_schema_and_cache_and_parses() -> None:
    advisor, fake = advisor_with(message(make_advice(nota="segura").model_dump_json()))
    result = await advisor.advise("sistema", "estado")
    assert result.advice is not None and result.advice.nota == "segura"
    assert result.cost_usd == pytest.approx((6000 * 4 + 5000 * 20 + 1200 * 5) / 1e6)
    assert result.request_id == "req_1" and result.error is None
    kw = fake.kwargs
    assert kw["model"] == "claude-opus-5-5" and kw["max_tokens"] == 32_000
    assert kw["output_config"]["effort"] == "xhigh"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in kw and "thinking" not in kw  # 400 no 5.x / sempre adaptativo


async def test_cut_or_invalid_answers_keep_the_cost() -> None:
    advisor, _ = advisor_with(message("{", stop="max_tokens"))
    cut = await advisor.advise("s", "e")
    assert cut.advice is None and "max_tokens" in (cut.error or "") and cut.cost_usd > 0
    advisor, _ = advisor_with(message('{"nota": 1}'))
    bad = await advisor.advise("s", "e")
    assert bad.advice is None and bad.error == "resposta fora do esquema" and bad.cost_usd > 0


async def test_api_errors_become_results() -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    advisor, _ = advisor_with(anthropic.APIConnectionError(request=request))
    down = await advisor.advise("s", "e")
    assert down.advice is None and "sem conexão" in (down.error or "")
    response = httpx2.Response(529, request=request, headers={"request-id": "req_9"})
    advisor, _ = advisor_with(anthropic.APIStatusError("sobrecarga", response=response, body=None))
    busy = await advisor.advise("s", "e")
    assert busy.error == "API respondeu 529" and busy.request_id == "req_9"


# --- laço ---------------------------------------------------------------------------------------


@dataclass
class Clock:
    now: float = NOW

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeMarket:
    state: RunnerState = field(default_factory=RunnerState)
    unknown_modals: tuple[ModalInfo, ...] = ()
    unknown_since: float | None = None
    woken: int = 0

    def wake(self) -> None:
        self.woken += 1


@dataclass
class FakeAdvisor:
    replies: list[Any]
    prompts: list[str] = field(default_factory=list)
    model: str = "claude-opus-5-5"
    effort: str = "xhigh"
    key: bool = True

    def has_key(self) -> bool:
        return self.key

    async def advise(self, system: str, prompt: str) -> CallResult:
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, adv.Advice):
            return CallResult(reply, None, self.model, self.effort, 6000, 5000, 0, 1200, 900,
                              0.13, "req_1", "end_turn")  # fmt: skip
        assert isinstance(reply, CallResult)
        return reply


@dataclass
class World:
    runner: BrainRunner
    advisor: FakeAdvisor
    market: FakeMarket
    ledger: Ledger
    flags: FlagStore
    store: StateStore
    rules: ModalRules
    board: KnobBoard
    clock: Clock
    feed: MarketFeed


def build(tmp_path: Path, replies: list[Any], with_key: bool = True) -> World:
    clock = Clock()
    feed = MarketFeed(clock)
    feed.schema = schema()
    feed.on_frame(frame("character_patch_inventory"))
    feed.on_frame(encode({"character_state": {"identity": {"name": "mear"}}}))
    feed.on_frame(frame("market_exchange_book"))
    ledger = Ledger.open(tmp_path / "market.db")
    (tmp_path / "routines.json").write_text('{"brain": true}', encoding="utf-8")
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    market = FakeMarket()
    rules, board = ModalRules(), KnobBoard()
    advisor = FakeAdvisor(replies)

    async def no_sleep(_s: float) -> None:
        return None

    runner = BrainRunner(ledger, feed, market, flags, store, rules, board,
                         advisor if with_key else None, 2.30, 70.0, clock=clock,
                         sleep=no_sleep)  # fmt: skip
    return World(runner, advisor, market, ledger, flags, store, rules, board, clock, feed)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    built: list[World] = []

    def _make(replies: list[Any] | None = None, **kw: Any) -> World:
        w = build(tmp_path / str(len(built)), replies or [], **kw)
        built.append(w)
        return w

    yield _make
    for w in built:
        w.ledger.close()


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


async def test_off_or_without_key_does_not_call(make: Any) -> None:
    w = make()
    await w.flags.set(brain=False)
    await w.runner.ask("oi")
    await w.runner.tick()
    assert w.runner.state.state == "desligado" and w.advisor.prompts == []
    w2 = make(with_key=False)
    await w2.runner.tick()
    assert "ANTHROPIC_API_KEY" in w2.runner.state.reason


async def test_key_missing_from_the_file_stops_the_brain_until_it_comes(make: Any) -> None:
    w = make()
    w.advisor.key = False
    await w.runner.tick()
    assert w.runner.state.state == "parado" and "secrets.env" in w.runner.state.reason
    assert w.runner.status()["model"] is None
    w.advisor.key = True  # o dono rodou o install-secrets.sh --anthropic: sem restart
    await w.runner.tick()
    assert w.runner.state.state == "esperando"
    assert w.runner.status()["model"] == "claude-opus-5-5"


async def test_question_goes_with_the_market_state_and_is_answered(make: Any) -> None:
    w = make([make_advice(nota="O topo subiu 4% e as compras ficaram para trás.")])
    await w.runner.ask("Por que parou de comprar?")
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1
    state = json.loads(w.advisor.prompts[0].split("\n")[1])
    assert state["pergunta_do_dono"] == "Por que parou de comprar?"
    assert state["book"]["venda"] and state["carteira"]["cristal"] > 0
    assert w.ledger.pending_question() is None
    call = w.ledger.llm_calls(1)[0]
    assert (call["category"], call["status"]) == ("pergunta", "nota")
    assert call["cost_usd"] == pytest.approx(0.13)
    assert any("O topo subiu 4%" in m for m in events(w))


async def test_advice_waits_for_the_owner_then_applies_and_resets(make: Any) -> None:
    ajuste = [{"botao": "metade_na_alta", "valor": 0.35, "horas": 6}]
    w = make([make_advice(ajustes=ajuste), make_advice(ajustes=ajuste)])
    await w.runner.ask("Segura menos cristal?")
    await w.runner.tick()
    call = w.ledger.llm_calls(1)[0]
    assert call["status"] == "conselho"
    assert w.board.knobs(w.clock.now).exchange.hold_share == engine.HOLD_SHARE
    assert any("aconselha (aprovar no painel)" in m for m in events(w))
    status = w.runner.status()
    assert status["pending"]["id"] == call["id"]
    assert status["pending"]["asks"] == ["metade segurada na alta 35.0% por 6 h"]
    w.clock.now += 600
    assert await w.runner.approve(call["id"]) is None
    assert w.board.knobs(w.clock.now).exchange.hold_share == 0.35
    assert w.ledger.llm_call(call["id"])["status"] == "aplicado"  # type: ignore[index]
    assert await w.runner.approve(call["id"]) == "conselho não está mais esperando"
    assert w.market.woken >= 1
    # Recusar o seguinte; depois desfazer o que está em vigor.
    await w.runner.ask("E agora?")
    await w.runner.tick()
    second = w.ledger.llm_calls(1)[0]
    assert await w.runner.reject(second["id"]) is None
    assert w.ledger.llm_call(second["id"])["status"] == "recusado"  # type: ignore[index]
    assert await w.runner.reset() == 1
    assert not w.board.knobs(w.clock.now).any


async def test_advice_expires_unanswered(make: Any) -> None:
    w = make([make_advice(pausa={"lado": "compra", "horas": 2})])
    await w.runner.ask("Pausa?")
    await w.runner.tick()
    call_id = w.ledger.llm_calls(1)[0]["id"]
    w.clock.now += ADVICE_TTL_S + 60
    await w.runner.tick()
    assert w.ledger.llm_call(call_id)["status"] == "vencido"  # type: ignore[index]
    assert await w.runner.approve(call_id) == "conselho não está mais esperando"


async def test_auto_mode_applies_at_once_with_the_cuts_reported(make: Any) -> None:
    w = make([make_advice(ajustes=[{"botao": "degrau_escada", "valor": 0.2, "horas": 2}])])
    await w.flags.set(brain_auto=True)
    await w.runner.ask("Escada mais aberta?")
    await w.runner.tick()
    assert w.ledger.llm_calls(1)[0]["status"] == "aplicado"
    assert w.board.knobs(w.clock.now).exchange.ladder_step == 0.05
    assert any("cortado pelo código" in m for m in events(w))
    w.clock.now += 2 * HOUR + 1
    assert w.board.knobs(w.clock.now).exchange.ladder_step == engine.LADDER_STEP  # venceu


async def test_daily_and_monthly_caps_stop_calls(make: Any) -> None:
    w = make([make_advice()])
    w.ledger.record_llm_call(LlmCall(
        w.clock.now - 60, "mercado", [], "claude-opus-5-5", "xhigh", 0, 0, 0, 0, 0, 2.10, None,
        None, None, None, "nota"))  # fmt: skip
    await w.runner.ask("Vale vender?")
    await w.runner.tick()
    assert w.runner.state.state == "teto" and "teto do dia" in w.runner.state.reason
    assert w.advisor.prompts == []
    w.clock.now += 86_400  # dia novo: a pergunta que esperava vai
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1


async def test_market_triggers_wait_the_merge_window(make: Any) -> None:
    w = make([make_advice(), make_advice()])
    await w.flags.set(market=True)
    lots = w.ledger.import_initial(w.clock.now - 100 * HOUR, 120, 700_000)
    w.ledger.set_flag_since(lots[0].id, w.clock.now - 80 * HOUR, w.clock.now)
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1
    assert w.ledger.llm_calls(1)[0]["category"] == "mercado"
    w.ledger.set_flag_since(lots[1].id, w.clock.now - 80 * HOUR, w.clock.now)
    w.clock.now += 5 * 60
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1 and "juntando gatilhos" in w.runner.state.reason
    w.clock.now += MERGE_S
    await w.runner.tick()
    assert len(w.advisor.prompts) == 2
    fired = w.ledger.llm_calls(1)[0]["triggers"]
    assert [t["key"] for t in fired] == [f"lote:{lots[1].id}"]


async def test_stalled_turnover_calls_the_brain(make: Any) -> None:
    w = make([make_advice()])
    await w.flags.set(market=True)
    for p in watching():
        w.ledger.record_prices(w.clock.now - (NOW - p.at), p.best_ask, p.best_bid)
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1
    fired = w.ledger.llm_calls(1)[0]["triggers"]
    assert [t["kind"] for t in fired] == ["giro"]
    assert '"kind":"giro"' in w.advisor.prompts[0]


async def test_review_waits_for_a_materials_read_after_nine(make: Any) -> None:
    # 01/12: a revisão saiu logo depois do restart, antes da 1ª leitura da vitrine de Pedra e
    # chaves, e a revisão do dia se perdeu ("Sem dado de Pedra/chaves no estado").
    w = make([make_advice()])
    await w.flags.set(market=True)
    nine = trg.review_start(NOW)
    w.clock.now = nine + 30 * 60
    await w.runner.tick()
    assert w.advisor.prompts == []
    assert "espera a leitura de Pedra e chaves" in w.runner.state.reason
    w.market.state.materials_read_at = nine - 60  # leitura de antes das 09:00 não serve
    w.clock.now += 10 * 60
    await w.runner.tick()
    assert w.advisor.prompts == []
    w.market.state.materials_read_at = w.clock.now - 30
    w.clock.now += 60
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1
    call = w.ledger.llm_calls(1)[0]
    assert call["category"] == "revisao"
    assert [t["kind"] for t in call["triggers"]] == ["revisao"]


async def test_review_does_not_hold_market_triggers_and_goes_alone_after_two_hours(
    make: Any,
) -> None:
    w = make([make_advice(), make_advice()])
    await w.flags.set(market=True)
    w.clock.now = trg.review_start(NOW) + 60 * 60
    lots = w.ledger.import_initial(w.clock.now - 100 * HOUR, 120, 700_000)
    w.ledger.set_flag_since(lots[0].id, w.clock.now - 80 * HOUR, w.clock.now)
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1  # o lote travado vai; a revisão fica na fila
    first = w.ledger.llm_calls(1)[0]
    assert first["category"] == "mercado"
    assert "revisao" not in [t["kind"] for t in first["triggers"]]
    w.clock.now += REVIEW_WAIT_S - 60
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1 and "vai sem ela em 1 min" in w.runner.state.reason
    w.clock.now += 60
    await w.runner.tick()
    assert len(w.advisor.prompts) == 2
    assert w.ledger.llm_calls(1)[0]["category"] == "revisao"


async def test_panel_switch_wakes_the_brain(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make()
    woke: list[int] = []
    monkeypatch.setattr(w.runner, "wake", lambda: woke.append(1))
    await w.store.set_power(True)  # rotina só liga com o keeper ligado (02/12)
    routines = Routines(w.flags, cast(Any, w.market), cast(Any, None), w.store, w.runner,
                        slot_id=1, ledger=w.ledger)  # fmt: skip
    await routines.set_flags(None, None, brain=False)
    await routines.set_flags(None, None, brain=True)
    await routines.set_flags(None, None, brain_auto=True)
    await routines.set_flags(None, None, brain=True)  # sem mudança: não acorda
    assert len(woke) == 3


async def test_wake_during_a_tick_is_kept(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # O "acorda" que chega durante a chamada (minutos) não pode se perder até o próximo minuto.
    w = make()
    ticks: list[int] = []
    second = asyncio.Event()

    async def tick() -> float:
        ticks.append(1)
        if len(ticks) == 1:
            w.runner.wake()
        else:
            second.set()
        return 3600.0

    monkeypatch.setattr(w.runner, "tick", tick)
    task = asyncio.create_task(w.runner.run())
    try:
        await asyncio.wait_for(second.wait(), timeout=2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(ticks) == 2


async def test_window_choice_becomes_a_rule_once(make: Any) -> None:
    janela = {"botao": 1, "nome": "Novidade", "motivo": "aviso de evento"}
    w = make([make_advice(janela=janela)])
    w.market.unknown_modals = (coliseum_like(),)
    w.market.unknown_since = w.clock.now
    await w.runner.tick()
    state = json.loads(w.advisor.prompts[0].split("\n")[1])
    assert state["janela"]["botoes"][1] == {"indice": 1, "rotulo": "CONTINUAR", "lugar": "acoes",
                                            "principal": True}  # fmt: skip
    assert w.ledger.llm_calls(1)[0]["category"] == "janela"
    assert ["novoModal", "continuar", "Novidade", "", "acoes"] in w.rules.as_arg()
    assert w.ledger.modal_rules() == [("novoModal", "continuar", "Novidade", "", "acoes")]
    assert any("ganhou regra: fecha pelo 'continuar'" in m for m in events(w))
    w.clock.now += 120  # o mercado ainda não olhou: a mesma janela não vai de novo
    await w.runner.tick()
    assert len(w.advisor.prompts) == 1
    # Reinício: a regra volta do livro.
    again = BrainRunner(w.ledger, w.feed, w.market, w.flags, w.store, ModalRules(), KnobBoard(),
                        w.advisor, 2.30, 70.0, clock=w.clock)  # fmt: skip
    await again.load()
    assert again.status()["rules"] == [{"name": "Novidade", "label": "continuar"}]


async def test_window_rule_by_the_modal_own_close_survives_a_restart(make: Any) -> None:
    janela = {"botao": 0, "nome": "Ficha", "motivo": "ficha aberta pela dica do tutorial"}
    w = make([make_advice(janela=janela)])
    w.market.unknown_modals = (ModalInfo(("slShModal",), "", "Ficha", (
        ModalButton("✕", "fechar"), ModalButton("TREINAR", "acoes"),
    )),)  # fmt: skip
    w.market.unknown_since = w.clock.now
    await w.runner.tick()
    state = json.loads(w.advisor.prompts[0].split("\n")[1])
    assert state["janela"]["botoes"][0]["lugar"] == "fechar"
    assert w.ledger.modal_rules() == [("slShModal", "✕", "Ficha", "", "fechar")]
    # Reinício: a regra volta do livro com o lugar.
    rules = ModalRules()
    again = BrainRunner(w.ledger, w.feed, w.market, w.flags, w.store, rules, KnobBoard(),
                        w.advisor, 2.30, 70.0, clock=w.clock)  # fmt: skip
    await again.load()
    assert ["slShModal", "✕", "Ficha", "", "fechar"] in rules.as_arg()


async def test_window_choice_outside_the_filter_is_refused(make: Any) -> None:
    w = make([make_advice(janela={"botao": 2, "nome": "Oferta", "motivo": "loja"})])
    w.market.unknown_modals = (coliseum_like(),)
    w.market.unknown_since = w.clock.now
    await w.runner.tick()
    assert w.rules.learned() == ()
    assert any("sem regra" in m and "segue parado" in m for m in events(w))


async def test_failed_call_is_recorded_with_its_cost(make: Any) -> None:
    failed = CallResult(None, "resposta interrompida (max_tokens)", "claude-opus-5-5", "xhigh",
                        6000, 32_000, 0, 0, 120_000, 0.66, "req_2", "max_tokens")  # fmt: skip
    w = make([failed])
    await w.runner.ask("Teste")
    await w.runner.tick()
    call = w.ledger.llm_calls(1)[0]
    assert call["status"] == "erro" and call["error"].startswith("resposta interrompida")
    assert w.ledger.llm_cost_since(0) == pytest.approx(0.66)
    assert w.runner.state.state == "erro"
    status = w.runner.status()
    assert status["cost"]["day"] == pytest.approx(0.66) and status["cost"]["day_cap"] == 2.30


async def test_owner_actions_do_not_wait_for_a_call_in_flight(make: Any) -> None:
    # A chamada ao Claude leva minutos: "Desfazer ajustes" no painel não fica esperando por ela.
    gate = asyncio.Event()

    @dataclass
    class SlowAdvisor:
        model: str = "claude-opus-5-5"
        effort: str = "xhigh"

        def has_key(self) -> bool:
            return True

        async def advise(self, system: str, prompt: str) -> CallResult:
            await gate.wait()
            return CallResult(make_advice(), None, self.model, self.effort)

    w = make()
    w.runner._advisor = SlowAdvisor()
    await w.runner.ask("Demora?")
    call = asyncio.create_task(w.runner.tick())
    await asyncio.sleep(0.05)
    assert w.runner.state.state == "chamando"
    assert await asyncio.wait_for(w.runner.reset(), timeout=2) == 0
    gate.set()
    await asyncio.wait_for(call, timeout=2)
    assert w.ledger.llm_calls(1)[0]["category"] == "pergunta"
