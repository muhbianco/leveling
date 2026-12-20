"""O altar das cartas no node com um painel de mentira (como visto em 20/12): a principal pedida, os
materiais que o jogo preenche sozinho trocados pelos escolhidos, a conferência antes do FUNDIR e a
animação pulada. A carta como o jogo a desenha (`W` do painel): o nome em `.ctCardNome`, o atributo
no fim de `.ctCardStat` e o `title` que muda com o lugar (no altar, "Tirar do altar"; na folha de
equipar, nenhum)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.routines import cards_ui

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node não instalado")

RANKS = ["COMUM", "INCOMUM", "RARO", "ÉPICO", "LENDÁRIO"]

_ALTAR_DOM = r"""
const log = [];
const RANKS = %RANKS%;
const game = {stacks: [], p: null, m: [null, null], result: 'ok', refuse: [], cine: null};
const box = (on) => ({width: on ? 100 : 0});
globalThis.PointerEvent = class { constructor(type) { this.type = type; } };
const used = (st) => (game.p === st ? 1 : 0) + game.m.filter((x) => x === st).length;
const cardEl = (st, where) => ({
  className: 'ctCard ctR' + st.rank + ' ctEst-livre' + (where === 'slot' ? ' ctSlotCarta' : ''),
  title: where === 'slot' ? 'Tirar do altar'
    : RANKS[st.rank][0] + RANKS[st.rank].slice(1).toLowerCase() + ' · +9% ' + st.attr,
  querySelector: (sel) => {
    if (sel === '.ctCardNome') return {textContent: st.species};
    if (sel === '.ctCardStat') return {lastElementChild: {textContent: st.attr}};
    throw new Error('seletor na carta: ' + sel);
  },
  get innerText() {
    return RANKS[st.rank] + '\n' + st.species + '\n+9%\n' + st.attr
      + (where === 'pick' && st.qty > 1 ? '\n\u00d7' + st.qty : '');
  },
  getBoundingClientRect: () => box(true),
  closest: (sel) => (sel === '.ctMassa' ? null : (sel === 'button' ? 'self' : null)),
  click: () => {
    if (where === 'slot') return;
    if (!game.p) {
      game.p = st;
      log.push('principal:' + st.species);
      // O jogo preenche os materiais sozinho, com o que achar.
      for (const o of game.stacks) {
        for (let i = 0; i < 2; i += 1) {
          const free = game.m.indexOf(null);
          if (free >= 0 && o.rank === st.rank && used(o) < o.qty) game.m[free] = o;
        }
      }
      return;
    }
    const free = game.m.indexOf(null);
    if (free < 0 || used(st) >= st.qty || game.refuse.includes(st.species)) {
      log.push('recusou:' + st.species);
      return;
    }
    game.m[free] = st;
    log.push('material:' + st.species);
  },
});
const slot = (k) => ({
  querySelector: (sel) => {
    if (sel !== '.ctCard') throw new Error('seletor no slot: ' + sel);
    const st = k === 'p' ? game.p : game.m[k];
    if (!st) return null;
    const el = cardEl(st, 'slot');
    el.closest = () => ({click: () => {
      if (k === 'p') { game.p = null; game.m = [null, null]; log.push('limpou_principal'); }
      else { game.m[k] = null; log.push('tirou:' + st.species); }
    }});
    return el;
  },
});
const button = (label, cls, onClick, enabled) => ({
  className: cls, classList: {contains: (c) => cls.split(' ').includes(c)},
  get innerText() { return label; },
  get disabled() { return enabled ? !enabled() : false; },
  getBoundingClientRect: () => box(true),
  click: () => { log.push(label); onClick(); },
});
const tabs = ['ÁLBUM', 'MINHAS CARTAS', 'FUSÃO', 'SOMBRAS'].map((t) => {
  const b = button(t, 'ctAbaBtn', () => { tabs.forEach((x) => { x.on = false; }); b.on = true; });
  b.classList = {contains: (c) => c === 'ctAbaBtn' || (c === 'on' && b.on)};
  return b;
});
tabs[2].on = true;
const limpar = button('Limpar', '', () => { game.p = null; game.m = [null, null]; },
  () => !!game.p);
const fundir = button('FUNDIR · 30%', 'ctBtnFundir', () => {
  game.cine = {cls: ['ctCine', 'ctCineOn'], t: 0, done: false};
}, () => !!game.p && game.m.every(Boolean));
const cont = button('CONTINUAR', 'ctCineBtn', () => {
  const st = game.p;
  for (const m of game.m) m.qty -= 1;
  if (game.result === 'ok') {
    st.qty -= 1;
    game.stacks.push({species: st.species, rank: st.rank + 1, attr: st.attr, qty: 1});
  }
  game.stacks = game.stacks.filter((x) => x.qty > 0);
  game.p = null; game.m = [null, null]; game.cine = null;
});
const cineEl = () => {
  const c = game.cine;
  c.t += 1;
  if (c.t === 3) c.cls.push('ctCineDicaOn');
  return {
    classList: {contains: (k) => c.cls.includes(k)},
    getBoundingClientRect: () => box(true),
    get innerText() { return game.result === 'ok' ? 'SUBIU' : 'A FUSÃO FALHOU'; },
    dispatchEvent: (e) => {
      log.push('pulou');
      if (!c.done) { c.done = true; c.cls.push(game.result === 'ok' ? 'ctCineOk' : 'ctCineFalha'); }
    },
  };
};
const painel = {innerText: 'CHANCE AGORA\n30%\nÉPICO → LENDÁRIO\nBase 30% · 3 falha(s) seguida(s) '
  + 'nesta passagem.\nGARANTIA\nTentativa 4 de 10'};
const win = {
  querySelector: (sel) => {
    if (sel === '.ctAltar-principal') return slot('p');
    if (sel === '.ctAltarM0') return slot(0);
    if (sel === '.ctAltarM1') return slot(1);
    if (sel === '.ctFusaoPainel') return painel;
    if (sel === 'button.ctBtnFundir') return fundir;
    throw new Error('seletor na janela: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button.ctAbaBtn') return tabs;
    if (sel === 'button') return [...tabs, limpar, fundir];
    if (sel === '.ctFusaoEsq button.ctCard.ctEst-livre') {
      return game.stacks.filter((st) => !game.p || st.rank === game.p.rank)
        .map((st) => cardEl(st, 'pick'));
    }
    throw new Error('seletor na janela: ' + sel);
  },
};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-cartas' ? win : null),
  querySelectorAll: (sel) => {
    if (sel === '.ctCine') return game.cine ? [cineEl()] : [];
    if (sel === 'button.ctCineBtn') return game.cine && game.cine.done ? [cont] : [];
    throw new Error('seletor: ' + sel);
  },
};
"""


def _fuse(tmp_path: Path, setup: str, arg: dict[str, Any]) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "altar.js"
    dom = _ALTAR_DOM.replace("%RANKS%", json.dumps(RANKS))
    source.write_text(
        dom + setup + f"\n({cards_ui.FUSE_JS})({json.dumps(arg)}).then((r) => console.log("
        "JSON.stringify({r, log, stacks: game.stacks})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1200:]
    out: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return out


def card(species: str, rank: int, attr: str) -> dict[str, Any]:
    return {"species": species, "rank": rank, "attr": attr}


STACKS = """game.stacks = [
  {species: 'Guardião de Mármore', rank: 3, attr: 'ATK', qty: 1},
  {species: 'Enguia da Aurora', rank: 3, attr: 'DEF', qty: 1},
  {species: 'Enguia da Aurora', rank: 3, attr: 'ATK', qty: 1},
  {species: 'Formiga-Soldado', rank: 3, attr: 'ATK', qty: 1},
  {species: 'Draconato Guardião', rank: 1, attr: 'VIDA', qty: 1},
];"""


def test_the_altar_gets_the_chosen_materials_not_the_ones_the_game_filled(tmp_path: Path) -> None:
    mats = [card("Enguia da Aurora", 3, "ATK"), card("Enguia da Aurora", 3, "DEF")]
    arg = {"principal": card("Formiga-Soldado", 3, "ATK"), "materials": mats}
    out = _fuse(tmp_path, STACKS, arg)
    # O jogo pôs o Guardião e a Enguia DEF; os dois saem e entram os pedidos.
    assert out["log"][:5] == ["principal:Formiga-Soldado", "tirou:Guardião de Mármore",
                              "tirou:Enguia da Aurora", "material:Enguia da Aurora",
                              "material:Enguia da Aurora"]  # fmt: skip
    assert out["log"][5:] == ["FUNDIR · 30%", "pulou", "CONTINUAR"]
    assert out["r"]["ok"] is True and out["r"]["why"] == "ok"
    assert out["r"]["info"] == {"chance": 30, "passage": "ÉPICO → LENDÁRIO", "fails": 3,
                                "attempt": 4, "of": 10}  # fmt: skip
    left = {(s["species"], s["rank"], s["attr"]) for s in out["stacks"]}
    assert left == {("Guardião de Mármore", 3, "ATK"), ("Formiga-Soldado", 4, "ATK"),
                    ("Draconato Guardião", 1, "VIDA")}  # fmt: skip


def test_a_failed_fusion_keeps_the_principal(tmp_path: Path) -> None:
    mats = [card("Guardião de Mármore", 3, "ATK"), card("Enguia da Aurora", 3, "DEF")]
    arg = {"principal": card("Formiga-Soldado", 3, "ATK"), "materials": mats}
    out = _fuse(tmp_path, STACKS + "game.result = 'falha';", arg)
    assert out["r"]["ok"] is True and out["r"]["why"] == "falha"
    left = {(s["species"], s["rank"]) for s in out["stacks"]}
    assert ("Formiga-Soldado", 3) in left and ("Guardião de Mármore", 3) not in left


def test_a_material_the_altar_refuses_clears_it_and_never_fuses(tmp_path: Path) -> None:
    mats = [card("Enguia da Aurora", 3, "ATK"), card("Colosso Oco", 3, "ATK")]
    arg = {"principal": card("Formiga-Soldado", 3, "ATK"), "materials": mats}
    out = _fuse(tmp_path, STACKS, arg)
    assert out["r"] == {"ok": False, "why": "sem_material", "detail": ["Colosso Oco"]}
    assert "FUNDIR · 30%" not in out["log"] and out["log"][-1] == "Limpar"
    arg["materials"][1] = card("Guardião de Mármore", 3, "ATK")
    out = _fuse(tmp_path, STACKS + "game.refuse = ['Guardião de Mármore'];", arg)
    assert out["r"]["why"] == "material_recusado" and "FUNDIR · 30%" not in out["log"]


def test_one_pile_of_three_is_principal_and_both_materials(tmp_path: Path) -> None:
    serpe = card("Serpe da Tempestade", 0, "ATK")
    setup = "game.stacks = [{species: 'Serpe da Tempestade', rank: 0, attr: 'ATK', qty: 3}];"
    out = _fuse(tmp_path, setup, {"principal": serpe, "materials": [serpe, serpe]})
    assert out["r"]["ok"] is True
    assert out["stacks"] == [{"species": "Serpe da Tempestade", "rank": 1, "attr": "ATK", "qty": 1}]


# As sombras como o texto delas saiu na tela em 20/12 (vaga 1).
_SHADOWS_DOM = r"""
const log = [];
const box = (on) => ({width: on ? 100 : 0});
const shadow = (cls, text) => ({className: 'ctSombra ' + cls, innerText: text,
  classList: {contains: (c) => ('ctSombra ' + cls).split(' ').includes(c)}});
const shadows = [
  shadow('ctSombraCom ctB3', 'Formiga-Soldado\nGENERAL\nNv 553\nAceita cartas de Formiga-Soldado\n'
    + 'ÉPICO\nFormiga-Soldado\n+9%\nATK\nATRIBUTOS PRÓPRIOS\nATK\n292.855\n→\n319.212\n+9%\nDEF\n'
    + '5.367\nVIDA\n36.617.559\nÉpico: +9% ATK nesta sombra.\nTrocar\nRemover'),
  shadow('ctSombraCom ctB2', 'Demônio da Corte\nCAVALEIRO DE ELITE\nNv 553\nAceita cartas de '
    + 'Demônio da Corte\nRARO\nDemônio da Corte\n+6,5%\nDEF\nATRIBUTOS PRÓPRIOS\nATK\n'
    + '136.083\nDEF\n5.363\n→\n5.712\n+6,5%\nVIDA\n27.823.257\nRaro: +6,5% DEF nesta sombra.\n'
    + 'Trocar\nRemover'),
  shadow('', 'Aranha de Pedra\nGENERAL\nNv 553\nAceita cartas de Aranha de Pedra\nSem carta\n'
    + 'ATRIBUTOS PRÓPRIOS\nATK\n203.305\nDEF\n5.723\nVIDA\n33.791.984\nNenhuma carta livre de '
    + 'Aranha de Pedra.\nEquipar carta'),
];
const tab = (t) => {
  const b = {innerText: t, on: t === 'ÁLBUM', getBoundingClientRect: () => box(true),
    click: () => { log.push('aba:' + t); tabs.forEach((x) => { x.on = false; }); b.on = true; }};
  b.classList = {contains: (c) => c === 'on' && b.on};
  return b;
};
const tabs = ['ÁLBUM', 'MINHAS CARTAS', 'FUSÃO', 'SOMBRAS'].map(tab);
let principal = null;
const free = [{className: 'ctCard ctR1 ctR-incomum ctEst-livre', title: 'Incomum · +4,5% DEF',
  innerText: 'INCOMUM\nVerdugo Acorrentado\n+4,5%\nDEF\n\u00d73', closest: () => null,
  click: () => { log.push('principal'); principal = 1; }}];
const limpar = {innerText: 'Limpar', get disabled() { return !principal; },
  click: () => { log.push('Limpar'); principal = null; }};
const painel = {get innerText() {
  return principal ? 'CHANCE AGORA\n75%\nINCOMUM → RARO\nBase 75% · 2 falha(s) seguida(s) nesta '
    + 'passagem.\nGARANTIA\nTentativa 3 de 10' : 'CHANCE AGORA\n—';
}};
const win = {
  querySelector: (sel) => {
    if (sel === '.ctAbaBtn, .ctSombra, .ctCard') return tabs[0];
    if (sel === '.ctSombra') return shadows[0];
    if (sel === '.ctFusaoEsq') return {};
    if (sel === '.ctFusaoPainel') return painel;
    throw new Error('seletor na janela: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button.ctAbaBtn') return tabs;
    if (sel === 'button') return [...tabs, limpar];
    if (sel === '.ctSombra') return tabs[3].on ? shadows : [];
    if (sel === '.ctFusaoEsq button.ctCard.ctEst-livre') return tabs[2].on ? free : [];
    throw new Error('seletor na janela: ' + sel);
  },
};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-cartas' ? win : null),
  querySelectorAll: () => [],
};
"""


def test_the_read_takes_rarity_attribute_and_attack_of_each_shadow(tmp_path: Path) -> None:
    assert NODE is not None
    source = tmp_path / "read.js"
    source.write_text(
        _SHADOWS_DOM + f"\n({cards_ui.READ_JS})().then((r) => console.log("
        "JSON.stringify({r, log})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1200:]
    out = json.loads(result.stdout.strip().splitlines()[-1])
    # A garantia da passagem da incomum: a carta vira principal só para ler, e o Limpar desfaz.
    assert out["log"] == ["aba:SOMBRAS", "aba:FUSÃO", "principal", "Limpar"]
    assert out["r"]["passes"] == {"1": {"fails": 2, "of": 10}}
    assert out["r"]["shadows"] == [
        {"species": "Formiga-Soldado", "rank": 3, "attr": "ATK", "atk": 292855, "level": 553},
        {"species": "Demônio da Corte", "rank": 2, "attr": "DEF", "atk": 136083, "level": 553},
        {"species": "Aranha de Pedra", "rank": -1, "attr": "", "atk": 203305, "level": 553},
    ]
    assert out["r"]["free"] == [{"species": "Verdugo Acorrentado", "rank": 1, "attr": "DEF",
                                 "qty": 3}]  # fmt: skip


# A folha "Equipar carta" de uma sombra vazia: as cartas livres da espécie, sem `title` (20/12).
_EQUIP_DOM = r"""
const log = [];
const box = (on) => ({width: on ? 100 : 0});
let equipped = null;
let open = false;
const shadow = {
  get className() { return 'ctSombra' + (equipped ? ' ctSombraCom ctB' + equipped : ''); },
  classList: {contains: (c) => shadow.className.split(' ').includes(c)},
  get innerText() {
    return 'Aranha de Pedra\nGENERAL\nNv 553\n' + (equipped ? 'Trocar' : 'Equipar carta');
  },
  querySelectorAll: () => [{innerText: 'Equipar carta', disabled: false,
    click: () => { log.push('Equipar carta'); open = true; }}],
};
const sheetCard = (rank, attr) => ({
  className: 'ctCard ctR' + rank + ' ctEst-livre', title: '',
  innerText: 'INCOMUM\nAranha de Pedra\n+4,5%\n' + attr + '\nCaverna de Pedra',
  classList: {contains: () => false},
  querySelector: (sel) => {
    if (sel === '.ctCardNome') return {textContent: 'Aranha de Pedra'};
    if (sel === '.ctCardStat') return {lastElementChild: {textContent: attr}};
    throw new Error('seletor na carta: ' + sel);
  },
  click: () => { log.push('escolheu:' + rank + ':' + attr); equipped = rank; open = false; },
});
const cards = [sheetCard(1, 'DEF'), sheetCard(1, 'ATK')];
const sheet = {
  getBoundingClientRect: () => box(true),
  querySelector: (sel) => (sel === '.ctEscolhaGrade' ? {} : null),
  querySelectorAll: (sel) => (sel === 'button.ctCard' ? cards : [...cards]),
};
const sombras = {innerText: 'SOMBRAS',
  classList: {contains: (c) => c === 'ctAbaBtn' || c === 'on'}};
const win = {
  querySelectorAll: (sel) => {
    if (sel === 'button.ctAbaBtn') return [sombras];
    if (sel === '.ctSombra') return [shadow];
    throw new Error('seletor na janela: ' + sel);
  },
};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-cartas' ? win : null),
  querySelectorAll: (sel) => (sel === '.slModal' && open ? [sheet] : []),
};
"""


def test_the_equip_sheet_finds_the_card_without_a_title(tmp_path: Path) -> None:
    assert NODE is not None
    source = tmp_path / "equip.js"
    arg = {"species": "Aranha de Pedra", "rank": 1, "attr": "ATK"}
    source.write_text(
        _EQUIP_DOM + f"\n({cards_ui.EQUIP_JS})({json.dumps(arg)}).then((r) => console.log("
        "JSON.stringify({r, log})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1200:]
    out = json.loads(result.stdout.strip().splitlines()[-1])
    # A de ATK, não a primeira da folha (a de DEF).
    assert out["log"] == ["Equipar carta", "escolheu:1:ATK"]
    assert out["r"] == {"ok": True, "rank": 1}
