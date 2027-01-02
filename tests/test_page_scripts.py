"""Os scripts que rodam na página do jogo são strings Python: um escape errado (`\\n` virando quebra
de linha dentro de uma regex) só aparecia em produção. Aqui cada um passa pelo parser do node
(29/11: o "Reivindicar tudo" novo quebrou três ciclos seguidos por isso)."""

from __future__ import annotations

import json
import subprocess
import warnings
from pathlib import Path
from typing import Any

import pytest

from app.market import modals, ui
from app.routines import cards_ui, dungeon_ui, mine_ui
from tests.mini_dom import NODE, START_MS, on_screen

SCRIPTS = {
    f"{mod.__name__}.{name}": value
    for mod in (ui, dungeon_ui, mine_ui, cards_ui)
    for name, value in vars(mod).items()
    if name.endswith("_JS") and isinstance(value, str)
}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_page_script_parses(name: str, tmp_path: Path) -> None:
    source = tmp_path / "script.js"
    source.write_text(f"const f = {SCRIPTS[name]};\n", encoding="utf-8")
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), "--check", str(source)], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr[-800:]


def test_every_script_is_a_function() -> None:
    assert len(SCRIPTS) >= 13
    for name, script in SCRIPTS.items():
        assert script.lstrip().startswith(("async (", "(", "() =>")), name


@pytest.mark.parametrize(
    "module", [ui, dungeon_ui, mine_ui, cards_ui], ids=["ui", "dungeon_ui", "mine_ui", "cards_ui"]
)
def test_script_sources_have_no_invalid_escapes(module: object) -> None:
    # `\s` sem dobrar numa string Python só gera aviso hoje (e erro no Python futuro); 29/11.
    path = Path(str(getattr(module, "__file__", "")))
    source = path.read_text(encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(source, str(path), "exec")


def test_the_game_options_only_touch_the_game_origin(tmp_path: Path) -> None:
    from app.game import LIGHT_OPTIONS, options_script

    # As opções que o jogo lê ao carregar: janelas sem animação e fusão sem animação (29/12).
    assert LIGHT_OPTIONS == {"leveling.menuAnimations": "0", "leveling.fusaoSemAnimacao": "1"}
    options = {**LIGHT_OPTIONS, "leveling.fx-quality": "baixo"}
    script = options_script("https://levelingidle2d.com.br/jogar", options)
    if NODE is None:
        return
    # Roda no node com um location/localStorage de mentira: grava na origem do jogo e só nela.
    for host, expected in (("levelingidle2d.com.br", options), ("accounts.google.com", {})):
        source = tmp_path / f"{host}.js"
        source.write_text(
            "const store = {}; globalThis.localStorage = {setItem: (k, v) => { store[k] = v; }};\n"
            f"globalThis.location = {{hostname: '{host}'}};\n{script}\n"
            "console.log(JSON.stringify(store));\n",
            encoding="utf-8",
        )
        result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
            [str(NODE), str(source)], capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, result.stderr[-800:]
        assert json.loads(result.stdout) == expected


# DOM mínimo para os modais (o jogo monta `.slModal.<classe>` > `h3.slModalTitle`, `.slModalBody`,
# `.slModalActions` > `button.slBtn`, cP/K do app-core-*.js lido em 01/12). Cada clique vai para
# `log`; o botão que fecha tira o modal da tela.
_MODAL_DOM = """
const log = [];
const modals = [];
// Esc do jogo (02/12, testado ao vivo): o pointerdown no título dá o foco à janela; o keydown
// Escape fecha o modal de cima (o que tem `noEsc` não fecha) ou a janela em foco; sem nada, abre o
// menu geral (.slGm), e o Esc seguinte fecha o menu.
const kb = {focused: null, gm: false};
globalThis.PointerEvent = class { constructor(type) { this.type = type; } };
globalThis.KeyboardEvent = class {
  constructor(type, init) { this.type = type; this.key = init.key; }
};
const gmEl = {
  get hidden() { return !kb.gm; },
  getBoundingClientRect: () => ({width: kb.gm ? 900 : 0}),
};
function escape() {
  if (kb.gm) { kb.gm = false; log.push('menu:esc'); return; }
  const top = modals.filter((m) => m.open).pop();
  if (top) {
    if (!top.noEsc) { top.open = false; log.push(top.id + ':esc'); }
    return;
  }
  const w = wins.find((x) => x.open && x === kb.focused);
  if (w) { w.open = false; log.push(w.id + ':esc'); return; }
  kb.gm = true;
  log.push('menu:abriu');
}
function modal(id, cls, text, actions, body, title, own) {
  const m = {id, open: true, innerText: text};
  m.dispatchEvent = (e) => { if (e.type === 'pointerdown') log.push(id + ':foco'); };
  const classes = cls.split(' ');
  m.classList = Object.assign([...classes], {contains: (c) => classes.includes(c)});
  m.getBoundingClientRect = () => ({width: m.open ? 400 : 0});
  const actionsEl = {classList: {contains: (c) => c === 'slModalActions'}, parentElement: m};
  const bodyEl = {classList: {contains: (c) => c === 'slModalBody'}, parentElement: m};
  const headEl = {classList: {contains: (c) => c === 'slGdModalHead'}, parentElement: m};
  // [rótulo, fecha, principal, classe extra, onde]: `onde` vai no log (✕ iguais em lugares
  // diferentes).
  const btn = (parent) => ([label, closes, primary, extra, where]) => ({innerText: label,
    disabled: false, parentElement: parent, getAttribute: () => null,
    classList: {contains: (c) => (c === 'slBtn-primary' && !!primary) || c === extra},
    getBoundingClientRect: () => ({width: m.open ? 80 : 0}),
    click: () => {
      log.push(id + ':' + label + (where ? '@' + where : ''));
      if (closes) m.open = false;
    }});
  m.actions = actions.map(btn(actionsEl));
  m.body = body.map(btn(bodyEl));
  // O ✕ do próprio modal: filho da caixa (ficha de sombra) ou do cabeçalho (avisos de guilda).
  m.own = (own || []).map((spec) => btn(spec[4] === 'cabecalho' ? headEl : m)(spec));
  const titleEl = title ? {textContent: title} : null;
  m.querySelector = (sel) => {
    if (sel === ':scope > .slModalTitle') return titleEl;
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  m.querySelectorAll = (sel) => {
    if (sel === ':scope > .slModalActions > button') return m.actions;
    if (sel === 'button') return [...m.own, ...m.body, ...m.actions];
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  modals.push(m);
}
// Janelas `.slWin.<painel>` com o ✕ `.slWinClose`: o clique vai para `log` e fecha a janela.
const wins = [];
function win(id, cls, text) {
  const w = {id, open: true, innerText: text};
  const classes = ['slWin', ...cls.split(' ')];
  w.classList = Object.assign([...classes], {contains: (c) => classes.includes(c)});
  w.getBoundingClientRect = () => ({width: w.open ? 600 : 0});
  const titleEl = {textContent: text, dispatchEvent: (e) => {
    if (e.type === 'pointerdown') { kb.focused = w; log.push(id + ':foco'); }
  }};
  w.querySelector = (sel) => {
    if (sel === '.slWinTitle') return titleEl;
    if (sel !== '.slWinClose') throw new Error('seletor inesperado na janela: ' + sel);
    return {click: () => { log.push(id + ':fechar'); w.open = false; }};
  };
  wins.push(w);
  return w;
}
const none = (sel) => {
  if (sel === '.slWin') return wins.filter((w) => w.open);
  if (sel === '*' || sel === '.twAfk,.dbkAfk') return [];
  if (sel === '.slGm') return [gmEl];
  throw new Error('seletor inesperado: ' + sel);
};
globalThis.window = {innerWidth: 1280, innerHeight: 720};
globalThis.document = {
  body: {textContent: '', querySelectorAll: none},
  querySelectorAll: (sel) => sel === '.slModal' ? modals.filter((m) => m.open) : none(sel),
  dispatchEvent: (e) => { if (e.type === 'keydown' && e.key === 'Escape') escape(); },
};
const coliseu = 'DE VOLTA DO COLISEU Sua caçada não parou';
"""


def _run_modal_dom(tmp_path: Path, setup: str, call: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "modals.js"
    source.write_text(
        _MODAL_DOM + setup + f"\n({call}).then((r) => console.log(JSON.stringify({{r, log}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=30, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


_COLISEU_TWICE = """
modal('a', 'slModal lcBackModal', coliseu, [['VER LOJA', true], ['CONTINUAR', true, true]],
      [['LIGAR', false]]);
modal('b', 'slModal lcBackModal', coliseu, [['CONTINUAR', true, true]], []);
"""
_UNKNOWN = (
    "modal('c', 'slModal outro', 'OUTRA COISA', [['CONTINUAR', true]], [['COMPRAR', false]]);"
)


def _prepare_arg(known: list[list[str]], esc: bool = False) -> str:
    return json.dumps({"benign": ui.BENIGN_MODALS, "system": list(ui.SYSTEM_WINDOWS),
                       "own": list(ui.MARKET_WINDOWS), "popups": ui.POPUP_TITLES,
                       "known": known, "esc": esc})  # fmt: skip


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_close_modals_clicks_only_continue_on_the_coliseum_summary(tmp_path: Path) -> None:
    # 30/11 21:34: dois "De volta do Coliseu" empilhados pararam o mercado a noite toda. Fecha os
    # dois pelo "Continuar"; "Ver loja", o botão de ligar a liga e o modal desconhecido ficam.
    known = json.dumps(modals.builtin_arg())
    setup = _COLISEU_TWICE + _UNKNOWN
    out = _run_modal_dom(tmp_path, setup, f"({ui.CLOSE_MODALS_JS})({{known: {known}}})")
    assert out["log"] == ["a:CONTINUAR", "b:CONTINUAR"]
    assert out["r"] == {"ok": True, "detail": ["fechou De volta do Coliseu"] * 2}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_prepare_closes_the_coliseum_summary_and_still_stops_on_unknown_modals(
    tmp_path: Path,
) -> None:
    arg = _prepare_arg(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, _COLISEU_TWICE, f"({ui.PREPARE_JS})({arg})")
    assert out["r"] == {"ok": True, "closed": 0, "detail": ["fechou De volta do Coliseu"] * 2}
    out = _run_modal_dom(tmp_path, _COLISEU_TWICE + _UNKNOWN, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["a:CONTINUAR", "b:CONTINUAR"]
    r = out["r"]
    assert (r["ok"], r["why"], r["detail"]) == (False, "modal", ["OUTRA COISA"])
    # O cérebro recebe o modal descrito: classes, título e onde cada botão está.
    assert r["unknown"] == [{
        "classes": ["outro"], "title": "", "text": "OUTRA COISA",
        "buttons": [{"label": "COMPRAR", "place": "corpo", "primary": False},
                    {"label": "CONTINUAR", "place": "acoes", "primary": False}],
    }]  # fmt: skip


# A ficha de sombra de 01/12 15:22 (detail-*.js): ações que mexem na conta, o ✕ da caixa e, para a
# prova, um ✕ dentro do corpo (no jogo, um ✕ no conteúdo pode ser "remover").
_SHADOW_SHEET = """
modal('s', 'slModal slShModal slShSheetModal', 'Mastim de Magma Cavaleiro Potencial 79%',
      [['TREINAR', false], ['EQUIPAR', false], ['ADICIONAR AO TIME', false]],
      [['✕', false, false, 'slFechar', 'corpo']], '',
      [['✕', true, false, 'slFechar', 'caixa']]);
"""


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_shadow_sheet_closes_by_its_own_close_only(tmp_path: Path) -> None:
    arg = _prepare_arg(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, _SHADOW_SHEET, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["s:✕@caixa"]
    assert out["r"] == {"ok": True, "closed": 0, "detail": ["fechou Ficha de sombra"]}
    known = json.dumps(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, _SHADOW_SHEET, f"({ui.CLOSE_MODALS_JS})({{known: {known}}})")
    assert out["log"] == ["s:✕@caixa"]  # as masmorras fecham do mesmo jeito


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_robots_own_request_form_left_open_closes_by_cancel(tmp_path: Path) -> None:
    # 01/12 21:20: a conexão caiu no "pedir 50 Chave do Minotauro" e o formulário ficou aberto.
    # Fecha pelo "Cancelar" (só chama o close()); o publicar nunca é tocado. Outro formulário com a
    # mesma classe e outro título (vender a um pedido) continua parando, sem clique.
    form = """
modal('f', 'slModal mkModalCard', 'NOVO PEDIDO DE COMPRA Chave do Minotauro Conexão perdida',
      [['CANCELAR', true], ['PUBLICAR PEDIDO', false, true]], [], 'Novo pedido de compra');
"""
    arg = _prepare_arg(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, form, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["f:CANCELAR"]
    assert out["r"] == {"ok": True, "closed": 0, "detail": ["fechou Novo pedido de compra"]}
    other = """
modal('v', 'slModal mkModalCard', 'VENDER AO PEDIDO Chave do Ogro',
      [['CANCELAR', true], ['VENDER', false, true]], [], 'Vender ao pedido');
"""
    out = _run_modal_dom(tmp_path, other, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == []
    assert (out["r"]["ok"], out["r"]["why"]) == (False, "modal")


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_tutorial_shadow_hint_panel_closes_but_a_player_window_still_stops(
    tmp_path: Path,
) -> None:
    # 01/12 17:37: a dica do tutorial abriu a ficha e o painel Sombras juntos; a ficha fechou pela
    # regra e o painel ("janela aberto no jogo: EXÉRCITO DAS SOMBRAS") parou o mercado até 19:16.
    setup = _SHADOW_SHEET + "win('p', 'slPanel-shadows', 'EXÉRCITO DAS SOMBRAS');"
    arg = _prepare_arg(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["s:✕@caixa", "p:fechar"]
    assert out["r"] == {"ok": True, "closed": 1, "detail": ["fechou Ficha de sombra"]}
    # Janela que o jogador abriu (inventário) continua parando o mercado, sem clique.
    out = _run_modal_dom(tmp_path, "win('i', 'slPanel-inventory', 'INVENTÁRIO');",
                         f"({ui.PREPARE_JS})({arg})")  # fmt: skip
    assert out["log"] == []
    assert out["r"] == {"ok": False, "why": "janela", "detail": ["INVENTÁRIO"]}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_unknown_modal_tells_the_brain_where_its_own_close_is(tmp_path: Path) -> None:
    # ✕ no cabeçalho (como nos avisos de guilda) é "fechar"; ✕ no corpo é "corpo"; sem regra, nada
    # é clicado.
    setup = """
modal('h', 'slModal slGdModal', 'AVISO DA GUILDA Texto', [], [['✕', false, false, 'slFechar']],
      'Aviso da guilda', [['✕', true, false, 'slFechar', 'cabecalho']]);
"""
    arg = _prepare_arg(modals.builtin_arg())
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == []
    assert out["r"]["unknown"][0]["buttons"] == [
        {"label": "✕", "place": "fechar", "primary": False},
        {"label": "✕", "place": "corpo", "primary": False},
    ]
    learned = modals.ModalRules([modals.ModalRule("slGdModal", "✕", "Aviso", "Aviso da guilda",
                                                  modals.PLACE_CLOSE)])  # fmt: skip
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({_prepare_arg(learned.as_arg())})")
    assert out["log"] == ["h:✕@cabecalho"] and out["r"]["ok"] is True


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_learned_rule_closes_a_modal_by_its_title(tmp_path: Path) -> None:
    # Regra do cérebro para um modal sem classe própria: casa pelo título exato.
    setup = """
modal('d', 'slModal', 'NOVIDADE DA SEMANA Veja', [['ENTENDI', true]], [], 'Novidade da semana');
modal('e', 'slModal', 'OUTRA NOVIDADE', [['ENTENDI', true]], [], 'Outra novidade');
"""
    learned = modals.ModalRules([modals.ModalRule("", "entendi", "Novidade", "Novidade da semana")])
    arg = _prepare_arg(learned.as_arg())
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["d:ENTENDI"]
    assert out["r"]["why"] == "modal" and out["r"]["unknown"][0]["title"] == "Outra novidade"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_learned_class_rule_stays_on_its_own_title(tmp_path: Path) -> None:
    # Revisão de 01/12: a classe do modal pode ser comum a vários avisos. O "ok" que o cérebro
    # aprendeu no aviso de evento não confirma a outra janela da mesma classe.
    setup = """
modal('f', 'slModal slAviso', 'EVENTO Começou', [['OK', true]], [], 'Evento');
modal('g', 'slModal slAviso', 'TROCAR DE CLASSE?', [['OK', true]], [], 'Trocar de classe');
"""
    info = modals.ModalInfo(("slAviso",), "Evento", "EVENTO Começou",
                            (modals.ModalButton("OK", "acoes", True),))  # fmt: skip
    rule = modals.rule_for(info, 0, "Evento")
    assert isinstance(rule, modals.ModalRule) and rule.title == "Evento"
    arg = _prepare_arg(modals.ModalRules([rule]).as_arg())
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["f:OK"]
    assert out["r"]["why"] == "modal" and out["r"]["unknown"][0]["title"] == "Trocar de classe"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_unknown_modal_and_window_close_by_click_and_escape(tmp_path: Path) -> None:
    # Dono, 02/12: "pra fechar uma janela que o robô não quer usar, é só clicar nela e apertar esc.
    # ter janela nova não deveria ser um problema". O modal sem regra e a janela que o robô não usa
    # fecham pelo Esc; o Mercado (do robô) fica. Sem `esc` (dono na tela remota), como antes.
    setup = """
win('m', 'slPanel-market', 'MERCADO');
win('inv', 'slPanel-inventory', 'INVENTÁRIO');
modal('n', 'slModal slNovidade', 'NOVIDADE DA TEMPORADA Veja o que mudou', [['Entendi', true]], [],
      'Novidade');
"""
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({_prepare_arg([], esc=True)})")
    assert out["log"] == ["n:foco", "n:esc", "inv:foco", "inv:esc"]
    assert out["r"]["ok"] and out["r"]["detail"] == ["fechou Novidade (Esc)",
                                                    "fechou INVENTÁRIO (Esc)"]  # fmt: skip
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({_prepare_arg([], esc=False)})")
    assert out["log"] == [] and out["r"]["why"] == "modal"
    assert out["r"]["unknown"][0]["title"] == "Novidade"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_modal_that_ignores_escape_still_goes_to_the_brain(tmp_path: Path) -> None:
    # O Esc não fechou: o robô não insiste nem abre o menu; segue para o cérebro, como antes.
    setup = """
modal('t', 'slModal slTeimoso', 'ESCOLHA UMA RECOMPENSA', [['Pegar', true]], [], 'Escolha');
modals[0].noEsc = true;
"""
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({_prepare_arg([], esc=True)})")
    assert out["log"] == ["t:foco"]
    assert out["r"]["why"] == "modal" and out["r"]["unknown"][0]["title"] == "Escolha"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_dungeons_close_unknown_modals_by_escape_but_not_their_own_leave(tmp_path: Path) -> None:
    setup = """
modal('s', 'slModal', 'Sair da caçada? Você volta para a cidade', [['Sair da caçada', true]], [],
      'Sair da caçada');
modal('e', 'slModal slEvento', 'EVENTO RELÂMPAGO', [['Ver', false]], [], 'Evento');
"""
    arg = json.dumps({"known": [], "esc": True, "benign": ui.BENIGN_MODALS,
                      "skip": "Sair da caçada"})  # fmt: skip
    out = _run_modal_dom(tmp_path, setup, f"({ui.CLOSE_MODALS_JS})({arg})")
    assert out["log"] == ["e:foco", "e:esc"]
    assert out["r"]["detail"] == ["fechou Evento (Esc)"]


# DOM mínimo do HUD (main-*.js lido em 01/12): dock `button.slHudDockBtn[data-cat]` + gaveta
# `button.slHudDrawerItem`; na luta do Coliseu o CSS esconde o menu do HUD (largura 0) e o menu
# geral `.slGm` abre pelo botão `button.slHudQbMenu` ou pelo Esc, com `button.slGmItem[data-id]`.
_HUD_DOM = """
const log = [];
const state = {arena: false, menuButton: true, marketItem: true, gm: false, market: false};
const box = (w) => ({width: w});
// Aberta de verdade é com as abas na tela (28/12: a janela aparece antes do miolo).
const marketWin = {innerText: 'MERCADO Câmbio',
                   querySelector: (sel) => (sel === '.slTab' ? {} : null)};
const dock = {dataset: {cat: 'economy'}, getBoundingClientRect: () => box(state.arena ? 0 : 60),
              click: () => log.push('dock')};
const drawerItem = {innerText: 'Mercado',
                    click: () => { log.push('gaveta'); state.market = true; }};
const menuButton = {click: () => { log.push('menu'); state.gm = true; }};
const gmItem = {hidden: false, click: () => { log.push('item'); state.market = true; }};
const gm = {
  get hidden() { return !state.gm; },
  getBoundingClientRect: () => box(state.gm ? 900 : 0),
  querySelector: (sel) => (sel === 'button.slGmItem[data-id="market"]' && state.marketItem
    ? gmItem : null),
  click: () => { log.push('fecha_menu'); state.gm = false; },
};
globalThis.KeyboardEvent = class {
  constructor(type, init) { this.type = type; this.key = init.key; }
};
globalThis.window = {dispatchEvent: (e) => {
  log.push('tecla:' + e.key);
  if (e.key === 'Escape') state.gm = true;
}};
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-market') return state.market ? marketWin : null;
    if (sel === 'button.slHudQbMenu') return state.menuButton ? menuButton : null;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button.slHudDockBtn') return [dock];
    if (sel === 'button.slHudDrawerItem') return [drawerItem];
    if (sel === '.slGm') return [gm];
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


def _open_market(tmp_path: Path, setup: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "hud.js"
    call = f"({ui.OPEN_MARKET_JS})({{until: Date.now() + 5000}})"
    source.write_text(
        _HUD_DOM + setup + f"\n{call}.then((r) => console.log(JSON.stringify({{r, log}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=30, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_market_opens_by_the_dock_when_it_is_visible(tmp_path: Path) -> None:
    out = _open_market(tmp_path, "")
    assert out["log"] == ["dock", "gaveta"]
    assert out["r"] == {"ok": True, "detail": ["dock"]}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_market_opens_by_the_game_menu_during_a_coliseum_fight(tmp_path: Path) -> None:
    # 01/12 (dono, da trade 1): na luta do Coliseu o menu do HUD some; o Esc abre o menu geral.
    out = _open_market(tmp_path, "state.arena = true;")
    assert out["log"] == ["menu", "item", "fecha_menu"]
    assert out["r"] == {"ok": True, "detail": ["menu"]}
    # Sem o botão do menu: o Esc do próprio jogo (evento sintético).
    out = _open_market(tmp_path, "state.arena = true; state.menuButton = false;")
    assert out["log"] == ["tecla:Escape", "item", "fecha_menu"]
    # Menu sem o Mercado: fecha o menu e diz por quê, sem clicar em mais nada.
    out = _open_market(tmp_path, "state.arena = true; state.marketItem = false;")
    assert out["log"] == ["menu", "fecha_menu"]
    assert out["r"] == {"ok": False, "why": "sem_item_menu"}


# Fechar janela (revisão de 01/12, dono: "quando eu entro em pvp o menu some, então precisa
# apertar esc pra fechar as janelas"): pelo ✕; se ela continua aberta, o Esc do jogo; se o Esc
# abriu o menu geral em vez de fechar, o clique no fundo fecha o menu.
_WIN_DOM = """
const log = [];
const state = {xWorks: true, escCloses: true, open: true, gm: false, focused: false};
const box = (w) => ({width: w});
// 02/12 (ao vivo): o pointerdown no título dá o foco; o Esc no document fecha a janela em foco; sem
// janela em foco, abre o menu geral, e o Esc seguinte fecha o menu.
const title = {dispatchEvent: (e) => {
  if (e.type === 'pointerdown') { state.focused = true; log.push('foco'); }
}};
const marketWin = {
  isConnected: true,
  innerText: 'MERCADO',
  classList: {contains: () => false},
  getBoundingClientRect: () => box(state.open ? 600 : 0),
  querySelector: (sel) => {
    if (sel === '.slWinTitle') return title;
    if (sel !== '.slWinClose') throw new Error('seletor inesperado: ' + sel);
    return {click: () => { log.push('x'); if (state.xWorks) state.open = false; }};
  },
};
const gm = {
  get hidden() { return !state.gm; },
  getBoundingClientRect: () => box(state.gm ? 900 : 0),
};
globalThis.PointerEvent = class { constructor(type) { this.type = type; } };
globalThis.KeyboardEvent = class {
  constructor(type, init) { this.type = type; this.key = init.key; }
};
globalThis.window = {};
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-market') return marketWin;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.slGm') return [gm];
    throw new Error('seletor inesperado: ' + sel);
  },
  dispatchEvent: (e) => {
    log.push('tecla:' + e.key);
    if (e.key !== 'Escape') return;
    if (state.gm) { state.gm = false; return; }
    if (state.escCloses && state.focused) state.open = false; else state.gm = true;
  },
};
"""


def _close_market(tmp_path: Path, setup: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "win.js"
    call = f"({ui.CLOSE_MARKET_JS})()"
    source.write_text(
        _WIN_DOM + setup + f"\n{call}.then((r) => console.log(JSON.stringify({{r, log}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=30, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_market_window_closes_by_x_then_by_escape_in_a_fight(tmp_path: Path) -> None:
    out = _close_market(tmp_path, "")
    assert (out["log"], out["r"]) == (["x"], {"ok": True, "detail": ["x"]})
    # Luta do Coliseu: o ✕ não fecha; clique no título (foco) e Esc fecham.
    out = _close_market(tmp_path, "state.xWorks = false;")
    assert (out["log"], out["r"]) == (
        ["x", "foco", "tecla:Escape"],
        {"ok": True, "detail": ["esc"]},
    )
    # O Esc abriu o menu geral em vez de fechar: o segundo Esc fecha o menu e a janela ficou.
    out = _close_market(tmp_path, "state.xWorks = false; state.escCloses = false;")
    assert out["log"] == ["x", "foco", "tecla:Escape", "tecla:Escape"]
    assert out["r"] == {"ok": False, "why": "janela_aberta"}


# Compra de chave pela vitrine, tela de 28/12 (panel-DmN2fkT_.js, lido em 29/12): o "Comprar 32"
# redesenha o MESMO modal com a pergunta "Deseja comprar <item> por <total>?", "Voltar" e "Confirmar
# compra" (também `.mkComprar`, elemento novo). A palavra TOTAL e o fechar do modal saíram; o que não
# tem "Fechar" fecha pelo fundo (`.slModalFundo`). O DOM falso guarda uma lista de elementos por
# modal, e cada seletor é um predicado sobre as classes.
_BUY_DOM = """
const log = [];
const state = {confirmTotal: '3.200.000', confirmQty: '32', footTotal: null, close: 'Fechar', error: '', lost: ''};
const X = '\\u00a0\\u00d7';
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.KeyboardEvent = class { constructor(type, init) { this.type = type; this.key = init.key; } };
globalThis.window = {dispatchEvent: (e) => { log.push('tecla:' + e.key); }};
globalThis.HTMLInputElement = class {};
class El {
  constructor(tag, cls, kids = [], extra = {}) {
    this.tag = tag; this.names = cls.split(' ').filter(Boolean); this.kids = []; this.parent = null;
    this.root = false; this.disabled = false; this.onclick = null;
    this.put(kids); Object.assign(this, extra);
    this.classList = {contains: (c) => this.names.includes(c)};
  }
  put(kids) {
    for (const k of this.kids) if (k instanceof El) k.parent = null;
    this.kids = kids; for (const k of kids) if (k instanceof El) k.parent = this;
  }
  get textContent() { return this.kids.map((k) => (k instanceof El ? k.textContent : k)).join(''); }
  get innerText() { return this.kids.map((k) => (k instanceof El ? k.innerText : k)).join(' '); }
  get isConnected() { return this.root || (!!this.parent && this.parent.isConnected); }
  getBoundingClientRect() { return {width: this.isConnected ? 100 : 0}; }
  closest(sel) { return this.is(sel) ? this : this.parent ? this.parent.closest(sel) : null; }
  is(one) { const [tag, ...cls] = one.split('.'); return (!tag || tag === this.tag) && cls.every((c) => this.names.includes(c)); }
  fits(sel) {
    if (sel.includes(',')) return sel.split(',').some((x) => this.fits(x.trim()));
    const parts = sel.split(' ');
    if (!this.is(parts.pop())) return false;
    let p = this.parent;
    while (parts.length) { while (p && !p.is(parts[parts.length - 1])) p = p.parent; if (!p) return false; parts.pop(); p = p.parent; }
    return true;
  }
  *walk() { for (const k of this.kids) if (k instanceof El) { yield k; yield* k.walk(); } }
  querySelectorAll(sel) { return [...this.walk()].filter((e) => e.fits(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  dispatchEvent() { if (this.oninput) this.oninput(); return true; }
  click() { if (this.tag === 'button' || this.is('.slModalFundo')) log.push(this.label || this.textContent); if (this.onclick) this.onclick(); }
}
Object.defineProperty(HTMLInputElement.prototype, 'value', {
  get() { return this._v; }, set(v) { this._v = String(v); }, configurable: true,
});
const el = (tag, cls, ...kids) => new El(tag, cls, kids);
const gold = (v) => el('span', 'slMoney slMoneyGold', v);
const br = (n) => n.toLocaleString('pt-BR');
const button = (label, cls, onclick) => new El('button', cls, [label], {onclick});
const layer = new El('div', 'slLayer-modal', [], {root: true});
const NAME = 'Chave do Ogro Tirano';
function detail() {
  const qty = new El('input', 'slInput mkQtdCompra', [], {max: '73', _v: '73'});
  Object.defineProperty(qty, 'value', {get() { return this._v; }});
  const actions = el('div', 'slModalActions');
  const fundo = el('div', 'slModalFundo');
  const shut = () => { layer.put(layer.kids.filter((k) => k !== fundo)); };
  const form = () => { const n = Number(qty._v); actions.put([
    el('div', 'mkPeTotal', el('span', 'mkTotal', gold(state.footTotal || br(100000 * n))),
      el('small', '', n + ' \\u00d7 ', gold('100.000'), ' cada'), el('small', '', 'Seu saldo ', gold('13.200.000'))),
    button(state.close, '', shut), button('Comprar ' + n, 'mkComprar', confirm)]); };
  const answer = () => {
    if (!state.error) {
      // O jogo mostra uma notificação por vez: a nossa pode sair só depois da que já estava lá.
      if (state.lost) {
        setTimeout(() => layer.put([...layer.kids, el('div', 'slToast-warning', state.lost)]), 1000);
      }
      return shut();
    }
    actions.put([...actions.kids, el('p', 'mkErro', el('span', 'mkErroTxt', state.error))]);
  };
  const confirm = () => actions.put([
    el('div', 'mkConfirma', el('p', '', 'Deseja comprar ', el('b', '', NAME + X + state.confirmQty), ' por ',
      gold(state.confirmTotal), '?')),
    button('Voltar', '', form), button('Confirmar compra', 'mkComprar', answer)]);
  qty.oninput = form;
  form();
  fundo.onclick = shut; fundo.label = 'fundo';
  fundo.put([el('div', 'slModal mkModalCard', el('h3', 'slModalTitle', el('span', 'mkDetNome', NAME)),
    el('div', 'slModalBody', el('p', 'mkDetMeta', 'vendido por ', el('b', '', 'jshenrique')), qty), actions)]);
  layer.put([...layer.kids, fundo]);
}
const card = button('card', 'mkCard', detail);
card.label = 'card';
card.put([el('span', 'mkCardNome', NAME, el('em', 'mkQtd', X + '73')), el('span', 'mkCardPreco', gold('100.000'), ' cada'),
  el('span', 'mkCardPe', el('i', '', el('span', '', 'jshenrique')), el('em', '', '17h'))]);
const win = new El('div', 'slWin slPanel-market', [el('div', 'mkGrade', card)], {root: true});
const modals = {filter: () => layer.kids.filter((k) => k.is('.slModalFundo'))};
globalThis.document = {
  querySelector: (sel) => (win.is(sel) ? win : null),
  querySelectorAll: (sel) => layer.querySelectorAll(sel),
};
"""


def _buy(tmp_path: Path, setup: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "buy.js"
    arg = json.dumps({"name": "Chave do Ogro Tirano", "seller": "jshenrique", "quote": "100.000",
                      "quantity": 32, "total": "3.200.000", "until": 4102444800000})  # fmt: skip
    source.write_text(
        _BUY_DOM + setup + f"\n({ui.BUY_LISTING_JS})({arg}).then((r) => console.log("
        "JSON.stringify({r, log, open: modals.filter((m) => m.open).length})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_key_purchase_confirms_in_the_same_modal_only_with_the_right_total(tmp_path: Path) -> None:
    out = _buy(tmp_path, "")
    assert out["log"] == ["card", "Comprar 32", "Confirmar compra"]
    assert out["r"] == {"ok": True, "detail": ["confirmou"]} and out["open"] == 0
    # Conta ou quantidade diferente da pedida: volta, fecha e nunca confirma; nada fica aberto.
    for setup in ("state.confirmTotal = '13.200.000';", "state.confirmQty = '320';"):
        out = _buy(tmp_path, setup)
        assert out["log"] == ["card", "Comprar 32", "Voltar", "Fechar"]
        assert out["r"]["ok"] is False and out["r"]["why"] == "confirmacao_diferente"
        assert out["r"]["detail"][-1] == "fechou" and out["open"] == 0
    # O rodapé traz também o saldo ("13.200.000", que contém o total): vale só o número do total.
    out = _buy(tmp_path, "state.footTotal = '3.300.000';")
    assert out["r"]["why"] == "total" and out["log"] == ["card", "Fechar"] and out["open"] == 0
    # Sem o "Fechar" conhecido, fecha pelo fundo do próprio modal.
    out = _buy(tmp_path, "state.footTotal = '3.300.000'; state.close = 'Sair';")
    assert out["r"]["why"] == "total" and out["log"] == ["card", "fundo"] and out["open"] == 0
    # O jogo recusou por escrito: não comprou, e o modal não fica aberto. Sem resposta não é recusa.
    no = "state.error = 'Só restam 12 unidades neste anúncio.';"
    out = _buy(tmp_path, no)
    assert out["r"] == {"ok": False, "why": "recusado",
                        "detail": ["Só restam 12 unidades neste anúncio."]}  # fmt: skip
    assert out["open"] == 0
    # Outro comprou antes: o modal fecha sozinho e só vem o aviso amarelo.
    gone = "Este anúncio não está mais disponível — alguém comprou ou ele foi encerrado."
    out = _buy(tmp_path, f"state.lost = '{gone}';")
    assert out["r"] == {"ok": False, "why": "recusado", "detail": [gone]} and out["open"] == 0
    out = _buy(tmp_path, "state.error = 'O servidor não respondeu a tempo.';")
    assert out["r"]["ok"] is True and "não respondeu" in out["r"]["detail"][1]


# Painel das caçadas com as abas das masmorras (03/12, lido na tela do dono): `button.slTab` com
# `data-tab`, a aberta com `.slTabOn`, e o painel lembra a última aba. Os nós são os mesmos nas duas
# abas; com o herói dentro de uma masmorra o nó dela ganha "AQUI" na frente.
_HUNTS_DOM = """
const log = [];
const state = {tab: 'dimensional', dimensional: true, selected: null, auto: false};
const mkTab = (id, text) => ({dataset: {tab: id}, innerText: text,
                             click: () => { log.push('aba:' + id); state.tab = id; }});
const tabs = [mkTab('hunts', 'CAÇADAS'), mkTab('dungeons', 'MASMORRAS'),
              mkTab('rift', 'FENDA DIMENSIONAL'), mkTab('dimensional', 'MASMORRAS DIMENSIONAIS')];
const mkNode = (text, label, st) => ({
  innerText: text, dataset: {state: st}, getAttribute: (a) => (a === 'aria-label' ? label : null),
  click: () => { log.push('no:' + label); state.selected = label; },
});
const nodes = {
  hunts: [],
  rift: [],
  dungeons: [mkNode('0\\nNv 141\\nOgro Tirano', 'Ogro Tirano', 'locked'),
             mkNode('3\\nNv 191\\nMatriarca Tumular', 'Matriarca Tumular', 'available')],
  dimensional: [mkNode('AQUI\\n68\\nNv 351\\nCripta Sem Eco', 'Cripta Sem Eco', 'live'),
                mkNode('1.017\\nNv 395\\nObservatório do Tempo Quebrado',
                       'Observatório do Tempo Quebrado', 'available'),
                mkNode('0\\nNv 440\\nAbismo do Eclipse', 'Abismo do Eclipse', 'locked')],
};
const sw = {get checked() { return state.auto; },
            click: () => { log.push('auto'); state.auto = true; }};
const enter = {disabled: false, innerText: 'Entrar sozinho',
               click: () => log.push('entrar:' + state.selected)};
// A opção de pular o portal (30/12), só no lado da masmorra de chave.
const skip = {checked: false, click: () => { log.push('pular'); if (!state.jammed) skip.checked = true; }};
const skipRow = {innerText: 'Pular o Portal Vermelho nas chaves', querySelector: () => skip};
const side = {
  get innerText() { return (state.boss ? 'CHEFE DE CHAVE' : 'MASMORRA EM GRUPO') + '\\nFENDA I\\n' + state.selected; },
  querySelectorAll: (sel) => {
    if (sel === '.slDgSwitch') return state.old ? [] : [skipRow];
    throw new Error('seletor inesperado no lado: ' + sel);
  },
  querySelector: (sel) => {
    if (sel === '.slDgSwitch input[type=checkbox]') return sw;
    if (sel === '.slAtlasEnter') return enter;
    if (['.slNumMax', '.slNumInput', '.slDgSoloBtn'].includes(sel)) return null;
    throw new Error('seletor inesperado no lado: ' + sel);
  },
};
const shownTabs = () => tabs.filter((t) => state.dimensional || t.dataset.tab !== 'dimensional');
const panel = {
  getBoundingClientRect: () => ({width: state.closed ? 0 : 900}),
  querySelectorAll: (sel) => {
    if (sel === '.slTab,button,[role=tab]') return shownTabs();
    if (sel === 'button.slDgNode') return nodes[state.tab];
    throw new Error('seletor inesperado no painel: ' + sel);
  },
  querySelector: (sel) => {
    if (sel === '.slTab.slTabOn') return shownTabs().find((t) => t.dataset.tab === state.tab);
    if (sel === 'button.slDgNode') return nodes[state.tab][0] || null;
    if (sel === '.slAtlasSide') return state.selected ? side : null;
    throw new Error('seletor inesperado no painel: ' + sel);
  },
};
// Os selos do HUD (20/12): o nível do herói e o da mineração (`mnSeal`, escondido fora da mina).
const mkSeal = (label, value, cls) => ({
  innerText: label + '\\n' + value, classList: {contains: (c) => c === cls},
  querySelector: (sel) => (sel === '.slHudSealV' ? {innerText: value} : null),
});
const toasts = [];
let seals = [mkSeal('Mineração', '141', 'mnSeal'), mkSeal('Nível', '539', '')];
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-hunts') return panel;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.slModal') return [];
    if (sel === '.slHudSeal') return seals;
    if (sel === '.slToast-error') return toasts;
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


def _run(tmp_path: Path, dom: str, script: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "run.js"
    source.write_text(
        f"{dom}\n({script})().then((r) => console.log(JSON.stringify({{r, log}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


def _hunts(tmp_path: Path, setup: str, call: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "hunts.js"
    source.write_text(
        _HUNTS_DOM + setup + f"\n{call}.then((r) => console.log(JSON.stringify({{r, log}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_dungeon_list_reads_both_tabs_and_the_node_the_hero_is_inside(tmp_path: Path) -> None:
    # O painel abriu na aba das Dimensionais (a última usada): as de chave vêm da aba MASMORRAS.
    out = _hunts(tmp_path, "", f"({dungeon_ui.OPEN_DUNGEONS_JS})()")
    assert out["log"] == ["aba:dungeons", "aba:dimensional"]
    assert out["r"]["ok"] is True
    assert out["r"]["nodes"] == [
        {"keys": 0, "level": "Nv 141", "name": "Ogro Tirano", "tab": "dungeons",
         "state": "locked"},
        {"keys": 3, "level": "Nv 191", "name": "Matriarca Tumular", "tab": "dungeons",
         "state": "available"},
        # "AQUI" na frente (herói dentro dela): lido por posição, o nome virava "Nv 351".
        {"keys": 68, "level": "Nv 351", "name": "Cripta Sem Eco", "tab": "dimensional",
         "state": "live"},
        {"keys": 1017, "level": "Nv 395", "name": "Observatório do Tempo Quebrado",
         "tab": "dimensional", "state": "available"},
        {"keys": 0, "level": "Nv 440", "name": "Abismo do Eclipse", "tab": "dimensional",
         "state": "locked"},
    ]  # fmt: skip
    # O nível do herói vem do selo "Nível" (não do da mineração): a margem das Dimensionais.
    assert out["r"]["hero"] == 539
    # Herói abaixo do Nv 351 (ou cliente sem a aba): só as masmorras de chave, sem erro; sem o
    # selo, o nível fica 0 (não lido).
    out = _hunts(tmp_path, "state.dimensional = false; state.tab = 'hunts'; seals = [];",
                 f"({dungeon_ui.OPEN_DUNGEONS_JS})()")  # fmt: skip
    assert out["log"] == ["aba:dungeons"]
    assert [n["name"] for n in out["r"]["nodes"]] == ["Ogro Tirano", "Matriarca Tumular"]
    assert out["r"]["hero"] == 0


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_dimensional_dungeon_is_entered_through_its_own_tab(tmp_path: Path) -> None:
    arg = json.dumps({"name": "Observatório do Tempo Quebrado", "tab": "dimensional",
                      "benign": "CHAVE LIBERADA"})  # fmt: skip
    out = _hunts(tmp_path, "state.tab = 'dungeons';", f"({dungeon_ui.ENTER_JS})({arg})")
    # Troca de aba, escolhe o nó, liga o auto-masmorra e entra sozinho.
    assert out["log"] == ["aba:dimensional", "no:Observatório do Tempo Quebrado", "auto",
                          "entrar:Observatório do Tempo Quebrado"]  # fmt: skip
    assert out["r"] == {"ok": True, "why": "grupo", "detail": ["Entrar sozinho", ""],
                        "auto": True, "note": ""}  # fmt: skip
    # Masmorra de chave: a aba MASMORRAS, como antes; nome que não está na aba não clica em nada.
    arg = json.dumps({"name": "Matriarca Tumular", "tab": "dungeons", "benign": "CHAVE LIBERADA"})
    out = _hunts(tmp_path, "", f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["log"][:2] == ["aba:dungeons", "no:Matriarca Tumular"]
    arg = json.dumps({"name": "Cripta Sem Eco", "tab": "dungeons", "benign": "CHAVE LIBERADA"})
    out = _hunts(tmp_path, "", f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["log"] == ["aba:dungeons"] and out["r"] == {"ok": False, "why": "sem_no"}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_key_boss_is_entered_with_the_portal_skipped(tmp_path: Path) -> None:
    arg = json.dumps({"name": "Matriarca Tumular", "tab": "dungeons", "benign": "CHAVE LIBERADA"})

    def enter(setup: str) -> dict[str, Any]:
        done = "enter.click = () => { log.push('entrar'); state.closed = true; };"
        return _hunts(tmp_path, "state.boss = true;" + done + setup,
                      f"({dungeon_ui.ENTER_JS})({arg})")  # fmt: skip

    out = enter("")
    assert out["log"] == ["aba:dungeons", "no:Matriarca Tumular", "pular", "entrar"]
    assert (out["r"]["ok"], out["r"]["why"], out["r"]["note"]) == (True, "chefe", "pular_portal")
    # Recusada pelo servidor, a caixa continua marcada e o jogo mostra o aviso vermelho: não diz que
    # ligou (e o aviso não vira recusa da entrada).
    out = enter("skip.click = () => { log.push('pular'); skip.checked = true; "
                "toasts.push({innerText: 'Erro desconhecido.'}); };")  # fmt: skip
    assert out["r"]["ok"] and out["r"]["note"] == "" and out["log"][-1] == "entrar"
    # Já ligada: não mexe (o clique desligaria). Cliente sem o botão, ou clique que não pegou: entra.
    for setup, log in (("skip.checked = true;", []), ("state.old = true;", []),
                       ("state.jammed = true;", ["pular"])):  # fmt: skip
        out = enter(setup)
        assert out["log"][2:] == [*log, "entrar"] and out["r"]["ok"] and out["r"]["note"] == ""


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_result_behind_the_death_report_is_read(tmp_path: Path) -> None:
    # O jogo abre uma janela por vez; a da morte só tem "Entendi" (30/12).
    dom = """
    const log = [];
    const pop = (text, button) => ({innerText: text, getBoundingClientRect: () => ({width: 300}),
      querySelectorAll: () => [{innerText: '\u2715'}, {innerText: button, click: () => {
        log.push(button); shown = []; setTimeout(() => { shown = queue.splice(0, 1); }, 350); }}]});
    const queue = [pop('RESULTADO DO CHEFE\\nTerminou com uma derrota.', 'FECHAR')];
    let shown = [pop('SEU CA\u00c7ADOR MORREU', 'Entendi')];
    globalThis.document = {querySelectorAll: () => shown};
    """
    out = _run(tmp_path, dom, f"() => ({dungeon_ui.POPUPS_JS})(5000)")
    assert out["log"] == ["Entendi", "FECHAR"]
    assert out["r"]["detail"][1] == "RESULTADO DO CHEFE | Terminou com uma derrota."
    # O presente não se fecha por aqui, e não prende a rotina.
    gift = dom.replace("'Entendi'", "'Abrir presente'")
    out = _run(tmp_path, gift, f"() => ({dungeon_ui.POPUPS_JS})(5000)")
    assert out["log"] == [] and len(out["r"]["detail"]) == 1


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_series_is_stopped_by_the_button_of_the_counter(tmp_path: Path) -> None:
    dom = """
    const log = [];
    let on = true;
    const b = {getBoundingClientRect: () => ({width: on ? 80 : 0}),
               click: () => { log.push('parar'); if (!globalThis.stuck) setTimeout(() => { on = false; }, 600); }};
    globalThis.document = {querySelectorAll: (sel) => {
      if (sel !== '.slHudCountAuto .slHudCountBtn') throw new Error('seletor inesperado: ' + sel);
      return [b];
    }};
    """
    out = _run(tmp_path, dom, dungeon_ui.STOP_AUTO_JS)
    assert out == {"r": {"ok": True}, "log": ["parar"]}
    out = _run(tmp_path, dom + "globalThis.stuck = true;", dungeon_ui.STOP_AUTO_JS)
    assert out["r"]["why"] == "automatico_ligado"
    out = _run(tmp_path, dom + "on = false;", dungeon_ui.STOP_AUTO_JS)
    assert out == {"r": {"ok": False, "why": "sem_automatico"}, "log": []}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_entry_the_game_refuses_comes_back_with_its_words(tmp_path: Path) -> None:
    # 30/12: a recusa era um aviso vermelho que ninguém lia. O aviso de antes do clique não conta.
    arg = json.dumps({"name": "Matriarca Tumular", "tab": "dungeons", "benign": "CHAVE LIBERADA"})
    said = "Você já tem uma tentativa de chefe em andamento."
    late = f"""
      toasts.push({{innerText: 'Conexão perdida.'}});
      enter.click = () => {{ log.push('entrar'); setTimeout(() => toasts.push({{innerText: '{said}'}}), 1800); }};
    """
    out = _hunts(tmp_path, late, f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["r"] == {"ok": False, "why": "recusado", "detail": [said]}
    # Aceita: o painel fecha, e o aviso de antes não vira recusa.
    gone = """
      toasts.push({innerText: 'Conexão perdida.'});
      enter.click = () => { log.push('entrar'); state.closed = true; };
    """
    out = _hunts(tmp_path, gone, f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["r"]["ok"] is True and out["r"]["why"] == "grupo"


# O atlas das abas Caçadas (`hunts`) e Fenda (`rift`), como no bundle de 17/12: só a aba aberta
# está no DOM; trilho de dificuldades, nós da dificuldade escolhida, a faixa da caçada atual (sem
# `data-dif` quando o herói não caça nesta aba, e visível mesmo assim) e o Entrar da escolhida.
_ATLAS_DOM = """
const log = [];
globalThis.setTimeout = (f) => setImmediate(f);
const state = {tab: 'dungeons', rift: true, dominions: false, sel: null,
  dif: {hunts: 'normal', rift: 'r1', dominions: 'soberano/601'}};
const atlas = {
  hunts: {difs: ['normal', 'pesadelo'], ops: [
    {op: 'op-arauto', dif: 'pesadelo', state: 'available', label: 'Arauto · Nv 300'},
    {op: 'op-lobo', dif: 'normal', state: 'available', label: 'Lobo · Nv 100'}]},
  rift: {difs: ['r1', 'r2'], ops: [
    {op: 'op-fenda', dif: 'r2', state: 'available', label: 'Fenda Rubra · Nv 360'}]},
  // Uma dificuldade só, dividida em faixas de nível (visto no jogo em 29/12).
  dominions: {difs: ['soberano/601', 'soberano/701'], ops: [
    {op: 'dominio-presas:666:soberano', dif: 'soberano/601', state: 'available', label: 'Homem-Fera · 666-670'},
    {op: 'dominio-colmeia:701:soberano', dif: 'soberano/701', state: 'available', label: 'Colmeia · 701-705'}]},
};
const box = () => ({width: 100});
const cur = () => (state.tab === 'hunts' || state[state.tab] === true) ? atlas[state.tab] : null;
const tabs = ['hunts', 'dungeons', 'rift', 'dimensional', 'dominions'].map((id) => ({
  dataset: {tab: id}, innerText: id.toUpperCase(),
  click: () => { log.push('aba:' + id); state.tab = id; state.sel = null; },
}));
const strip = () => {
  const live = cur().ops.find((o) => o.state === 'live');
  return {dataset: live ? {dif: live.dif.split('/')[0]} : {}, getBoundingClientRect: box};
};
const ranks = () => cur().difs.map((d) => ({
  dataset: d.includes('/') ? {dif: d.split('/')[0], band: d.split('/')[1]} : {dif: d},
  getAttribute: (n) => (n === 'aria-selected' ? String(state.dif[state.tab] === d) : null),
  click: () => { log.push('dif:' + d); state.dif[state.tab] = d; },
}));
const nodes = () => cur().ops.filter((o) => o.dif === state.dif[state.tab]).map((o) => ({
  dataset: {op: o.op, state: o.state},
  getAttribute: (n) => (n === 'aria-label' ? o.label : null),
  click: () => { log.push('no:' + o.op); state.sel = o.op; },
}));
const enters = () => {
  const o = cur() && cur().ops.find((x) => x.op === state.sel);
  if (!o || o.state !== 'available') return [];
  return [{dataset: {op: o.op}, disabled: false, getBoundingClientRect: box,
           click: () => { log.push('entrar:' + o.op); o.state = 'live'; }}];
};
const panel = {
  querySelectorAll: (sel) => {
    if (sel === '.slTab,button,[role=tab]') return tabs;
    if (sel === '.slAtlasLive') return cur() ? [strip()] : [];
    if (sel === 'button.slAtlasRank') return cur() ? ranks() : [];
    if (sel === 'button.slAtlasNode') return cur() ? nodes() : [];
    if (sel === '.slAtlasEnter') return enters();
    throw new Error('seletor inesperado no painel: ' + sel);
  },
  querySelector: (sel) => {
    if (sel === '.slTab.slTabOn') return tabs.find((t) => t.dataset.tab === state.tab);
    if (sel === '.slAtlasRail') return cur() ? {} : null;
    throw new Error('seletor inesperado no painel: ' + sel);
  },
};
// Botões soltos do HUD: `after` = quantas olhadas até o botão aparecer.
const buttons = [];
let looks = 0;
// A gaveta de AVENTURA (bundle de 29/12): o botão alterna (com ela aberta, outro clique a fecha).
// Com uma janela do jogo por cima (`modals`), os itens dela não aparecem.
const modals = [];
const gone = () => ({width: 0});
const dock = {
  dataset: {cat: 'adventure'},
  getAttribute: (n) => (n === 'aria-expanded' ? String(!!state.drawer) : null),
  click: () => { state.drawer = !state.drawer; log.push(state.drawer ? 'abriu' : 'RECOLHEU');
                 if (state.onDock) state.onDock(); },
};
const item = {
  innerText: 'Caçadas\\nAs caçadas do reino',
  getBoundingClientRect: () => (state.drawer && !modals.length ? box() : gone()),
  click: () => { log.push('menu'); state.drawer = false; state.closed = false; },
};
// Uma janela do jogo na tela: a classe, o botão dela e, no resumo da mina, as casas.
const notice = (cls, label) => {
  const m = {classList: {contains: (c) => c === cls}, innerText: cls, getBoundingClientRect: box};
  const close = {innerText: label, click: () => {
    log.push('fechou:' + cls);
    modals.splice(modals.indexOf(m), 1);
  }};
  m.querySelectorAll = (sel) => (sel === 'button' ? [close]
    : sel === '.mnSumTile' && cls === 'mnSum' ? [{innerText: '8.096\\nPedrinha da Mina'}] : []);
  modals.push(m);
};
globalThis.document = {
  documentElement: {classList: {contains: (c) => c === 'slInMine' && !!state.inMine}},
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-hunts') return state.closed ? null : panel;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.slModal') return [...modals];
    if (sel === 'button.slHudDockBtn') return [dock];
    if (sel === 'button.slHudDrawerItem') return [item];
    if (sel !== 'button') throw new Error('seletor inesperado: ' + sel);
    looks += 1;
    return buttons.filter((b) => looks > (b.after || 0));
  },
};
"""


def _atlas(tmp_path: Path, setup: str, call: str) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "atlas.js"
    tail = f"\n{call}.then((r) => console.log(JSON.stringify({{r, log, looks}})));\n"
    source.write_text(_ATLAS_DOM + setup + tail, encoding="utf-8")
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_hunt_spot_finds_the_party_hunt_in_the_fenda_tab(tmp_path: Path) -> None:
    # 17/12: o grupo caça na Fenda. O keeper só olhava a aba Caçadas ("sem_cacada_atual"), saía
    # sem destino e o líder (sem o botão do grupo) ficava na cidade depois da mina.
    out = _atlas(tmp_path, "atlas.rift.ops[0].state = 'live';", f"({dungeon_ui.HUNT_SPOT_JS})()")
    assert out["log"] == ["aba:hunts", "aba:rift", "dif:r2"]
    assert out["r"] == {"ok": True, "op": "op-fenda", "dif": "r2", "tab": "rift",
                        "name": "Fenda Rubra · Nv 360"}  # fmt: skip


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_hunt_spot_of_a_common_hunt_stays_in_the_hunts_tab(tmp_path: Path) -> None:
    out = _atlas(tmp_path, "atlas.hunts.ops[0].state = 'live';", f"({dungeon_ui.HUNT_SPOT_JS})()")
    assert out["log"] == ["aba:hunts", "dif:pesadelo"]
    assert out["r"] == {"ok": True, "op": "op-arauto", "dif": "pesadelo", "tab": "hunts",
                        "name": "Arauto · Nv 300"}  # fmt: skip


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_hunt_spot_outside_both_atlas_and_with_the_fenda_still_closed(tmp_path: Path) -> None:
    out = _atlas(tmp_path, "state.rift = false;", f"({dungeon_ui.HUNT_SPOT_JS})()")
    assert out["log"] == ["aba:hunts", "aba:rift", "aba:dominions"]
    assert out["r"] == {"ok": False, "why": "sem_cacada_atual"}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_hunt_in_the_dominions_is_found_and_entered_again(tmp_path: Path) -> None:
    # 29/12: herói de nível 672 caçando nos Domínios. O keeper não olhava a aba, saía sem destino e o
    # líder do grupo ficava na cidade depois da mina.
    for k, band in ((0, "601"), (1, "701")):
        live = f"state.dominions = true; atlas.dominions.ops[{k}].state = 'live';"
        out = _atlas(tmp_path, live, f"({dungeon_ui.HUNT_SPOT_JS})()")
        picked = [f"dif:soberano/{band}"] if k else []
        assert out["log"] == ["aba:hunts", "aba:rift", "aba:dominions", *picked]
        spot = out["r"]
        assert (spot["ok"], spot["tab"], spot["dif"]) == (True, "dominions", "soberano")
        arg = json.dumps({"op": spot["op"], "dif": spot["dif"], "tab": spot["tab"]})
        out = _atlas(tmp_path, "state.dominions = true;", f"({dungeon_ui.RETURN_HUNT_JS})({arg})")
        assert out["r"] == {"ok": True, "why": "entrou"}
        assert out["log"] == ["aba:dominions", *picked, f"no:{spot['op']}", f"entrar:{spot['op']}"]
    gone = json.dumps({"op": "outro:999:soberano", "dif": "soberano", "tab": "dominions"})
    out = _atlas(tmp_path, "state.dominions = true;", f"({dungeon_ui.RETURN_HUNT_JS})({gone})")
    assert out["r"]["ok"] is False and not [x for x in out["log"] if x.startswith("entrar")]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_return_to_hunt_opens_the_saved_tab(tmp_path: Path) -> None:
    arg = json.dumps({"op": "op-fenda", "dif": "r2", "tab": "rift"})
    out = _atlas(tmp_path, "state.tab = 'hunts';", f"({dungeon_ui.RETURN_HUNT_JS})({arg})")
    assert out["log"] == ["aba:rift", "dif:r2", "no:op-fenda", "entrar:op-fenda"]
    assert out["r"] == {"ok": True, "why": "entrou"}
    # Destino de antes de 17/12 (sem a aba): a aba Caçadas.
    arg = json.dumps({"op": "op-lobo", "dif": "normal"})
    out = _atlas(tmp_path, "", f"({dungeon_ui.RETURN_HUNT_JS})({arg})")
    assert out["log"] == ["aba:hunts", "no:op-lobo", "entrar:op-lobo"]
    assert out["r"] == {"ok": True, "why": "entrou"}
    # Fenda fechada para o herói: não clica em nada além da aba.
    arg = json.dumps({"op": "op-fenda", "dif": "r2", "tab": "rift"})
    out = _atlas(tmp_path, "state.rift = false;", f"({dungeon_ui.RETURN_HUNT_JS})({arg})")
    assert out["log"] == ["aba:rift"] and out["r"] == {"ok": False, "why": "sem_atlas"}


_LOBO = json.dumps({"op": "op-lobo", "dif": "normal", "tab": "hunts"})


@pytest.mark.skipif(NODE is None, reason="node não instalado")
@pytest.mark.parametrize(
    ("cls", "label"), [("mnSum", "FECHAR"), ("lcBackModal", "CONTINUAR")], ids=["resumo", "coliseu"]
)
@pytest.mark.parametrize("folds", [False, True], ids=["por-cima", "recolhe"])
def test_the_way_back_closes_the_games_own_windows_and_tries_again(
    tmp_path: Path, cls: str, label: str, folds: bool
) -> None:
    # Vaga 3, 02/01 05:01:58: "sem_cacadas" e o herói parado fora da caçada. A janela abre no meio
    # da volta, por cima da gaveta (ou recolhendo a gaveta).
    setup = (
        "state.closed = true; state.onDock = () => { state.onDock = null;"
        f" notice('{cls}', '{label}'); if ({json.dumps(folds)}) state.drawer = false; }};"
    )
    out = _atlas(tmp_path, setup, f"({dungeon_ui.RETURN_HUNT_JS})({_LOBO})")
    again = ["abriu"] if folds else []
    assert out["log"] == ["abriu", f"fechou:{cls}", *again, "menu", "aba:hunts", "no:op-lobo",
                          "entrar:op-lobo"]  # fmt: skip
    # O resumo do último bilhete não se perde na volta.
    extra = {"summary": ["8.096 | Pedrinha da Mina"]} if cls == "mnSum" else {}
    assert out["r"] == {"ok": True, "why": "entrou", **extra}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_window_already_open_or_opening_at_the_end_of_the_way_back_closes(tmp_path: Path) -> None:
    setup = (
        "notice('mnSum', 'FECHAR');"
        "const real = panel.querySelectorAll; panel.querySelectorAll = (sel) => {"
        " const got = real(sel); if (sel !== '.slAtlasEnter') return got;"
        " return got.map((b) => ({...b, click: () => { b.click(); notice('lcBackModal', 'CONTINUAR'); }}));"
        "};"
    )
    out = _atlas(tmp_path, setup, f"({dungeon_ui.RETURN_HUNT_JS})({_LOBO})")
    assert out["log"] == ["fechou:mnSum", "aba:hunts", "no:op-lobo", "entrar:op-lobo",
                          "fechou:lcBackModal"]  # fmt: skip
    assert out["r"]["ok"] is True


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_way_back_gives_up_without_the_item_and_never_folds_the_drawer(tmp_path: Path) -> None:
    setup = "state.closed = true; item.innerText = 'Outra coisa';"
    out = _atlas(tmp_path, setup, f"({dungeon_ui.RETURN_HUNT_JS})({_LOBO})")
    assert out["r"] == {"ok": False, "why": "sem_cacadas"} and out["log"] == ["abriu"]
    # Uma janela que não se conhece fica onde está: nenhum clique nela.
    setup = "state.closed = true; notice('slOutro', 'CONTINUAR');"
    out = _atlas(tmp_path, setup, f"({dungeon_ui.RETURN_HUNT_JS})({_LOBO})")
    assert out["r"]["why"] == "sem_cacadas" and out["log"] == ["abriu"]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_the_way_back_never_takes_the_hero_out_of_the_mine(tmp_path: Path) -> None:
    # O herói que chegou à mina no meio da volta (o Entrar demorou): o keeper nunca sai dela.
    button = (
        "buttons.push({innerText: 'Ir para a caçada do grupo', getBoundingClientRect: box,"
        " click: () => log.push('grupo')}); state.inMine = true;"
    )
    for script, arg in ((dungeon_ui.RETURN_HUNT_JS, _LOBO), (dungeon_ui.GROUP_HUNT_JS, "")):
        out = _atlas(tmp_path, button, f"({script})({arg})")
        assert out["r"] == {"ok": False, "why": "na_mina"} and out["log"] == []
    late = "state.closed = true; state.onDock = () => { state.inMine = true; };"
    out = _atlas(tmp_path, late, f"({dungeon_ui.RETURN_HUNT_JS})({_LOBO})")
    assert out["r"]["why"] == "na_mina" and not [x for x in out["log"] if x.startswith("entrar")]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_group_button_is_awaited_while_the_party_meter_redraws(tmp_path: Path) -> None:
    late = (
        "buttons.push({innerText: 'Ir para a caçada do grupo', after: 4,"
        " getBoundingClientRect: box, click: () => log.push('grupo')});"
    )
    out = _atlas(tmp_path, late, f"({dungeon_ui.GROUP_HUNT_JS})()")
    assert out["r"] == {"ok": True} and out["log"] == ["grupo"] and out["looks"] == 5
    # Sem o botão (o herói é o líder, ou o líder não está caçando): desiste depois de ~5 s.
    out = _atlas(tmp_path, "", f"({dungeon_ui.GROUP_HUNT_JS})()")
    assert out["r"] == {"ok": False, "why": "sem_botao_do_grupo"} and out["looks"] == 11


# --- tomar uma ordem do câmbio (13/12; tela de 28/12) -------------------------------------------
# As telas novas do mercado, com as classes que o `panel-DmN2fkT_.js` desenha, no DOM de mentira de
# `mini_dom.py`. Aqui: as abas, os dois lados, as linhas (preço por 💎 arredondado, "até N", vendedor,
# botão) e os dois modais (`.cbParte` com o campo de quantos 💎; a pergunta simples quando é 1).
_TAKE_DOM = """
// `twist` muda o que o modal mostra (o jogo cobrando outra conta).
const state = {side: 'sell', twist: (n) => n, lost: '', listed: '', old: '',
  noise: null};
const rows = {buy: [['mear', 10, 6400000, true], ['outro', 10, 6500000], ['pressa', 10, 6400000],
                    ['um', 1, 700000]], sell: [['pressa', 10, 6400000]]};
function modal(seller, n, total) {
  const buy = state.side === 'buy', verb = buy ? 'Comprar' : 'Vender';
  const back = el('div.slModalFundo');
  const shut = (how) => () => { log.push(how); back.remove(); };
  const m = el('div.slModal', el('h3.slModalTitle', verb + ' diamantes'));
  const actions = el('div.slModalActions');
  // A pergunta de 1💎 fecha no clique; o modal da oferta maior, quando o jogo responde. Quem perdeu a
  // corrida só recebe um aviso amarelo, e a recusa da de 1💎 aparece em cima da lista. `noise`: um
  // aviso de outra coisa enquanto a resposta não vem.
  const notice = (color, text) => body.append(el('div.slToast-' + color, text));
  const yes = (k) => btn('.mkComprar', verb + ' ' + br(k) + ' diamante' + (k === 1 ? '' : 's'), () => {
    log.push('levou:' + k);
    if (n === 1) back.remove();
    setTimeout(() => { state.old = ''; draw(); }, 0);  // o jogo apaga o erro da troca anterior
    if (state.noise) setTimeout(() => notice(...state.noise), 300);
    setTimeout(() => {
      if (state.lost) notice('warning', state.lost);
      else if (state.listed) list.append(el('span.mkErroTxt', state.listed));
      else notice('success', 'Câmbio concluído: você recebeu ' + k + ' por ' + br(total) + '.');
      back.remove();
    }, 900);
  });
  const sums = (k) => {
    const part = state.twist(total * k / n);
    return buy ? [dia(k), gold(part)] : [gold(part), dia(k)];
  };
  if (n > 1) {
    m.set.add('cbParte');
    const field = el('input.slInput.mkPrecoInput'), sum = el('div.mkResumo');
    const draw = () => {
      const k = Number(field.value), [get, pay] = sums(k);
      sum.replace(el('span', 'Você recebe', get), el('span', 'Você paga', pay));
      actions.replace(btn('', 'Cancelar', shut('cancelar')), yes(k));
    };
    field.value = '3';  // o jogo pode abrir com outra quantidade
    field.oninput = draw;
    m.append(el('div.cbParteCab', el('span.mkChip', seller),
      el('span.mkChip', n + ' diamantes à venda')), field, sum);
    draw();
  } else {
    const [get, pay] = sums(1);
    m.append(el('p.cbConfirma', 'Você recebe ', get, ' e paga ', pay, '. Confirmar a troca?'));
    actions.append(btn('', 'Cancelar', shut('cancelar')), yes(1));
  }
  m.append(actions);
  back.onclick = shut('fundo');
  back.append(m);
  body.append(back);
}
const list = el('div.cbLista');
const side = (id, label) => Object.assign(btn('.cbLadoBt', label + 'a partir de', () => {
  log.push('lado:' + id);
  state.side = id;
  draw();
}), {id});
const sides = [side('buy', 'Comprar diamantes'), side('sell', 'Vender diamantes')];
function draw() {
  for (const s of sides) s.attrs['aria-pressed'] = String(s.id === state.side);
  list.replace(...rows[state.side].map(([seller, n, total, mine]) => el(
    'div.cbLinha' + (mine ? '.cbMinha' : ''),
    el('span.cbCelPreco', gold(Math.round(total / n))), el('span.cbCelQtd', 'até ', dia(n)),
    el('span.cbVendedor', mine ? 'Seu' : seller),
    btn('.cbComprar', mine ? 'Retirar' : 'Comprar', () => {
      log.push('linha:' + seller);
      modal(seller, n, total);
    }))), ...(state.old ? [el('span.mkErroTxt', state.old)] : []));
}
const tab = (id) => {
  const t = btn('.slTab', id, () => {
    if (t.set.has('slTabOn')) return;
    log.push('aba:' + id);
    for (const x of tabs) x.set.delete('slTabOn');
    t.set.add('slTabOn');
  });
  t.dataset.tab = id;
  return t;
};
const tabs = ['buy', 'exchange', 'orders', 'deals'].map(tab);
tabs[0].set.add('slTabOn');
draw();
body.append(el('div.slWin.slPanel-market', ...tabs, el('div.mkTela', ...sides,
  el('section.cbOfertas', el('div.cbOrdem', btn('', 'Melhor preço', () => {})), list))));
"""


def _take(tmp_path: Path, setup: str, **arg: object) -> dict[str, Any]:
    full = {"buying": True, "seller": "pressa", "diamonds": 10, "gold": 6_400_000, "offered": None,
            **arg}  # fmt: skip
    return on_screen(tmp_path, _TAKE_DOM + setup, ui.TAKE_EXCHANGE_JS, full)


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_take_picks_the_sellers_row_and_confirms_only_the_exact_trade(tmp_path: Path) -> None:
    out = _take(tmp_path, "")
    # Lado certo, a linha do vendedor com os 💎 e o preço (nem a nossa nem a de outro preço), e a
    # quantidade inteira, mesmo com o modal abrindo em 3.
    assert out["log"] == ["aba:exchange", "lado:buy", "linha:pressa", "levou:10"]
    assert out["r"] == {"ok": True} and out["open"] == 0
    # O modal cobra outra conta: cancela e nunca troca. O número é inteiro: 64.000.000 não passa.
    for twist in ("n + 1", "n * 10", "n / 10"):
        out = _take(tmp_path, f"state.twist = (n) => {twist};")
        assert out["log"][-1] == "cancelar" and out["open"] == 0
        assert out["r"]["ok"] is False and out["r"]["why"] == "confirmacao_diferente"
    # 1💎: a pergunta simples, com a mesma conferência.
    out = _take(tmp_path, "", seller="um", diamonds=1, gold=700_000)
    assert out["log"][-1] == "levou:1" and out["r"]["ok"]
    out = _take(tmp_path, "state.twist = (n) => n * 10;", seller="um", diamonds=1, gold=700_000)
    assert out["log"][-1] == "cancelar" and out["r"]["why"] == "confirmacao_diferente"
    # Outro levou antes, ou o jogo pediu calma: não tomou, e não fica esperando a confirmação.
    gone = "Este anúncio não está mais disponível — alguém comprou ou ele foi encerrado."
    for arg in ({}, {"seller": "um", "diamonds": 1, "gold": 700_000}):
        out = _take(tmp_path, f"state.lost = '{gone}';", **arg)
        assert out["r"] == {"ok": False, "why": "recusado", "detail": [gone]}
    one: dict[str, object] = {"seller": "um", "diamonds": 1, "gold": 700_000}
    calm = "Calma — muitas compras seguidas."
    out = _take(tmp_path, f"state.listed = '{calm}';", **one)
    assert out["r"]["why"] == "recusado"
    # Troca que saiu com um aviso de outra área na tela, ou com o erro da troca anterior ainda em
    # cima da lista: não é recusa (ficaria fora do livro).
    for color in ("error", "warning"):
        noise = f"state.noise = ['{color}', 'Saldo insuficiente no fundo da guilda.'];"
        assert _take(tmp_path, noise)["r"] == {"ok": True}
        assert _take(tmp_path, noise, **one)["r"] == {"ok": True}
    out = _take(tmp_path, f"state.old = '{calm}'; draw();", **one)
    assert out["r"] == {"ok": True}
    # Uma ordem nossa vendendo (verde) não é a resposta desta troca.
    sold = "state.noise = ['success', 'Vendido: 10 Diamantes por 7.190.000 Ouro.'];"
    out = _take(tmp_path, f"state.lost = '{gone}'; {sold}", **one)
    assert out["r"]["why"] == "recusado"
    # Só uma parte da oferta, quando é isso que se pede.
    out = _take(tmp_path, "", diamonds=4, gold=2_560_000, offered=10)
    assert out["log"][-1] == "levou:4" and out["r"]["ok"]
    # Sem a linha, ou sem prazo: nada é clicado nela.
    out = _take(tmp_path, "", seller="sumiu")
    assert out["r"] == {"ok": False, "why": "nao_achei"}
    out = _take(tmp_path, "", until=0)
    assert out["r"] == {"ok": False, "why": "prazo"}
    assert not [x for x in out["log"] if x.startswith(("linha:", "levou:"))]
    # Vender no lance: o outro lado da lista.
    out = _take(tmp_path, "state.side = 'buy'; draw();", buying=False)
    assert out["log"] == ["aba:exchange", "lado:sell", "linha:pressa", "levou:10"]
    assert out["r"] == {"ok": True}


# --- as recusas do jogo por escrito (28/12) ------------------------------------------------------
_SURE = (
    "Calma — muitos anúncios seguidos.",
    "Calma — muitas compras seguidas.",
    "Calma — muitos cancelamentos seguidos.",
    "Calma — muitas ações de pedido de compra seguidas.",
    "Alguem comprou este anuncio primeiro.",
    "Alguém comprou parte deste anúncio agora. Confira a quantidade e tente de novo.",
    "Saldo insuficiente: precisa de 7.000 e voce tem 10.",
    "Este anuncio ja foi encerrado.",
    "Este anuncio expirou.",
    "Anúncio não encontrado.",
    "O preço agora é 7.100.000 (você confirmou 7.000.000). Nada foi comprado.",
    "Este anúncio só pode ser comprado inteiro.",
    "Só restam 3 unidades neste anúncio.",
    "Você já tem 40 anúncios ativos (limite 40). Cancele um anúncio ou espere uma venda.",
    "Você já tem 20 pedidos de compra abertos. Cancele algum ou espere completar.",
    "Este pedido de compra já fechou (completo, cancelado ou expirado).",
    "Anunciar, comprar e usar o câmbio no mercado é recurso VIP — ative o VIP na Loja.",
)
_UNSURE = (
    "",
    "O servidor não respondeu a tempo.",
    "Conexão perdida.",
    "Erro interno do servidor.",
    "Erro desconhecido.",
    "Os dados mudaram. Tente de novo.",
    "Calma — muitas mensagens seguidas. Espere um pouco.",  # o chat, não a nossa ação
    # O cliente escreve isto quando não conhece o formato da resposta: a ação pode ter sido feita.
    "Requisição inválida.",
)


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_only_a_written_market_refusal_counts_as_nothing_done(tmp_path: Path) -> None:
    script = "async ({texts}) => {" + ui._REFUSED + "return texts.map(refused); }"
    out = on_screen(tmp_path, "", script, {"texts": [*_SURE, *_UNSURE]})
    wrong = [t for t, r in zip((*_SURE, *_UNSURE), out["r"], strict=True) if r != (t in _SURE)]
    assert wrong == []


# --- anunciar no câmbio (28/12): quantos 💎 e o preço de cada um -------------------------------------
_POST_DOM = """
const state = {error: '', factor: 1};
const many = el('input.slInput'), each = el('input.slInput');
const shown = el('div.cbPreviaTroca'), fail = el('div');
const draw = () => {
  const n = Number(many.value) || 0, u = Number(String(each.value).replace(/[.]/g, '')) || 0;
  shown.replace('Você entrega ', dia(n), ' e recebe ', gold(n * u * state.factor), '.');
};
many.oninput = draw;
each.oninput = draw;
const publish = btn('.cbAnunciar', 'Anunciar', () => {
  log.push('anunciou:' + many.value + 'x' + each.value);
  fail.replace(...(state.error ? [el('span.mkErroTxt', state.error)] : []));
});
const side = btn('.cbLadoBt', 'Vender diamantes', () => {});
side.attrs['aria-pressed'] = 'true';
const tab = btn('.slTab.slTabOn', 'Câmbio', () => {});
tab.dataset.tab = 'exchange';
const deals = btn('.slTab', 'Meus negócios', () => {});
deals.dataset.tab = 'deals';
body.append(el('div.slWin.slPanel-market', tab, deals, el('div.mkTela', side,
  el('aside.cbForm', el('h4.cbTit', 'Vender pelo meu preço'), el('span.cbEntradaDima', many),
    el('span.cbEntradaOuro', each), shown, fail, publish))));
"""


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_an_exchange_post_checks_the_sum_and_tells_a_refusal_from_a_silence(tmp_path: Path) -> None:
    arg: dict[str, object] = {"selling": True, "diamonds": 10, "gold": 7_170_000}

    def post(setup: str = "", **more: object) -> dict[str, Any]:
        return on_screen(tmp_path, _POST_DOM + setup, ui.POST_EXCHANGE_JS, {**arg, **more})

    out = post()
    assert out["r"] == {"ok": True, "detail": []} and out["log"] == ["anunciou:10x717000"]
    # O total que não dá um preço inteiro por 💎 nem toca na tela, e a conta diferente não anuncia.
    assert post(gold=7_170_005)["r"]["why"] == "preco_quebrado"
    out = post("state.factor = 10;")
    assert out["r"]["why"] == "cotacao" and out["log"] == []
    # O jogo recusou por escrito: nada foi criado. Sem resposta, quem decide é o protocolo.
    out = post("state.error = 'Calma — muitos anúncios seguidos.';")
    assert out["r"] == {"ok": False, "why": "recusado",
                        "detail": ["CALMA — MUITOS ANÚNCIOS SEGUIDOS."]}  # fmt: skip
    out = post("state.error = 'Conexão perdida.';")
    assert out["r"]["ok"] is True and "CONEXÃO PERDIDA" in out["r"]["detail"][0]


# --- "Minhas vendas" (28/12): cancelar a ordem de câmbio e tirar o anúncio de item ------------------
# Linha: nome (com a quantidade do que ainda está à venda), preço na moeda dele e "Vendido: x de N". O
# "Cancelar" pergunta citando o nome; aceito, a linha sai; recusado, vem um aviso e ela fica.
_MINE_DOM = """
const state = {error: '', gone: false, cites: null, title: 'Cancelar anúncio?'};
const list = el('div.mkMinhas');
function row(name, count, price, sold) {
  const full = el('span.mkLinhaNome', name, ...(count > 1 ? [el('em.mkQtd', '\\u00a0\\u00d7' + count)] : []));
  const line = el('div.mkLinha.st-ativo', full, el('span.mkLinhaPreco', price));
  const id = list.kids.length + 1;
  if (sold) line.append(el('small.mkVendidoParte', sold));
  line.append(btn('.mkCancelar', 'Cancelar', () => {
    log.push('linha:' + id);
    const back = el('div.slModalFundo');
    const shut = (how) => () => { log.push(how); back.remove(); };
    const yes = () => {
      log.push('confirmou'); back.remove();
      if (state.error) body.append(el('div.slToast-error', state.error));
      if (!state.error || state.gone) line.remove();
    };
    back.onclick = shut('fundo');
    back.append(el('div.slModal', el('h3.slModalTitle', state.title),
      el('div.slModalBody', el('p', el('b', state.cites || full.textContent), ' sai do mercado.')),
      el('div.slModalActions', btn('', 'Manter', shut('manter')), btn('', 'Cancelar anúncio', yes))));
    body.append(back);
  }));
  list.append(line);
}
const tabs = [['buy', 'Comprar'], ['deals', 'Meus negócios']].map(([id, label]) => {
  const t = btn('.slTab' + (id === 'deals' ? '.slTabOn' : ''), label, () => {});
  t.dataset.tab = id;
  return t;
});
const screens = [['mine', 'Minhas vendas'], ['offers', 'Minhas propostas']].map(([id, label], k) => {
  const t = btn('.mkTelaBt' + (k ? '' : '.on'), label, () => {
    for (const x of screens) x.set.delete('on');
    t.set.add('on');
  });
  t.dataset.tab = id;
  return t;
});
body.append(el('div.slWin.slPanel-market', ...tabs, ...screens, el('div.mkTela', list)));
"""


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_cancel_exchange_finds_the_robots_order_by_the_size_it_was_created_with(
    tmp_path: Path,
) -> None:
    rows = """
      row('10 Diamantes', 1, gold(7170000));
      row('6 Diamantes', 1, gold(4302000), 'Vendido: 4 de 10 · recebido 2.868.000');
      row('10 Diamantes', 1, gold(7180000));
      row('10 Diamantes', 1, gold(7190000), 'Vendido: 40 de 50 · recebido 28.760.000');
    """

    def cancel(setup: str = "", **more: object) -> dict[str, Any]:
        arg = {"selling": True, "diamonds": 10, "gold": 7_180_000, "offered": 10, "maxRows": 1,
               **more}  # fmt: skip
        return on_screen(tmp_path, _MINE_DOM + rows + setup, ui.CANCEL_EXCHANGE_JS, arg)

    out = cancel()
    assert out["log"] == ["linha:3", "confirmou"] and out["r"] == {"ok": True, "detail": []}
    # A que já trocou uma parte: pelo tamanho com que nasceu e o preço, com o resto ou o número velho.
    for diamonds, gold in ((6, 4_302_000), (10, 7_170_000)):
        out = cancel("list.kids[0].remove();", diamonds=diamonds, gold=gold)
        assert out["log"][0] == "linha:2" and out["r"]["detail"] == ["restavam 6 de 10"]
    # Duas que servem e só uma do robô: não escolhe. Com as duas dele, a que resta como o pedido.
    assert cancel(gold=7_170_000)["r"]["why"] == "ambigua"
    assert cancel(gold=7_170_000, maxRows=2)["log"][0] == "linha:1"
    # Nasceu de outro tamanho: é outra ordem, mesmo com os mesmos números hoje.
    out = cancel(gold=7_190_000)
    assert out["r"] == {"ok": False, "why": "nao_achei"} and out["log"] == []
    # O jogo recusou por escrito, com a linha lá ou já sem ela (vendeu no mesmo instante). O aviso de
    # outra área não é resposta nossa.
    out = cancel("state.error = 'Calma — muitos cancelamentos seguidos.';")
    assert out["r"]["why"] == "recusado" and out["open"] == 0
    for text in ("Este anuncio ja foi encerrado.",
                 "Nao foi possivel encerrar (o anuncio mudou de estado)."):  # fmt: skip
        out = cancel(f"state.error = '{text}'; state.gone = true;")
        assert out["r"]["why"] == "recusado" and out["r"]["detail"] == [text]
    out = cancel("state.error = 'Saldo insuficiente no fundo da guilda.'; state.gone = true;")
    assert out["r"]["ok"] is True
    # A pergunta cita outra ordem: mantém.
    out = cancel("state.cites = '100 Diamantes';")
    assert out["r"]["why"] == "confirmacao_diferente" and out["log"] == ["linha:3", "manter"]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_cancel_listing_matches_price_quantity_and_currency_as_whole(tmp_path: Path) -> None:
    # Todos os anúncios em 💎 dizem "1": a quantidade tem de ser a exata ("Vendido: 64 de 74" não é
    # ela) e o preço, na moeda dele (o 1 em ouro não é o do robô).
    rows = """
      row('Pedra de Encantamento', 64, gold(1));
      row('Pedra de Encantamento', 10, dia(1), 'Vendido: 64 de 74 · recebido 57');
      row('Pedra de Encantamento', 64, dia(1));
      row('Pedra de Encantamento Bruta', 64, dia(1));
      row('Pedra de Encantamento', 1, gold(194998));
    """
    name = "Pedra de Encantamento"

    def cancel(setup: str = "", **more: object) -> dict[str, Any]:
        arg = {"name": name, "quote": "1", "coin": "slMoneyDia", "quantity": 64, "maxRows": 1,
               **more}  # fmt: skip
        return on_screen(tmp_path, _MINE_DOM + rows + setup, ui.CANCEL_LISTING_JS, arg)

    out = cancel()
    assert out["r"] == {"ok": True} and out["log"] == ["linha:3", "confirmou"]
    assert cancel(quantity=30)["r"]["why"] == "nao_achei"
    # Só sobrou o de ouro: em 💎 não há nada a tirar.
    out = cancel("list.kids[2].remove();")
    assert out["r"]["why"] == "nao_achei" and out["log"] == []
    # Dois iguais e o robô só tem um: não escolhe.
    assert cancel(f"row('{name}', 64, dia(1));")["r"]["why"] == "ambigua"
    assert cancel(f"row('{name}', 64, dia(1));", maxRows=2)["log"][0] == "linha:3"
    # Em ouro, sem quantidade.
    out = cancel(quote="194.998", coin="slMoneyGold", quantity=None)
    assert out["log"] == ["linha:5", "confirmou"]
    # A pergunta cita outro item, ou é outra pergunta: mantém e não deixa nada aberto.
    out = cancel("state.cites = 'Pedra de Encantamento \\u00d7100';")
    assert out["r"]["why"] == "confirmacao_inesperada" and out["log"][-1] == "manter"
    out = cancel("state.title = 'Baixar o preço?';")
    assert out["r"]["why"] == "confirmacao_inesperada" and out["log"][-1] == "fundo"
    assert out["open"] == 0


# --- anunciar item (28/12) -----------------------------------------------------------------------
# "Vender" abre o formulário: a busca, a mochila (nome e quantidade em elementos separados), e depois
# moeda, duração, preço e quantidade. Trocar a moeda apaga o preço; a duração começa em "1 dia".
_SELL_DOM = """
const X = '\\u00a0\\u00d7';
const state = {coin: 'Ouro', days: '1 dia', stuck: '', error: '', title: 'Anunciar no mercado',
  bag: [['Pedra de Encantamento Bruta', 3], ['Pedra de Encantamento', 85]], net: null, unit: null};
const open = btn('.mkCriarBt', 'Vender', () => {
  const back = el('div.slModalFundo');
  const shut = (how) => () => { log.push(how); back.remove(); };
  back.onclick = shut('fundo');
  const find = el('input.mkBuscaInput'), pick = el('div.mkEscolha'), chosen = el('div.mkEscolhido');
  const form = el('div.mkForm'), sum = el('div.mkResumo'), fail = el('div.mkErro');
  const price = el('input.mkPrecoInput'), qty = el('input.slInput');
  let item = null;
  const value = (n) => (state.coin === 'Ouro' ? gold : dia)(n);
  const line = (label, n) => el('div.mkResumoLinha', el('span.mkResumoRot', label), el('span.mkResumoVal', value(n)));
  const draw = () => {
    const n = Number(qty.value), u = Number(price.value), total = n * u;
    const fee = state.coin === 'Ouro' ? total / 10 : Math.max(1, Math.round(total / 10));
    sum.replace(el('p.mkResumoItem', 'Você está anunciando: ', el('b', item[0]), ...(n > 1 ? [el('em', X + br(n))] : [])),
      ...(n > 1 ? [line('Preço unitário', state.unit || u)] : []), line('Total', total),
      ...(state.coin === 'Ouro' ? [] : [line('Garantia do anúncio', 1)]),
      line('Você receberá', state.net || total - fee));
  };
  const opt = (kind, label) => btn('.mkSegBt' + (state[kind] === label ? '.on' : ''), label, () => {
    log.push(label);
    if (state.stuck === label) return;
    state[kind] = label;
    if (kind === 'coin') price.value = '';
    fields();
  });
  const fields = () => form.replace(opt('coin', 'Ouro'), opt('coin', 'Diamante'), opt('days', '1 dia'),
    opt('days', '2 dias'), price, el('div.mkQtdLinha', qty, btn('.mkMaxBt', 'Máx', () => { qty.value = qty.max; draw(); })));
  find.oninput = () => pick.replace(...state.bag.filter(([n]) => n.includes(find.value)).map((one) =>
    btn('.mkTile', '', () => {
      item = one; qty.max = String(one[1]); qty.value = '1';
      chosen.replace(el('b', one[0]));
      fields();
    })));
  const label = pick.replace.bind(pick);
  pick.replace = (...tiles) => {
    const shown = state.bag.filter(([n]) => n.includes(find.value));
    tiles.forEach((t, k) => {
      t.append(el('span.mkTileNome', shown[k][0]), el('em.mkTileQtd', X + br(shown[k][1])));
      t.disabled = shown[k][2] === 'travada';
    });
    label(...tiles);
  };
  price.oninput = draw;
  qty.oninput = draw;
  const go = btn('.mkComprar', 'Anunciar', () => {
    log.push('anunciou:' + qty.value + 'x' + price.value + ':' + state.coin + ':' + state.days);
    if (state.error) fail.replace(el('span.mkErroTxt', state.error)); else back.remove();
  });
  back.append(el('div.slModal.mkModalCard', el('h3.slModalTitle', state.title), find, pick, chosen,
    form, sum, fail, el('div.slModalActions', btn('', 'Cancelar', shut('cancelar')), go)));
  body.append(back);
});
body.append(el('div.slWin.slPanel-market', open));
"""


def _sell(tmp_path: Path, setup: str = "", **arg: object) -> dict[str, Any]:
    stones = {"name": "Pedra de Encantamento", "price": 1, "quote": "1", "currency": "Diamante",
              "quantity": 64, "receive": "58", "deposit": True}  # fmt: skip
    return on_screen(tmp_path, _SELL_DOM + setup, ui.SELL_ITEM_JS, {**stones, **arg})


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_an_item_is_listed_only_with_the_summary_currency_and_two_days(tmp_path: Path) -> None:
    out = _sell(tmp_path)
    assert out["r"]["ok"] and out["open"] == 0
    assert out["log"] == ["Diamante", "2 dias", "anunciou:64x1:Diamante:2 dias"]
    # Em ouro, tudo o que há na mochila ("Máx").
    out = _sell(tmp_path, price=200_000, quote="200.000", currency="Ouro", quantity=None,
                receive=None, deposit=False)  # fmt: skip
    assert out["log"][-1] == "anunciou:85x200000:Ouro:2 dias"
    # Nunca com o que não bate: a moeda ou a duração que não pegou, o líquido e o preço de cada um
    # (o número é inteiro: 200.000 não passa por 20.000).
    for setup, arg, said in (
        ("state.stuck = 'Diamante';", {}, "em Diamante"),
        ("state.stuck = '2 dias';", {}, "prazo de 2 dias desligado"),
        ("state.net = 57;", {}, "Você receberá 57"),
        ("state.unit = 200000;", {"price": 20_000, "quote": "20.000", "currency": "Ouro",
                                  "receive": None, "deposit": False}, "Preço unitário 200.000"),
    ):  # fmt: skip
        out = _sell(tmp_path, setup, **arg)
        assert out["r"]["why"] == "resumo" and said in " ".join(out["r"]["detail"])
        assert out["log"][-1] == "cancelar" and out["open"] == 0


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_a_listing_form_never_stays_open_and_a_refusal_is_told(tmp_path: Path) -> None:
    out = _sell(tmp_path, "state.error = 'Você já tem 40 anúncios ativos (limite 40).';")
    assert out["r"]["why"] == "recusado" and "40 anúncios" in out["r"]["detail"][0]
    assert out["log"][-1] == "cancelar" and out["open"] == 0
    # Sem resposta, o anúncio pode ter saído: quem decide é o protocolo.
    out = _sell(tmp_path, "state.error = 'O servidor não respondeu a tempo.';")
    assert out["r"]["ok"] is True and out["open"] == 0
    # Um formulário que não é o de anunciar.
    out = _sell(tmp_path, "state.title = 'Vender para a loja';", until=START_MS + 3000)
    assert out["r"] == {"ok": False, "why": "sem_modal", "detail": ["Vender para a loja"]}
    assert out["log"] == ["fundo"] and out["open"] == 0


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_stones_in_two_piles_are_listed_from_the_biggest_one(tmp_path: Path) -> None:
    # 30/12: 226 pedras em duas pilhas, e a venda parou por horas em "o keeper não escolheu".
    gold = {"price": 100, "quote": "100", "currency": "Ouro", "receive": None, "deposit": False}
    big = "state.bag.push(['Pedra de Encantamento', 1200]);"
    out = _sell(tmp_path, big, quantity=90, **gold)
    assert out["r"]["ok"] and out["log"][-1] == "anunciou:90x100:Ouro:2 dias"
    # A maior já foi recusada pelo jogo (vinculada à conta): vai a seguinte, inteira.
    out = _sell(tmp_path, big, quantity=90, skip=1, **gold)
    assert out["r"]["ok"] and out["log"][-1] == "anunciou:85x100:Ouro:2 dias"
    assert _sell(tmp_path, big, quantity=90, skip=2, **gold)["r"]["why"] == "sem_item"
    # A maior está travada pelo jogo (cadeado ou espera): vai a outra, até onde ela dá.
    out = _sell(tmp_path, big.replace("1200", "1200, 'travada'"), quantity=90, **gold)
    assert out["r"]["ok"] and out["log"][-1] == "anunciou:85x100:Ouro:2 dias"
    # Em 💎 o líquido foi calculado para a quantidade toda: sem pilha que chegue, não anuncia.
    out = _sell(
        tmp_path, "state.bag.push(['Pedra de Encantamento', 12]);", quantity=90, receive="81"
    )
    assert out["r"]["why"] == "pilha_menor" and out["log"][-1] == "cancelar" and out["open"] == 0
    # A guarda fica na bolsa mesmo com a conta do robô velha: de 85, com 60 guardadas, saem 25; com
    # 82 guardadas sobram 3, menos que o mínimo de um anúncio.
    out = _sell(tmp_path, "", quantity=90, keep=60, minimum=5, **gold)
    assert out["r"]["ok"] and out["log"][-1] == "anunciou:25x100:Ouro:2 dias"
    out = _sell(tmp_path, "", quantity=90, keep=82, minimum=5, **gold)
    assert out["r"]["why"] == "pilha_menor" and out["log"][-1] == "cancelar"
    # Todas travadas: não há o que anunciar.
    out = _sell(tmp_path, "state.bag[1].push('travada');")
    assert out["r"]["why"] == "sem_item" and out["open"] == 0
