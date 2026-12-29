"""O livro das cartas (cliente de 28/12) no node, com um livro de mentira: a leitura das sombras e das
cartas livres, a conferência do altar antes de fundir, e tirar e pôr a carta de uma sombra. Fundir
não tem volta, por isso cada recusa confere também que nada foi clicado e que o altar ficou limpo."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.routines import cards_ui
from tests.mini_dom import NODE, START_MS, on_screen

pytestmark = pytest.mark.skipif(NODE is None, reason="node não instalado")

# O livro: as abas em cima, o palco à esquerda (`.lvPag.e`) e a lista à direita (`.lvPag.d`). Cada
# carta é uma `.lvCarta.r<raridade>` coberta por um `.lvToque`, que diz tudo no rótulo. No altar, a 1ª
# carta clicada é a principal e as seguintes são os materiais; clicar na principal limpa tudo.
_BOOK = r"""
globalThis.asWritten = true;
const RANKS = ['Comum', 'Incomum', 'Raro', 'Épico', 'Lendário'];
const state = {tab: 'album', altar: [], result: 'Ok', passage: 'Épico ', blocked: '', late: 0,
  focus: null, sheet: null, chosen: null, other: false};
const pile = (species, rank, attr, qty = 1, mark = '') => ({species, rank, attr, qty, mark});
const bag = [pile('Enguia da Aurora', 3, 'DEF'), pile('Enguia da Aurora', 3, 'ATK'),
  pile('Formiga-Soldado', 3, 'ATK', 1, 'sombra'), pile('Formiga-Soldado', 3, 'ATK'),
  pile('Guardião de Mármore', 3, 'ATK', 1, 'trava'), pile('Draconato Guardião', 1, 'VIDA', 2)];
const team = [{species: 'Formiga-Soldado', atk: '292.855', card: pile('Formiga-Soldado', 3, 'ATK')},
  {species: 'Aranha de Pedra', atk: '203.305', card: null}];
const text = (p, qty) => p.species + ', ' + RANKS[p.rank] + ', +9% ' + p.attr
  + (qty > 1 ? ', \u00d7' + qty : '');
function card(p, qty, onclick) {
  const over = Object.assign(el('button.lvToque'), {onclick, attrs: {'aria-label': text(p, qty)}});
  const c = el('div.lvCarta.r' + p.rank, over);
  if (p.mark) { const m = el('i.lvMarca'); m.dataset.m = p.mark; c.append(m); }
  return c;
}
const left = el('div.lvPag.e'), right = el('div.lvPag.d');
const big = (label, on, onclick) => {
  const b = Object.assign(el('button.lvBt.grande', el('b', label)), {onclick});
  if (!on) b.attrs['aria-disabled'] = 'true';
  return el('div.lvBase', b);
};
const used = (p) => state.altar.filter((x) => x === p).length;
function fuse() {
  log.push('fundiu:' + state.altar.map((p) => p.species + ' ' + p.attr).join(' + '));
  const film = el('div.ctCine.ctCine' + state.result,
    btn('.ctCineBtn', 'Continuar', () => { film.remove(); state.altar = []; draw(); }));
  if (state.result) body.append(film);
}
function altar() {
  const [head, ...mats] = state.altar;
  const slot = (cls, p, onclick) => el('div.lvLugar.' + cls, ...(p ? [card(p, 1, onclick)] : []));
  const wipe = () => { log.push('limpou'); state.altar = []; draw(); };
  const full = state.altar.length === 3;
  left.replace(el('div.lvAltar', slot('pri', head, wipe), slot('mat', mats[0]), slot('mat', mats[1])),
    big(state.blocked || (full ? 'Fundir' : 'Escolha as cartas'), full && !state.blocked, fuse));
  right.replace(el('div.lvLista', ...bag.filter((p) => used(p) < p.qty)
    .map((p) => card(p, p.qty - used(p), () => {
      if (p.mark || state.altar.length > 2) return;
      state.altar.push(state.altar.length === 1 && state.other ? bag[0] : p);
      draw();
    }))), ...(full ? [el('div.lvFCasos', el('b.num', '30%'),
      el('p.lvFPassa', state.passage, el('em', 'Lendário')),
      el('p.lvFTentativa', 'Tentativa 5 de 10. A 10ª é garantida.'))] : []));
}
function shadows() {
  const now = team.find((s) => s.species === state.focus) || team[0];
  if (state.sheet) {
    const fit = bag.filter((p) => p.species === now.species && !p.mark);
    left.replace(el('figure' + (state.chosen ? '.nova' : ''), ...(state.chosen ? [card(state.chosen, 1)] : [])),
      big('Equipar', !!state.chosen, () => {
        log.push('equipou:' + text(state.chosen, 1));
        now.card = state.chosen; state.sheet = null; draw();
      }));
    right.replace(el('div.lvTitulo', el('p.acima', 'Carta para'), el('h2', now.species)),
      el('div.lvLista', ...fit.map((p) => card(p, p.qty, () => { state.chosen = p; draw(); }))));
    return;
  }
  const drop = Object.assign(btn('.lvTira', '', () => {
    log.push('tirou:' + now.species);
    now.card = null;
    draw();
  }), {attrs: {'aria-label': 'Tirar a carta de ' + now.species}});
  const own = Object.assign(el('span', 'ATK'), {attrs: {'aria-label': 'ATK ' + now.atk}});
  left.replace(el('div.lvHeroi', ...(now.card ? [card(now.card, 1), drop] : [])),
    el('div.lvUPlaca', el('div.lvUCab', el('b', now.species)), el('p.lvURank', 'General. Nv 300'),
      el('div.lvUNums', own)),
    big(now.card ? 'Trocar carta' : 'Equipar carta', true, () => {
      if (!now.card) { state.sheet = now; state.chosen = null; draw(); }
    }));
  right.replace(el('div.lvTituloLado', btn('.lvEscolha.on', 'Time', () => {})), ...team.map((s) =>
    btn('.lvUQuadro' + (s.card ? '.tem' : '') + (s === now ? '.on' : ''), '', () => {
      state.focus = s.species;
      draw();
    })).map((t, k) => { t.append(el('b', team[k].species), el('i', 'Nv 300')); return t; }));
}
const tabs = ['album', 'cartas', 'fusao', 'equipadas'].map((id) => {
  const t = btn('.lvAba', id, () => { state.tab = id; state.sheet = null; draw(); });
  t.dataset.aba = id;
  return t;
});
function draw() {
  for (const t of tabs) t.set[t.dataset.aba === state.tab ? 'add' : 'delete']('on');
  if (state.tab === 'fusao') altar(); else if (state.tab === 'equipadas') shadows();
  else { left.replace(); right.replace(); }
}
body.append(el('div.slWin.slPanel-cartas', el('div.lvLivro.duplo', el('div.lvTopo', ...tabs), left, right)));
draw();
"""


def card(species: str, rank: int = 3, attr: str = "ATK") -> dict[str, Any]:
    return {"species": species, "rank": rank, "attr": attr}


ANT = card("Formiga-Soldado")
EELS = [card("Enguia da Aurora"), card("Enguia da Aurora", attr="DEF")]


def _fuse(tmp_path: Path, setup: str = "", **more: object) -> dict[str, Any]:
    arg = {"principal": ANT, "materials": EELS, **more}
    return on_screen(tmp_path, _BOOK + setup, cards_ui.FUSE_JS, arg, "state.altar.length")


def test_the_altar_fuses_exactly_the_three_cards_asked(tmp_path: Path) -> None:
    out = _fuse(tmp_path)
    # Nem a Formiga que está numa sombra, nem a Enguia do outro atributo duas vezes.
    assert out["log"] == [
        "fundiu:Formiga-Soldado ATK + Enguia da Aurora ATK + Enguia da Aurora DEF"
    ]
    assert out["r"]["ok"] is True and out["r"]["why"] == "ok"
    assert out["r"]["info"] == {"chance": 30, "passage": "ÉPICO → LENDÁRIO", "fails": 4,
                                "attempt": 5, "of": 10}  # fmt: skip
    # A fusão que falha é um resultado, não um erro.
    out = _fuse(tmp_path, "state.result = 'Falha';")
    assert (out["r"]["ok"], out["r"]["why"]) == (True, "falha")


@pytest.mark.parametrize(
    ("setup", "more", "why"),
    [
        ("", {"principal": card("Colosso Oco")}, "sem_principal"),
        ("", {"materials": [EELS[0], EELS[0]]}, "sem_material"),  # só há uma dela
        ("", {"materials": [EELS[0], card("Guardião de Mármore")]}, "sem_material"),  # cadeado
        ("state.passage = 'Raro ';", {}, "altar_diferente"),
        # O jogo põe no altar outra carta que não a clicada.
        ("state.other = true; bag[0].qty = 2;", {}, "altar_diferente"),
        ("state.blocked = 'Bolsa cheia: libere 1 espaço';", {}, "sem_fundir"),
        ("", {"until": START_MS - 1}, "prazo"),
        ("", {"until": START_MS + 700}, "prazo"),  # acaba com as três no altar
    ],
)
def test_an_altar_that_is_not_the_one_asked_never_fuses(
    tmp_path: Path, setup: str, more: dict[str, object], why: str
) -> None:
    out = _fuse(tmp_path, setup, **more)
    assert (out["r"]["ok"], out["r"]["why"]) == (False, why)
    if why in ("sem_principal", "sem_material"):
        assert out["r"]["refused"]["species"]  # o processo a deixa de fora da sessão
    assert not [x for x in out["log"] if x.startswith("fundiu")] and out["more"] == 0


def test_a_fusion_without_an_answer_is_not_a_result(tmp_path: Path) -> None:
    out = _fuse(tmp_path, "state.result = '';")
    assert (out["r"]["ok"], out["r"]["why"]) == (False, "sem_resultado")


def test_the_read_takes_each_shadow_and_only_the_free_cards(tmp_path: Path) -> None:
    out = on_screen(tmp_path, _BOOK, cards_ui.READ_JS, {"passes": True}, "state.altar.length")
    r = out["r"]
    assert r["shadows"] == [
        {"species": "Formiga-Soldado", "rank": 3, "attr": "ATK", "atk": 292_855, "level": 300},
        {"species": "Aranha de Pedra", "rank": -1, "attr": "", "atk": 203_305, "level": 300},
    ]
    free = {(c["species"], c["rank"], c["attr"], c["qty"]) for c in r["free"]}
    assert free == {("Enguia da Aurora", 3, "DEF", 1), ("Enguia da Aurora", 3, "ATK", 1),
                    ("Formiga-Soldado", 3, "ATK", 1), ("Draconato Guardião", 1, "VIDA", 2)}  # fmt: skip
    # A garantia só aparece com o altar cheio: monta, lê e limpa, sem fundir.
    assert r["passes"]["3"] == {"fails": 4, "of": 10}
    assert not [x for x in out["log"] if x.startswith("fundiu")] and out["more"] == 0


def test_a_card_leaves_and_enters_only_the_shadow_asked(tmp_path: Path) -> None:
    out = on_screen(tmp_path, _BOOK, cards_ui.UNEQUIP_JS, {"species": "Formiga-Soldado"})
    assert out["r"] == {"ok": True} and out["log"] == ["tirou:Formiga-Soldado"]
    out = on_screen(tmp_path, _BOOK, cards_ui.UNEQUIP_JS, {"species": "Aranha"})
    assert out["r"]["why"] == "sem_sombra" and out["log"] == []

    spiders = "bag.push(pile('Aranha de Pedra', 1, 'DEF'), pile('Aranha de Pedra', 1, 'ATK'));"
    arg: dict[str, object] = {"species": "Aranha de Pedra", "rank": 1, "attr": "ATK"}
    out = on_screen(tmp_path, _BOOK + spiders, cards_ui.EQUIP_JS, arg)
    assert out["r"] == {"ok": True, "rank": 1}
    assert out["log"] == ["equipou:Aranha de Pedra, Incomum, +9% ATK"]
    # Sem a carta exata, nada entra; e a sombra que já tem carta não é tocada.
    out = on_screen(tmp_path, _BOOK + spiders, cards_ui.EQUIP_JS, {**arg, "attr": "VIDA"})
    assert out["r"]["why"] == "sem_essa_carta" and out["log"] == []
    out = on_screen(tmp_path, _BOOK, cards_ui.EQUIP_JS, {**ANT})
    assert out["r"]["why"] == "ocupada" and out["log"] == []
