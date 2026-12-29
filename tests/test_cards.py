"""A rotina das cartas (20/12): o alvo, o plano das fusões e a sessão com um painel de mentira que
segue as regras do jogo (3 cartas da mesma raridade, materiais de área até 50 abaixo da principal,
a principal fica na falha; a carta equipada sai da sombra para fundir e volta)."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.routines.cards import (
    CHECK_S,
    MAX_FUSIONS,
    MAX_REFUSED,
    CardRunner,
    Fusion,
    need_text,
    pick_target,
    plan,
)
from app.routines.cards_ui import Card, CardsUI, Fused, Read, Result, Screen, Shadow
from app.routines.flags import FlagStore
from app.state import StateStore

# Os níveis de área lidos no Álbum em 20/12 (vaga 1).
AREAS = {
    "Aranha de Pedra": 40, "Rato Sombrio": 145, "Cavaleiro Demoníaco": 235, "Formiga-Soldado": 270,
    "Demônio da Corte": 320, "Centopeia das Areias": 325, "Mastim de Magma": 380,
    "Enguia da Aurora": 460, "Gárgula de Enxofre": 460, "Espectro da Nevasca": 465,
    "Naga das Cinzas": 470, "Golem de Escória": 475, "Urso do Permafrost": 475,
    "Cervo Astral": 485, "Guardião de Mármore": 490, "Relojoeiro Celeste": 495,
    "Verme Ancestral": 500, "Oráculo Escamado": 505, "Serpe da Tempestade": 510,
    "Tartaruga-Dragão": 515, "Draconato Guardião": 520, "Verdugo Acorrentado": 535,
    "Colosso Oco": 540,
}  # fmt: skip

# As sombras da vaga 1 em 20/12 (ATK próprio de cada uma).
SHADOWS = [
    Shadow("Cavaleiro Demoníaco", 3, "ATK", 266797),
    Shadow("Formiga-Soldado", 3, "ATK", 292855),
    Shadow("Demônio da Corte", 2, "DEF", 136083),
    Shadow("Centopeia das Areias", 3, "ATK", 180348),
    Shadow("Mastim de Magma", 4, "ATK", 163453),
    Shadow("Aranha de Pedra", -1, "", 203305),
    Shadow("Cervo Astral", 3, "ATK", 105741),
]


def test_without_a_choice_the_lowest_attack_card_goes_first_the_strongest_shadow_on_a_tie() -> None:
    # Quatro épicas de ATK: a Formiga tem mais ATK próprio (o mesmo % rende mais). O Demônio é
    # raro, mas de DEF: fora da escolha automática.
    target, why = pick_target(SHADOWS, "")
    assert target is not None and target.species == "Formiga-Soldado" and why == ""
    lower = [*SHADOWS, Shadow("Mastim de Magma", 1, "ATK", 10)]
    assert pick_target(lower[-1:] + SHADOWS[:2], "")[0] == lower[-1]


def test_the_chosen_shadow_wins_even_with_another_attribute() -> None:
    assert pick_target(SHADOWS, "Demônio da Corte")[0] == SHADOWS[2]
    assert pick_target(SHADOWS, "Mastim de Magma")[0] == SHADOWS[4]
    assert pick_target(SHADOWS, "Aranha de Pedra") == (None, "Aranha de Pedra está sem carta na "
                                                       "sombra")  # fmt: skip
    none, why = pick_target(SHADOWS, "Rei da Ruína")
    assert none is None and "não apareceu" in why
    top = [Shadow("Formiga-Soldado", 6, "ATK", 1)]
    assert pick_target(top, "Formiga-Soldado") == (None, "a carta de Formiga-Soldado já é Absoluto")
    assert pick_target(top, "") == (None, "nenhuma carta de ATK equipada para subir")


def test_two_free_cards_of_the_target_rarity_try_the_upgrade_with_the_lowest_areas() -> None:
    free = [Card("Guardião de Mármore", 3, "ATK"), Card("Enguia da Aurora", 3, "DEF"),
            Card("Colosso Oco", 3, "VIDA"), Card("Rato Sombrio", 3, "ATK"),
            Card("Formiga-Soldado", 3, "VIDA")]  # fmt: skip
    step = plan(SHADOWS[1], free, AREAS, SHADOWS)
    # Rato Sombrio (145) fica abaixo da área 220 que a Formiga aceita; a Formiga livre é da sombra.
    mats = (Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK"))
    assert step == Fusion(Card("Formiga-Soldado", 3, "ATK"), mats, True)


def test_without_the_two_materials_the_lower_cards_go_up_three_by_three() -> None:
    free = [Card("Enguia da Aurora", 3, "ATK"), Card("Verdugo Acorrentado", 2, "DEF", qty=2),
            Card("Rato Sombrio", 1, "VIDA"), Card("Colosso Oco", 1, "ATK"),
            Card("Gárgula de Enxofre", 1, "DEF")]  # fmt: skip
    # Só 2 raras: as incomuns sobem primeiro. A principal é a de área mais baixa que ainda serve
    # para a Formiga (Gárgula 460; o Rato, 145, não serve). Os materiais aceitos pela Gárgula (área
    # 410+): o Colosso, e o Rato fica de fora; só 2 cartas, nada a fundir na incomum.
    assert plan(SHADOWS[1], free, AREAS, SHADOWS) is None
    free.append(Card("Urso do Permafrost", 1, "ATK"))
    step = plan(SHADOWS[1], free, AREAS, SHADOWS)
    assert step == Fusion(Card("Gárgula de Enxofre", 1, "DEF"),
                          (Card("Urso do Permafrost", 1, "ATK"), Card("Colosso Oco", 1, "ATK")),
                          False)  # fmt: skip
    # Pilha de 3 de uma carta só: principal e os dois materiais dela.
    step = plan(SHADOWS[1], [Card("Serpe da Tempestade", 0, "ATK", qty=3)], AREAS, SHADOWS)
    assert step is not None and not step.upgrade
    assert step.materials == (Card("Serpe da Tempestade", 0, "ATK"),) * 2


def test_the_cheap_target_takes_low_area_cards_and_the_panel_text() -> None:
    aranha = Shadow("Aranha de Pedra", 0, "ATK", 203305)
    free = [Card("Rato Sombrio", 0, "VIDA"), Card("Colosso Oco", 0, "DEF")]
    shadows = [aranha, *SHADOWS[:2]]
    # Aranha (área 40): tudo serve; o Rato vai primeiro (área mais baixa).
    step = plan(aranha, free, AREAS, shadows)
    assert step is not None and step.upgrade
    assert step.materials == (Card("Rato Sombrio", 0, "VIDA"), Card("Colosso Oco", 0, "DEF"))
    assert need_text(SHADOWS[1], free, AREAS, SHADOWS) == "0 de 2 épicas livres (área Nv 220+)"
    assert need_text(aranha, free[:1], AREAS, shadows) == "1 de 2 comuns livres (área Nv 1+)"
    # Espécie sem área lida: nada a planejar (o Álbum lê antes).
    assert plan(SHADOWS[1], free, {}, SHADOWS) is None


# --- a sessão ------------------------------------------------------------------------------------


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeSlot:
    phase: Phase = Phase.JOGANDO
    viewers: int = 0


@dataclass
class Panel:
    """O painel de mentira: sombras, cartas livres, a garantia por passagem e o sorteio."""

    shadows: dict[str, Shadow]
    free: Counter[Card]
    outcomes: list[bool] = field(default_factory=list)
    passes: dict[int, int] = field(default_factory=dict)
    screen_seq: list[Screen] = field(default_factory=list)
    clear_closes: bool = True
    equip_fails: int = 0
    calls: list[str] = field(default_factory=list)
    area_reads: list[list[str]] = field(default_factory=list)
    areas_per_look: int = 100
    locked: set[Card] = field(default_factory=set)  # livres na leitura, fora do altar

    async def screen(self) -> Screen:
        return self.screen_seq.pop(0) if self.screen_seq else Screen()

    async def clear(self) -> Result:
        self.calls.append("clear")
        if self.clear_closes:
            self.screen_seq.clear()
        return Result(True, "", ("fechou Jornal",))

    async def read(self) -> Read:
        self.calls.append("read")
        free = [Card(c.species, c.rank, c.attr, n) for c, n in self.free.items() if n > 0]
        # O painel mostra a garantia das passagens que têm carta livre (a principal de mentira).
        seen = {c.rank: (self.passes.get(c.rank, 0), 10) for c in free}
        return Read(Result(True), list(self.shadows.values()), free, seen)

    async def areas(self, names: list[str]) -> tuple[Result, dict[str, int]]:
        self.area_reads.append(names)
        shown = names[: self.areas_per_look]  # o prazo de uma busca não alcança todas
        return Result(True), {n: AREAS.get(n, 0) for n in shown}

    async def fuse(self, principal: Card, materials: tuple[Card, Card]) -> Fused:
        need = Counter([principal, *materials])
        assert len({c.rank for c in need}) == 1, need
        for m in materials:
            if m in self.locked or self.free[m] < need[m]:
                self.calls.append(f"recusa:{m.species}:{m.rank}")
                return Fused(False, "sem_material", refused=m)
        for c, n in need.items():
            assert self.free[c] >= n, f"sem {c}"
        for m in materials:
            assert AREAS[m.species] >= AREAS[principal.species] - 50, m
        rank = principal.rank
        fails = self.passes.get(rank, 0)
        up = self.outcomes.pop(0) if self.outcomes else True
        up = up or fails + 1 >= 10
        for m in materials:
            self.free[m] -= 1
        if up:
            self.free[principal] -= 1
            self.free[Card(principal.species, rank + 1, principal.attr)] += 1
            self.passes[rank] = 0
        else:
            self.passes[rank] = fails + 1
        self.calls.append(f"fuse:{principal.species}:{rank}:{'ok' if up else 'falha'}")
        return Fused(True, "ok" if up else "falha", (80, 75, 70, 30, 20, 10)[rank], "", fails,
                     fails + 1, 10)  # fmt: skip

    async def unequip(self, species: str) -> Result:
        s = self.shadows[species]
        self.calls.append(f"remover:{species}")
        if s.card:
            self.free[Card(species, s.rank, s.attr)] += 1
            self.shadows[species] = Shadow(species, -1, "", s.atk)
        return Result(True)

    async def equip(self, species: str, rank: int, attr: str) -> Result:
        self.calls.append(f"equipar:{species}:{rank}:{attr}")
        if self.equip_fails:
            self.equip_fails -= 1
            return Result(False, "nao_entrou")
        c = Card(species, rank, attr)
        if self.free[c] <= 0:
            return Result(False, "sem_essa_carta")
        self.free[c] -= 1
        old = self.shadows[species]
        self.shadows[species] = Shadow(species, rank, attr, old.atk)
        return Result(True)

    async def close(self) -> Result:
        self.calls.append("fechar")
        return Result(True)


@dataclass
class World:
    runner: CardRunner
    panel: Panel
    flags: FlagStore
    store: StateStore
    clock: Clock
    slot: FakeSlot
    dir: Path
    busy: list[str | None]
    waiting: list[str | None]


def build(tmp_path: Path, free: list[Card], *, flags: str = '{"cards": true}',
          shadows: list[Shadow] | None = None, **panel: Any) -> World:  # fmt: skip
    settings = Settings(
        market_emails="mear.mind@gmail.com", market_game_users="Mear", market_mode="live",
        data_dir=tmp_path,
    )  # fmt: skip
    clock = Clock()
    feed = MarketFeed(clock)
    feed.view.hunter = "mear"
    store = StateStore(tmp_path / "state.json")
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "routines.json").write_text(flags, encoding="utf-8")
    store_flags = FlagStore(tmp_path / "routines.json")
    store_flags.load()
    p = Panel({s.species: s for s in (shadows or SHADOWS)}, Counter(), **panel)
    for c in free:
        p.free[Card(c.species, c.rank, c.attr)] += c.qty
    slot = FakeSlot()
    busy: list[str | None] = [None]
    waiting: list[str | None] = [None]
    runner = CardRunner(settings, None, slot, store, feed, store_flags, asyncio.Lock(),
                        path=tmp_path / "cards.json", clock=clock, ui=p,
                        busy_with=lambda: busy[0], wait_with=lambda: waiting[0])  # fmt: skip
    return World(runner, p, store_flags, store, clock, slot, tmp_path, busy, waiting)


def events(w: World) -> list[str]:
    return [e.message for e in reversed(w.store.events(100))]


async def test_the_formiga_goes_up_and_comes_back_to_its_shadow(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")])
    delay = await w.runner.tick()
    assert w.panel.calls[:3] == ["read", "remover:Formiga-Soldado", "fuse:Formiga-Soldado:3:ok"]
    assert w.panel.calls[3] == "equipar:Formiga-Soldado:4:ATK"
    assert w.panel.calls[-1] == "fechar"
    assert w.panel.shadows["Formiga-Soldado"].rank == 4
    assert "Cartas: Formiga-Soldado subiu para Lendário (ATK, 30%)" in events(w)
    # A próxima alvo é a Cavaleiro (épica de mais ATK depois da Formiga): sem materiais, o processo
    # acabou e a chave desligou sozinha (dono, 20/12: "a flag vai desligar sozinha quando o bot
    # acabar"), com o motivo no painel.
    st = w.runner.status()
    assert st["state"] == "parado" and st["target"] == "Cavaleiro Demoníaco"
    assert st["need"] == "0 de 2 épicas livres (área Nv 185+)"
    assert not w.flags.flags.cards
    assert st["reason"].startswith("acabou às ")
    assert st["reason"].endswith(": Cavaleiro Demoníaco: 0 de 2 épicas livres (área Nv 185+)")
    assert st["ended"] == st["reason"]
    assert events(w)[-1] == ("Cartas: acabou (Cavaleiro Demoníaco: 0 de 2 épicas livres (área Nv "
                             "185+)); chave desligada sozinha")  # fmt: skip
    row = next(r for r in st["shadows"] if r["species"] == "Formiga-Soldado")
    assert (row["rank_name"], row["tries"]) == ("Lendário", 0)
    assert (row["tries_all"], row["ups_all"]) == (1, 1)
    assert row["passage"] == "Lendário → Monarca"
    saved = json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))
    assert saved["tries"] == {"Formiga-Soldado": {"3": [1, 1]}} and saved["pending"] is None
    assert saved["areas"]["Formiga-Soldado"] == 270 and len(saved["shadows"]) == 7
    assert delay == 60.0 and st["next_at"] == ""
    # Desligada, não olha mais; o motivo do fim fica até religar.
    w.panel.calls.clear()
    w.clock.now += CHECK_S
    assert await w.runner.tick() == 60.0 and w.panel.calls == []
    assert w.runner.status()["reason"] == st["ended"]
    await w.flags.set(cards=True)
    await w.runner.tick()
    assert w.panel.calls[0] == "read" and not w.flags.flags.cards


async def test_a_failed_try_puts_the_same_card_back_and_counts_the_guarantee(
    tmp_path: Path,
) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Enguia da Aurora", 3, "ATK")],
              outcomes=[False], passes={3: 3})  # fmt: skip
    await w.runner.tick()
    assert "equipar:Formiga-Soldado:3:ATK" in w.panel.calls
    assert w.panel.shadows["Formiga-Soldado"].rank == 3
    assert ("Cartas: Formiga-Soldado ficou no Épico (falhou com 30%; Épico → Lendário: próxima é "
            "a tentativa 5 de 10)") in events(w)  # fmt: skip
    row = next(r for r in w.runner.status()["shadows"] if r["species"] == "Formiga-Soldado")
    assert (row["tries"], row["ups"]) == (1, 0)
    assert row["guarantee"] == "próxima é a tentativa 5 de 10"
    assert (row["next_try"], row["of"]) == (5, 10)
    # As outras épicas mostram a mesma garantia: ela é da passagem, não da carta.
    other = next(r for r in w.runner.status()["shadows"] if r["species"] == "Cervo Astral")
    assert other["guarantee"] == "próxima é a tentativa 5 de 10" and other["tries"] == 0


async def test_lower_cards_go_up_until_the_try_and_the_chosen_shadow_is_used(
    tmp_path: Path,
) -> None:
    # Seis raras e a escolha no painel: Cervo Astral (área 485; materiais 435+). O Rato (145) não
    # serve para o Cervo e fica.
    free = [Card("Colosso Oco", 2, "DEF", qty=3), Card("Verme Ancestral", 2, "VIDA", qty=3),
            Card("Rato Sombrio", 2, "ATK")]  # fmt: skip
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              outcomes=[True, True, False])  # fmt: skip
    await w.runner.tick()
    fuses = [c for c in w.panel.calls if c.startswith("fuse")]
    assert fuses == ["fuse:Verme Ancestral:2:ok", "fuse:Colosso Oco:2:ok",
                     "fuse:Cervo Astral:3:falha"]  # fmt: skip
    assert w.panel.shadows["Cervo Astral"].rank == 3
    assert w.panel.free[Card("Rato Sombrio", 2, "ATK")] == 1
    assert "Cartas: 3 fusões nesta olhada (2 subiram): 2 de raras" in events(w)
    assert w.runner.status()["fusions"] == 3 and w.runner.status()["ups"] == 2


async def test_the_book_is_not_read_again_after_each_lower_fusion(tmp_path: Path) -> None:
    # 29/12: reler o livro a cada fusão custava mais que a fusão. A conta das cartas livres fica no
    # keeper, e o livro é relido só depois da tentativa da sombra e antes de dizer que acabou.
    free = [Card("Colosso Oco", 2, "DEF", qty=4), Card("Verme Ancestral", 2, "VIDA", qty=5)]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              outcomes=[False, True, True, True, False])  # fmt: skip
    await w.runner.tick()
    steps = [c.split(":")[0] for c in w.panel.calls]
    # Cinco fusões entre livres ou da sombra, na conta certa: o jogo de mentira recusa carta que
    # não existe.
    assert steps.count("fuse") >= 4
    first = steps.index("fuse")
    assert steps[:first].count("read") == 1
    lower = [i for i, c in enumerate(w.panel.calls) if c.startswith("fuse:") and ":2:" in c]
    assert "read" not in steps[lower[0] : lower[2]]
    assert steps[-2:] == ["read", "fechar"]  # a última leitura é do jogo, não da conta
    assert w.runner.status()["state"] == "parado" and not w.flags.flags.cards


async def test_a_card_the_count_did_not_know_is_still_used(tmp_path: Path) -> None:
    # Uma carta que chegou durante o processo: a releitura do fim a encontra e segue fundindo.
    free = [Card("Colosso Oco", 2, "DEF", qty=3)]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}')
    fuse = w.panel.fuse

    async def drops(principal: Card, materials: tuple[Card, Card]) -> Any:
        if not [c for c in w.panel.calls if c.startswith("fuse")]:
            w.panel.free[Card("Verme Ancestral", 2, "VIDA")] += 3
        return await fuse(principal, materials)

    w.panel.fuse = drops  # type: ignore[method-assign]
    await w.runner.tick()
    fuses = [c for c in w.panel.calls if c.startswith("fuse")]
    assert fuses[:2] == ["fuse:Colosso Oco:2:ok", "fuse:Verme Ancestral:2:ok"]
    assert fuses[2].startswith("fuse:Cervo Astral:3")


async def test_a_locked_card_stays_out_and_the_process_goes_on(tmp_path: Path) -> None:
    # A lista das livres não mostra o cadeado e o altar não oferece a carta: o processo escolhia a
    # mesma três vezes e se desligava com outras fusões por fazer.
    lock = Card("Verme Ancestral", 2, "VIDA")
    free = [Card(lock.species, 2, "VIDA", qty=2), Card("Colosso Oco", 2, "DEF", qty=3)]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              locked={lock})  # fmt: skip
    await w.runner.tick()
    assert "fuse:Colosso Oco:2:ok" in w.panel.calls
    assert w.panel.calls.count("recusa:Verme Ancestral:2") == 1 and w.panel.free[lock] == 2
    assert ("Cartas: o altar não oferece Verme Ancestral (Raro de VIDA; tem cadeado?); fica de "
            "fora desta vez") in events(w)  # fmt: skip
    assert w.runner.status()["state"] == "parado" and not w.flags.flags.cards
    assert events(w)[-1].startswith("Cartas: acabou")


async def test_a_locked_material_of_the_try_puts_the_card_back_first(tmp_path: Path) -> None:
    lock = Card("Enguia da Aurora", 3, "DEF")
    free = [lock, Card("Guardião de Mármore", 3, "ATK", qty=2)]
    w = build(tmp_path, free, locked={lock})
    await w.runner.tick()
    calls = w.panel.calls
    i = calls.index("recusa:Enguia da Aurora:3")
    assert calls[i - 1 : i + 3] == [
        "remover:Formiga-Soldado", "recusa:Enguia da Aurora:3",
        "equipar:Formiga-Soldado:3:ATK", "read",
    ]  # fmt: skip
    assert "fuse:Formiga-Soldado:3:ok" in calls and w.panel.free[lock] == 1
    assert w.panel.shadows["Formiga-Soldado"].rank == 4


async def test_a_card_that_left_during_the_process_only_costs_a_new_read(tmp_path: Path) -> None:
    gone = Card("Verme Ancestral", 2, "VIDA")
    free = [Card("Colosso Oco", 2, "DEF", qty=3), Card(gone.species, 2, "VIDA", qty=3)]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}')
    fuse = w.panel.fuse

    async def leaves(principal: Card, materials: tuple[Card, Card]) -> Any:
        out = await fuse(principal, materials)
        for c in list(w.panel.free):
            if c.rank == 2 and [x for x in w.panel.calls if x.startswith("fuse")] == [
                w.panel.calls[-1]
            ]:
                w.panel.free[c] = min(w.panel.free[c], 1)
        return out

    w.panel.fuse = leaves  # type: ignore[method-assign]
    await w.runner.tick()
    st = w.runner.status()
    assert any(c.startswith("recusa") for c in w.panel.calls)
    assert st["state"] == "parado" and events(w)[-1].startswith("Cartas: acabou")
    assert not [e for e in events(w) if "não oferece" in e]


@pytest.mark.parametrize(
    ("raw", "refused"),
    [
        ({"ok": False, "why": "sem_material"}, True),
        ({"ok": False, "why": "sem_principal"}, True),
        # Cortada pelo prazo, a procura não diz que a carta falta; nem uma fusão feita.
        ({"ok": False, "why": "prazo"}, False),
        ({"ok": True, "why": "falha"}, False),
    ],
)
async def test_only_a_whole_search_refuses_a_card(raw: dict[str, Any], refused: bool) -> None:
    card = Card("Verme Ancestral", 2, "VIDA")

    class Page:
        async def evaluate(self, *_: object) -> dict[str, Any]:
            return {**raw, "refused": card.arg()}

    fused = await CardsUI(Page(), lambda: {}).fuse(card, (card, card))  # type: ignore[arg-type]
    assert fused.refused == (card if refused else None)


async def test_an_altar_that_refuses_everything_is_an_error(tmp_path: Path) -> None:
    names = [n for n, level in AREAS.items() if level >= 435 and n != "Cervo Astral"]
    free = [Card(n, 2, a, qty=2) for n in names for a in ("ATK", "DEF", "VIDA")]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              locked={Card(c.species, 2, c.attr) for c in free})  # fmt: skip
    await w.runner.tick()
    refused = [c for c in w.panel.calls if c.startswith("recusa")]
    assert len(refused) == MAX_REFUSED + 1
    assert not [c for c in w.panel.calls if c.startswith("fuse")]
    assert w.runner.status()["state"] == "erro" and w.flags.flags.cards


async def test_a_species_out_of_the_album_is_searched_once(tmp_path: Path) -> None:
    # 29/12: a cada fusão a busca das espécies que o álbum não mostra gastava o prazo de novo (~60 s
    # dos 97 de cada fusão).
    free = [Card("Colosso Oco", 2, "DEF", qty=5), Card("Boneco de Neve", 1, "ATK")]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              outcomes=[False, True])  # fmt: skip
    await w.runner.tick()
    assert len([c for c in w.panel.calls if c.startswith("fuse")]) >= 2
    assert sum("Boneco de Neve" in names for names in w.panel.area_reads) == 1


async def test_the_areas_that_did_not_fit_in_one_search_go_in_the_next(tmp_path: Path) -> None:
    # Com a página lenta o prazo de uma busca cobria poucas espécies: a do alvo vem primeiro, e o
    # processo não se dá por terminado sem ela.
    free = [Card("Colosso Oco", 2, "DEF", qty=3), Card("Verme Ancestral", 2, "VIDA", qty=3)]
    w = build(tmp_path, free, flags='{"cards": true, "cards_target": "Cervo Astral"}',
              areas_per_look=1)  # fmt: skip
    await w.runner.tick()
    assert w.panel.area_reads[0][0] == "Cervo Astral" and len(w.panel.area_reads) == 3
    assert [c for c in w.panel.calls if c.startswith("fuse")]


async def test_an_empty_shadow_gets_the_attack_card_that_dropped(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Aranha de Pedra", 0, "VIDA"), Card("Aranha de Pedra", 0, "ATK")])
    await w.runner.tick()
    assert w.panel.calls[:2] == ["read", "equipar:Aranha de Pedra:0:ATK"]
    assert w.panel.shadows["Aranha de Pedra"] == Shadow("Aranha de Pedra", 0, "ATK", 203305)
    assert "Cartas: carta Comum de ATK equipada na sombra Aranha de Pedra" in events(w)
    # Agora ela é a mais perto de subir; a Aranha VIDA livre é da sombra e não vira material.
    assert w.runner.status()["target"] == "Aranha de Pedra"
    assert w.runner.status()["need"] == "0 de 2 comuns livres (área Nv 1+)"


async def test_a_card_left_out_of_its_shadow_goes_back_before_the_switch_goes_off(
    tmp_path: Path,
) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")],
              outcomes=[False], equip_fails=1)  # fmt: skip
    await w.runner.tick()
    assert any("ficou fora da sombra" in e for e in events(w))
    # Nada mais a fundir: antes de a chave desligar, a carta volta para a sombra.
    assert w.panel.shadows["Formiga-Soldado"].rank == 3
    assert "Cartas: a carta Épico de Formiga-Soldado voltou para a sombra" in events(w)
    assert not w.flags.flags.cards
    assert json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))["pending"] is None


async def test_a_card_left_out_goes_back_even_with_the_switch_off(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")],
              outcomes=[False], equip_fails=2)  # fmt: skip
    await w.runner.tick()
    # A volta no fim também falhou: o processo para, com a carta anotada.
    assert w.panel.shadows["Formiga-Soldado"].rank == -1 and not w.flags.flags.cards
    assert w.runner.status()["reason"].endswith("; tente ligar de novo")
    saved = json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))
    assert saved["pending"] == {"species": "Formiga-Soldado", "attr": "ATK"}
    # Reinício do keeper com a chave desligada: a rotina nova lê o arquivo e só põe a carta de
    # volta, sem fundir nada.
    again = build(tmp_path, [], flags="{}", shadows=list(w.panel.shadows.values()))
    again.panel.free = w.panel.free
    await again.runner.tick()
    assert again.panel.calls == ["read", "equipar:Formiga-Soldado:3:ATK", "read", "fechar"]
    assert again.panel.shadows["Formiga-Soldado"].rank == 3
    assert "Cartas: a carta Épico de Formiga-Soldado voltou para a sombra" in events(again)
    assert json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))["pending"] is None
    # As áreas já lidas não voltam ao Álbum.
    assert again.panel.area_reads == []
    again.panel.calls.clear()
    again.clock.now += 400
    await again.runner.tick()
    assert again.panel.calls == []


async def test_the_session_waits_for_the_screen_and_never_answers_afk(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")])
    w.slot.viewers = 1
    await w.runner.tick()
    assert w.panel.calls == [] and w.runner.status()["state"] == "esperando"
    assert w.runner.status()["reason"] == "alguém na tela remota; as cartas esperam"
    w.slot.viewers = 0
    # As masmorras terminando a viagem que estava no meio: espera.
    w.waiting[0] = "masmorras terminando a viagem"
    await w.runner.tick()
    assert w.panel.calls == [] and w.flags.flags.cards
    assert w.runner.status()["reason"] == "masmorras terminando a viagem; as cartas esperam"
    w.waiting[0] = None
    # Janela que não fecha: espera sem fundir (e conta como espera).
    w.panel.clear_closes = False
    w.panel.screen_seq = [Screen(windows=("INVENTÁRIO",)), Screen(windows=("INVENTÁRIO",))]
    await w.runner.tick()
    assert w.panel.calls == ["clear"]
    assert w.runner.status()["reason"].startswith("janela aberta no jogo (INVENTÁRIO)")
    # A janela que fecha: segue a olhada.
    w.clock.now += 400
    w.panel.calls.clear()
    w.panel.clear_closes = True
    w.panel.screen_seq = [Screen(windows=("JORNAL",))]
    await w.runner.tick()
    assert w.panel.calls[:2] == ["clear", "read"]
    assert "Cartas: janelas do jogo: fechou Jornal" in events(w)


async def test_afk_or_the_hero_in_a_fight_stops_the_process(tmp_path: Path) -> None:
    # Dono, 20/12: "não funciona se o heroi estiver fazendo masmorra ou mina".
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")])
    w.busy[0] = "o herói está na mina"
    await w.runner.tick()
    assert w.panel.calls == [] and not w.flags.flags.cards
    reason = w.runner.status()["reason"]
    assert reason.startswith("parou às ")
    assert reason.endswith(": o herói está na mina; as cartas não funcionam com o herói lá")
    assert events(w)[-1] == ("Cartas: parou (o herói está na mina; as cartas não funcionam com o "
                             "herói lá); chave desligada sozinha")  # fmt: skip
    w.busy[0] = None
    # A tela mostra o herói numa masmorra (o dono pela tela remota): para sem abrir o painel.
    await w.flags.set(cards=True)
    w.panel.screen_seq = [Screen(fight="masmorra")]
    await w.runner.tick()
    assert w.panel.calls == [] and not w.flags.flags.cards
    assert "o herói está numa masmorra" in w.runner.status()["reason"]
    # Luta do Coliseu: espera um minuto e segue.
    await w.flags.set(cards=True)
    w.panel.calls.clear()
    w.panel.screen_seq = [Screen(fight="coliseu")]
    assert await w.runner.tick() == 60.0
    assert (
        w.flags.flags.cards and w.runner.status()["reason"] == "luta do Coliseu; as cartas esperam"
    )
    # AFK: nunca responde, e o processo para.
    w.clock.now += 61
    w.panel.calls.clear()
    w.panel.screen_seq = [Screen(afk=True)]
    await w.runner.tick()
    assert "read" not in w.panel.calls and not w.flags.flags.cards
    assert "AFK" in w.runner.status()["reason"]


async def test_three_waits_in_a_row_stop_the_process(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Enguia da Aurora", 3, "DEF"), Card("Guardião de Mármore", 3, "ATK")],
              clear_closes=False)  # fmt: skip
    for n in range(3):
        w.panel.screen_seq = [Screen(windows=("INVENTÁRIO",)), Screen(windows=("INVENTÁRIO",))]
        await w.runner.tick()
        assert w.flags.flags.cards is (n < 2)
        w.clock.now += 400
    assert w.runner.status()["reason"].endswith("(3 vezes seguidas)")
    assert "fuse" not in " ".join(w.panel.calls)


async def test_the_process_keeps_the_market_and_the_hero_routines_waiting(
    tmp_path: Path,
) -> None:
    w = build(tmp_path, [Card("Colosso Oco", 0, "DEF", qty=3 * (MAX_FUSIONS + 5))],
              shadows=[Shadow("Formiga-Soldado", 3, "ATK", 1)])  # fmt: skip
    assert w.runner.pause_reason() == "pausado: o keeper está fundindo cartas"
    assert w.runner.busy_reason() == "o keeper está fundindo cartas"
    await w.runner.tick()  # para no teto da olhada e continua em 1 min
    assert w.flags.flags.cards and w.runner.busy_reason() is not None
    w.clock.now += 61
    await w.runner.tick()
    assert not w.flags.flags.cards
    assert w.runner.pause_reason() is None and w.runner.busy_reason() is None
    # O keeper fora do jogo: nada pausa (as outras rotinas também esperam o jogo).
    await w.flags.set(cards=True)
    w.slot.phase = Phase.RECONECTANDO
    assert w.runner.busy_reason() is None


async def test_switching_off_stops_and_switching_on_or_choosing_looks_right_away(
    tmp_path: Path,
) -> None:
    w = build(tmp_path, [Card("Colosso Oco", 0, "DEF", qty=3 * (MAX_FUSIONS + 5))],
              flags="{}", shadows=[Shadow("Formiga-Soldado", 3, "ATK", 1)])  # fmt: skip
    await w.runner.tick()
    assert w.panel.calls == [] and w.runner.status()["state"] == "parado"
    assert w.runner.status()["reason"] == "chave Cartas desligada no painel"
    await w.flags.set(cards=True)
    await w.runner.tick()
    assert w.panel.calls[0] == "read" and w.flags.flags.cards  # parou no teto da olhada
    w.panel.calls.clear()
    await w.runner.tick()
    assert w.panel.calls == []  # dentro do minuto
    await w.flags.set(cards_target="Formiga-Soldado")
    await w.runner.tick()
    assert w.panel.calls[0] == "read" and w.runner.status()["target"] == "Formiga-Soldado"
    # Desligou no painel no meio: a olhada seguinte não funde.
    await w.flags.set(cards=False)
    w.panel.calls.clear()
    w.clock.now += 61
    await w.runner.tick()
    assert w.panel.calls == []


async def test_a_long_look_stops_at_the_ceiling_and_comes_back_soon(tmp_path: Path) -> None:
    w = build(tmp_path, [Card("Colosso Oco", 0, "DEF", qty=3 * (MAX_FUSIONS + 5))],
              shadows=[Shadow("Formiga-Soldado", 3, "ATK", 1)])  # fmt: skip
    delay = await w.runner.tick()
    assert sum(c.startswith("fuse") for c in w.panel.calls) == MAX_FUSIONS
    assert w.runner.status()["reason"] == "pausa no teto da olhada; continua em 1 min"
    assert delay == 60.0
    w.clock.now += 61
    await w.runner.tick()
    assert sum(c.startswith("fuse") for c in w.panel.calls) > MAX_FUSIONS


@pytest.mark.parametrize("raw", ['{"cards_target": 3}', '{"cards_target": "' + "x" * 61 + '"}'])
def test_an_odd_choice_in_the_file_means_the_closest(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "routines.json"
    path.write_text(raw, encoding="utf-8")
    store = FlagStore(path)
    store.load()
    assert store.flags.cards_target == "" and store.flags.cards is False


async def test_the_cards_switch_and_choice_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    store = FlagStore(path)
    store.load()
    after = await store.set(cards=True, cards_target="  Formiga-Soldado ")
    assert after.cards and after.cards_target == "Formiga-Soldado"
    again = FlagStore(path)
    again.load()
    assert again.flags.cards and again.flags.cards_target == "Formiga-Soldado"
    assert (await again.set(cards_target="")).cards_target == ""
