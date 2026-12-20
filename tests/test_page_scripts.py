"""Os scripts que rodam na página do jogo são strings Python: um escape errado (`\\n` virando quebra
de linha dentro de uma regex) só aparecia em produção. Aqui cada um passa pelo parser do node
(29/11: o "Reivindicar tudo" novo quebrou três ciclos seguidos por isso)."""

from __future__ import annotations

import json
import shutil
import subprocess
import warnings
from pathlib import Path
from typing import Any

import pytest

from app.market import modals, ui
from app.routines import cards_ui, dungeon_ui, mine_ui

NODE = shutil.which("node")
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


def test_fx_quality_script_only_touches_the_game_origin(tmp_path: Path) -> None:
    from app.game import fx_quality_script

    script = fx_quality_script("https://levelingidle2d.com.br/jogar", "baixo")
    assert '=== "levelingidle2d.com.br"' in script
    assert "'leveling.fx-quality', \"baixo\"" in script
    if NODE is None:
        return
    # Roda no node com um location/localStorage de mentira: grava na origem do jogo e só nela.
    for host, expected in (("levelingidle2d.com.br", "baixo"), ("accounts.google.com", "null")):
        source = tmp_path / f"{host}.js"
        source.write_text(
            "const store = {}; globalThis.localStorage = {setItem: (k, v) => { store[k] = v; }};\n"
            f"globalThis.location = {{hostname: '{host}'}};\n{script}\n"
            "console.log(store['leveling.fx-quality'] ?? 'null');\n",
            encoding="utf-8",
        )
        result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
            [str(NODE), str(source)], capture_output=True, text=True, timeout=30
        )
        assert result.returncode == 0, result.stderr[-800:]
        assert result.stdout.strip() == expected


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_sell_item_finds_the_tile_with_the_quantity_in_front(tmp_path: Path) -> None:
    # 30/11 10:00: o ladrilho do jogo traz a quantidade na frente (sinal de vezes + número + nome,
    # sonda de 29/11) e a busca pelo texto que começa com o nome deu "sem_item". O nome sem a
    # quantidade tem de casar, e só ele.
    script = ui.SELL_ITEM_JS
    line = next(x for x in script.splitlines() if x.strip().startswith("const bare"))
    source = tmp_path / "bare.js"
    source.write_text(
        "const txt = (s) => s.replace(/\\s+/g, ' ').trim();\n"
        + line.strip()
        + "\nconsole.log(JSON.stringify([bare('\u00d726\\nPedra de Encantamento'),"
        " bare('\u00d73 Pedra de Encantamento Bruta'), bare('Cinto de Mago')]));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=30, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    assert result.stdout.strip() == (
        '["Pedra de Encantamento","Pedra de Encantamento Bruta","Cinto de Mago"]'
    )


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
const marketWin = {innerText: 'MERCADO Câmbio'};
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


# Compra de chave pela vitrine (01/12 10:40 ao vivo): o COMPRAR redesenha o MESMO modal com
# "Voltar" e "Confirmar compra" (bundle público de 01/12: market.actions.buy, common.back,
# market.detail.confirm_purchase; o confirmar também é `.mkComprar`, elemento novo). O total sai
# por extenso (Intl pt-BR). O script antigo procurava a confirmação noutro modal e deixava a janela
# aberta, parando o mercado.
_BUY_DOM = """
const log = [];
const state = {confirmTotal: '3.200.000'};
const box = (on) => ({width: on ? 100 : 0});
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.KeyboardEvent = class {
  constructor(type, init) { this.type = type; this.key = init.key; }
};
globalThis.window = {dispatchEvent: (e) => { log.push('tecla:' + e.key); }};
const times = ' 100.000 \\u00d7 ';
class FakeInput {
  constructor(max) { this.max = String(max); this._v = String(max); }
  dispatchEvent() { return true; }
}
Object.defineProperty(FakeInput.prototype, 'value', {
  get() { return this._v; }, set(v) { this._v = String(v); }, configurable: true,
});
globalThis.HTMLInputElement = FakeInput;
const modals = [];
function button(label, cls, onClick) {
  const b = {innerText: label, disabled: false, isConnected: true, cls,
             getBoundingClientRect: () => box(b.isConnected),
             click: () => { log.push(label); onClick(); }};
  return b;
}
function detail() {
  const qty = new FakeInput(73);
  const m = {open: true, step: 'form', buttons: [], classes: ['slModal', 'mkModalCard']};
  const header = 'CHAVE DO OGRO TIRANO Épico · Tesouro · 73 unidades vendido por jshenrique 17h';
  const total = () => (100000 * Number(qty.value)).toLocaleString('pt-BR');
  Object.defineProperty(m, 'innerText', {get: () => m.step === 'form'
    ? header + ' TOTAL ' + total() + times + qty.value
    : header + ' Total ' + state.confirmTotal + times + qty.value});
  Object.defineProperty(m, 'isConnected', {get: () => m.open});
  m.getBoundingClientRect = () => box(m.open);
  const render = () => {
    m.buttons.forEach((b) => { b.isConnected = false; });
    if (m.step === 'form') {
      m.buttons = [button('Fechar', '', () => { m.open = false; }),
                   button('COMPRAR', 'mkComprar', () => { m.step = 'confirm'; render(); })];
    } else {
      m.buttons = [button('Voltar', '', () => { m.step = 'form'; render(); }),
                   button('Confirmar compra', 'mkComprar', () => { m.open = false; })];
    }
  };
  render();
  m.querySelector = (sel) => {
    if (sel === 'input.mkQtdCompra') return qty;
    if (sel === 'button.mkComprar') return m.buttons.find((b) => b.cls === 'mkComprar') || null;
    if (sel === '.slModalClose') return null;
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  m.querySelectorAll = (sel) => {
    if (sel === 'button') return m.buttons;
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  modals.push(m);
}
const part = (text) => ({innerText: text});
const card = {getBoundingClientRect: () => box(true), click: () => { log.push('card'); detail(); },
  querySelector: (sel) => ({'.mkCardNome': part('Chave do Ogro Tirano \\u00d773'),
    '.mkCardPreco': part('100.000 cada'), '.mkCardPe': part('jshenrique 17h')})[sel]};
const win = {querySelectorAll: (sel) => {
  if (sel === 'button.mkCard') return [card];
  throw new Error('seletor inesperado na janela: ' + sel);
}};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-market' ? win : null),
  querySelectorAll: (sel) => {
    if (sel === '.slModal' || sel === '.slModal.mkModalCard') return modals.filter((m) => m.open);
    throw new Error('seletor inesperado: ' + sel);
  },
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
    assert out["log"] == ["card", "COMPRAR", "Confirmar compra"]
    assert out["r"] == {"ok": True, "detail": ["confirmou"]} and out["open"] == 0
    # O jogo abreviando o total ("3,2M") também cita a conta.
    out = _buy(tmp_path, "state.confirmTotal = '3,2M';")
    assert out["log"][-1] == "Confirmar compra" and out["open"] == 0
    # Conta diferente da pedida: volta, fecha e nunca confirma; a janela não fica aberta.
    out = _buy(tmp_path, "state.confirmTotal = '3.300.000';")
    assert out["log"] == ["card", "COMPRAR", "Voltar", "Fechar"]
    assert out["r"]["ok"] is False and out["r"]["why"] == "confirmacao_diferente"
    assert out["r"]["detail"][-1] == "fechou" and out["open"] == 0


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
const side = {
  get innerText() { return 'MASMORRA EM GRUPO\\nFENDA I\\n' + state.selected; },
  querySelector: (sel) => {
    if (sel === '.slDgSwitch input[type=checkbox]') return sw;
    if (sel === '.slAtlasEnter') return enter;
    if (['.slNumMax', '.slNumInput', '.slDgSoloBtn'].includes(sel)) return null;
    throw new Error('seletor inesperado no lado: ' + sel);
  },
};
const shownTabs = () => tabs.filter((t) => state.dimensional || t.dataset.tab !== 'dimensional');
const panel = {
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
let seals = [mkSeal('Mineração', '141', 'mnSeal'), mkSeal('Nível', '539', '')];
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-hunts') return panel;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.slModal') return [];
    if (sel === '.slHudSeal') return seals;
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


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
                        "auto": True}  # fmt: skip
    # Masmorra de chave: a aba MASMORRAS, como antes; nome que não está na aba não clica em nada.
    arg = json.dumps({"name": "Matriarca Tumular", "tab": "dungeons", "benign": "CHAVE LIBERADA"})
    out = _hunts(tmp_path, "", f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["log"][:2] == ["aba:dungeons", "no:Matriarca Tumular"]
    arg = json.dumps({"name": "Cripta Sem Eco", "tab": "dungeons", "benign": "CHAVE LIBERADA"})
    out = _hunts(tmp_path, "", f"({dungeon_ui.ENTER_JS})({arg})")
    assert out["log"] == ["aba:dungeons"] and out["r"] == {"ok": False, "why": "sem_no"}


# O atlas das abas Caçadas (`hunts`) e Fenda (`rift`), como no bundle de 17/12: só a aba aberta
# está no DOM; trilho de dificuldades, nós da dificuldade escolhida, a faixa da caçada atual (sem
# `data-dif` quando o herói não caça nesta aba, e visível mesmo assim) e o Entrar da escolhida.
_ATLAS_DOM = """
const log = [];
globalThis.setTimeout = (f) => setImmediate(f);
const state = {tab: 'dungeons', rift: true, dif: {hunts: 'normal', rift: 'r1'}, sel: null};
const atlas = {
  hunts: {difs: ['normal', 'pesadelo'], ops: [
    {op: 'op-arauto', dif: 'pesadelo', state: 'available', label: 'Arauto · Nv 300'},
    {op: 'op-lobo', dif: 'normal', state: 'available', label: 'Lobo · Nv 100'}]},
  rift: {difs: ['r1', 'r2'], ops: [
    {op: 'op-fenda', dif: 'r2', state: 'available', label: 'Fenda Rubra · Nv 360'}]},
};
const box = () => ({width: 100});
const cur = () => (state.tab === 'hunts' || (state.tab === 'rift' && state.rift))
  ? atlas[state.tab] : null;
const tabs = ['hunts', 'dungeons', 'rift', 'dimensional'].map((id) => ({
  dataset: {tab: id}, innerText: id.toUpperCase(),
  click: () => { log.push('aba:' + id); state.tab = id; state.sel = null; },
}));
const strip = () => {
  const live = cur().ops.find((o) => o.state === 'live');
  return {dataset: live ? {dif: live.dif} : {}, getBoundingClientRect: box};
};
const ranks = () => cur().difs.map((d) => ({
  dataset: {dif: d},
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
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-hunts') return panel;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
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
    assert out["log"] == ["aba:hunts", "aba:rift"]
    assert out["r"] == {"ok": False, "why": "sem_cacada_atual"}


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


# Formulário "Anunciar no mercado" (04/12, lido no jogo com 7 Pedras na mochila): moeda em
# `button.mkSegBt` (o clique redesenha os botões, e o botão clicado continua sem `on`), preço em
# `input.mkPrecoInput`, quantidade no outro `input.slInput`, RESUMO com a taxa de 10% arredondada
# para cima e, com quantidade acima da mochila, "Escolha uma quantidade entre 1 e N.".
_SELL_DOM = """
const log = [];
const st = {coin: 'Ouro', price: '', qty: '1', max: 7, opened: false, closed: false};
globalThis.setTimeout = (f) => setImmediate(f);
globalThis.Event = class { constructor(t) { this.type = t; } };
class HTMLInputElement {
  constructor(cls, onset) {
    this._v = '';
    this.onset = onset || (() => {});
    this.classList = {contains: (c) => cls.split(' ').includes(c)};
  }
  getBoundingClientRect() { return {width: 100}; }
  dispatchEvent() { this.onset(this._v); }
}
Object.defineProperty(HTMLInputElement.prototype, 'value', {
  get() { return this._v; }, set(v) { this._v = String(v); }, configurable: true,
});
globalThis.HTMLInputElement = HTMLInputElement;
const btn = (text, cls, onclick) => ({
  innerText: text, disabled: false, getBoundingClientRect: () => ({width: 50}),
  classList: {contains: (c) => cls.split(' ').includes(c)},
  click: onclick || (() => log.push('clique:' + text)),
});
let segs = [];
const makeSegs = () => {
  segs = [btn('Mochila', 'mkSegBt mkSegFonte on'), btn('Sombras', 'mkSegBt mkSegFonte'),
    ...['Ouro', 'Diamante'].map((c) => btn(c, 'mkSegBt' + (st.coin === c ? ' on' : ''), () => {
      log.push('moeda:' + c); if (!st.stuck) st.coin = c; makeSegs();
    }))];
};
makeSegs();
const search = new HTMLInputElement('mkBuscaInput');
const price = new HTMLInputElement('slInput mkPrecoInput', (v) => { st.price = v; });
const qty = new HTMLInputElement('slInput', (v) => { st.qty = v; });
const tile = btn('Pedra de Encantamento\\nComum\\n\\u00d77', 'mkTile', () => log.push('item'));
const fixed = [
  btn('M\\u00e1x', '', () => { log.push('max'); st.qty = String(st.max); }),
  btn('2 DIAS', '', () => log.push('2dias')),
  btn('Cancelar', '', () => { log.push('cancelar'); st.closed = true; }),
  btn('CONFIRMAR AN\\u00daNCIO', '', () => { log.push('confirmar'); st.closed = true; }),
];
const br = (n) => String(n).replace(/\\B(?=(\\d{3})+(?!\\d))/g, '.');
const resumo = () => {
  const q = Number(st.qty);
  if (!(q >= 1 && q <= st.max)) {
    return 'RESUMO\\n\\nEscolha uma quantidade entre 1 e ' + st.max + '.';
  }
  const unit = Number(st.price);
  const total = q * unit;
  const fee = Math.ceil(total * 0.1);
  return 'RESUMO\\nVoc\\u00ea est\\u00e1 anunciando:\\nPedra de Encantamento\\n'
    + (q > 1 ? '\\u00d7' + q + '\\nPre\\u00e7o unit\\u00e1rio\\n' + br(unit) + '\\n' : '')
    + 'Total\\n' + br(total) + '\\nTaxa do mercado (10%)\\ni\\n\\u2212\\n' + br(fee)
    + (st.coin === 'Diamante' && !st.bare ? '\\nGarantia do an\\u00fancio\\ni\\n1\\ndevolvida' : '')
    + '\\nVoc\\u00ea receber\\u00e1\\n' + br(total - fee) + '\\nCancelar\\nCONFIRMAR AN\\u00daNCIO';
};
const md = {
  get innerText() { return 'ANUNCIAR NO MERCADO\\n' + resumo(); },
  getBoundingClientRect: () => ({width: st.closed ? 0 : 600}),
  querySelector: (sel) => {
    if (sel === 'input.mkBuscaInput') return search;
    if (sel === 'input.mkPrecoInput') return price;
    throw new Error('seletor inesperado no formulário: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button') return [...segs.slice(0, 2), tile, ...segs.slice(2), ...fixed];
    if (sel === '.mkTile, button') return [tile, ...segs, ...fixed];
    if (sel === 'button.mkSegBt') return segs;
    if (sel === 'input.slInput') return [price, qty];
    if (sel === '.mkTile') return [tile];
    throw new Error('seletor inesperado no formulário: ' + sel);
  },
};
const win = {querySelector: (sel) => {
  if (sel === 'button.mkCriarBt') return btn('ANUNCIAR', 'mkCriarBt', () => { st.opened = true; });
  throw new Error('seletor inesperado na janela: ' + sel);
}};
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-market') return win;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.slModal.mkModalCard') return st.opened && !st.closed ? [md] : [];
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


def _sell(tmp_path: Path, setup: str, arg: dict[str, Any]) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "sell.js"
    arg = {**arg, "until": 9_999_999_999_999}
    source.write_text(
        _SELL_DOM + setup + f"\n({ui.SELL_ITEM_JS})({json.dumps(arg)})"
        ".then((r) => console.log(JSON.stringify({r, log})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_stones_are_listed_at_one_diamond_in_lots_with_the_net_checked(tmp_path: Path) -> None:
    stone = {"name": "Pedra de Encantamento", "price": 1, "quote": "1", "currency": "Diamante"}
    out = _sell(tmp_path, "st.max = 25;", {**stone, "quantity": 10, "receive": "9"})
    # A moeda liga mesmo com o botão redesenhado depois do clique (04/12: o primeiro rascunho lia
    # o `on` no botão clicado e cancelava tudo).
    assert out["log"] == ["item", "moeda:Diamante", "2dias", "confirmar"]
    assert out["r"]["ok"] is True and "Você receberá | 9" in out["r"]["detail"][0]
    # Mais do que há na mochila: o jogo pede outra quantidade, o RESUMO não bate e cancela.
    out = _sell(tmp_path, "", {**stone, "quantity": 10, "receive": "9"})
    assert out["log"][-1] == "cancelar" and "confirmar" not in out["log"]
    assert out["r"]["why"] == "resumo"
    # Líquido diferente do esperado (taxa mudou): não anuncia.
    out = _sell(tmp_path, "st.max = 25;", {**stone, "quantity": 10, "receive": "10"})
    assert out["r"]["why"] == "resumo" and "confirmar" not in out["log"]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_stones_never_go_out_in_gold_by_mistake(tmp_path: Path) -> None:
    # 10 pedras a 1 de ouro dão o mesmo "Você receberá | 9" do anúncio a 1💎, e a Pedra vale mais
    # de 250k de ouro: a moeda se confere pelo botão ligado e pela linha da garantia, que só vem
    # com preço em 💎 (revisão de 04/12).
    stone = {"name": "Pedra de Encantamento", "price": 1, "quote": "1", "currency": "Diamante",
             "quantity": 10, "receive": "9", "deposit": True}  # fmt: skip
    # O clique na moeda não pegou: o formulário segue em Ouro.
    out = _sell(tmp_path, "st.max = 25; st.stuck = true;", stone)
    assert out["r"] == {"ok": False, "why": "resumo", "detail": ["moeda Diamante desligada"]}
    assert out["log"][-1] == "cancelar" and "confirmar" not in out["log"]
    # O botão diz Diamante e o RESUMO veio sem a garantia (é o de um anúncio em ouro).
    out = _sell(tmp_path, "st.max = 25; st.bare = true;", stone)
    assert out["r"]["why"] == "resumo" and "confirmar" not in out["log"]
    assert "Garantia" not in out["r"]["detail"][0]
    # Com a garantia no RESUMO, vai.
    out = _sell(tmp_path, "st.max = 25;", stone)
    assert out["r"]["ok"] is True and out["log"][-1] == "confirmar"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_summary_numbers_match_whole_not_as_a_prefix(tmp_path: Path) -> None:
    # "| 9" não passa por "| 90", nem "x10" por "x100" (revisão de 04/12).
    stone = {"name": "Pedra de Encantamento", "currency": "Diamante", "deposit": True}
    # 10 pedras a 10💎 rendem 90💎: quem esperava 9 não confirma.
    ten = {**stone, "price": 10, "quote": "10", "quantity": 10, "receive": "9"}
    out = _sell(tmp_path, "st.max = 200;", ten)
    assert out["r"]["why"] == "resumo" and "Você receberá | 90" in out["r"]["detail"][0]
    assert "confirmar" not in out["log"]
    # O campo de quantidade ficou com 100 e o roteiro esperava 10.
    setup = "st.max = 200; qty.onset = () => { st.qty = '100'; };"
    out = _sell(tmp_path, setup, {**stone, "price": 1, "quote": "1", "quantity": 10,
                                  "receive": "90"})  # fmt: skip
    assert out["r"]["why"] == "resumo" and "\u00d7100" in out["r"]["detail"][0]
    assert "confirmar" not in out["log"]


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_items_in_gold_still_go_with_max(tmp_path: Path) -> None:
    arg = {"name": "Pedra de Encantamento", "price": 258_496, "quote": "258.496",
           "currency": "Ouro", "quantity": None, "receive": None}  # fmt: skip
    out = _sell(tmp_path, "", arg)
    assert out["log"] == ["item", "max", "2dias", "confirmar"]
    assert out["r"]["ok"] is True


# "Minhas vendas" com anúncios de Pedra do robô a 1💎 (06/12) e um em ouro: o preço "1" aparece em
# quase toda linha ("1d"), então em 💎 preço e quantidade valem como números inteiros.
_MY_SALES_DOM = """
const log = [];
const modals = [];
function row(i, text) {
  const btn = {innerText: 'Cancelar', click: () => {
    log.push('linha:' + i);
    const confirm = {innerText: 'Cancelar anúncio', click: () => { log.push('confirmou'); }};
    modals.push({innerText: 'CANCELAR ANÚNCIO?', querySelectorAll: () => [confirm]});
  }};
  return {innerText: text, querySelector: (sel) => (sel === 'button.mkCancelar' ? btn : null),
          querySelectorAll: () => [btn]};
}
const rows = [];
const tab = {innerText: 'Minhas vendas', click: () => { log.push('aba'); }};
const win = {querySelectorAll: (sel) => {
  if (sel === '.slTab') return [tab];
  if (sel === '.mkLinha.st-ativo') return rows;
  throw new Error('seletor inesperado na janela: ' + sel);
}};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-market' ? win : null),
  querySelectorAll: (sel) => {
    if (sel === '.slModal') return modals;
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


def _cancel_listing(tmp_path: Path, rows: list[str], arg: dict[str, Any]) -> dict[str, Any]:
    assert NODE is not None
    setup = "".join(f"rows.push(row({i}, {json.dumps(t)}));\n" for i, t in enumerate(rows))
    full = {"name": "Pedra de Encantamento", "until": 4102444800000, **arg}
    source = tmp_path / "cancel.js"
    source.write_text(
        _MY_SALES_DOM + setup + f"\n({ui.CANCEL_LISTING_JS})({json.dumps(full)})"
        ".then((r) => console.log(JSON.stringify({r, log})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_cancel_listing_in_diamonds_matches_price_and_quantity_as_whole_numbers(
    tmp_path: Path,
) -> None:
    rows = ["Pedra de Encantamento \u00d710 1 cada 1d 23h Cancelar",
            "Pedra de Encantamento \u00d760 1 cada 1d 20h Cancelar",
            "Pedra de Encantamento \u00d725 194.998 cada 1d 23h Cancelar",
            "Cinto de Mago \u00d71 1 cada 1d 2h Cancelar"]  # fmt: skip
    out = _cancel_listing(tmp_path, rows, {"quote": "1", "quantity": 60, "maxRows": 1})
    assert out["r"] == {"ok": True} and out["log"] == ["aba", "linha:1", "confirmou"]
    out = _cancel_listing(tmp_path, rows, {"quote": "1", "quantity": 10, "maxRows": 1})
    assert out["log"] == ["aba", "linha:0", "confirmou"]  # o 10 não é o começo do 100
    # Sem a linha: não cancela nada e conta o que viu, para achar a diferença.
    out = _cancel_listing(tmp_path, rows, {"quote": "1", "quantity": 30, "maxRows": 1})
    assert out["r"]["why"] == "nao_achei" and out["log"] == ["aba"]
    assert out["r"]["detail"][0].startswith("Pedra de Encantamento \u00d710")
    # Duas linhas iguais: só cancela se as duas forem do robô (maxRows).
    twins = [rows[0], rows[0].replace("23h", "22h"), rows[2]]
    out = _cancel_listing(tmp_path, twins, {"quote": "1", "quantity": 10, "maxRows": 1})
    assert out["r"] == {"ok": False, "why": "ambigua"} and out["log"] == ["aba"]
    out = _cancel_listing(tmp_path, twins, {"quote": "1", "quantity": 10, "maxRows": 2})
    assert out["log"] == ["aba", "linha:0", "confirmou"]
    # Em ouro, como sempre: nome e preço.
    out = _cancel_listing(tmp_path, rows, {"quote": "194.998", "quantity": None, "maxRows": 1})
    assert out["log"] == ["aba", "linha:2", "confirmou"]


# --- "Trocar" do câmbio (ordem cruzada, 13/12) ---------------------------------------------------
# A lista "Ofertas de jogadores" e o confirm do jogo como o bundle público de 13/12 desenha.

_TAKE_DOM = """
const log = [];
const state = {said: 'Você recebe 10 e paga 6.400.000. Confirmar a troca?', pressed: 'sell'};
const box = (on) => ({width: on ? 100 : 0});
const modals = [];
const el = (text, extra = {}) => ({innerText: text, getBoundingClientRect: () => box(true),
  ...extra});
function confirmModal() {
  const m = {open: true, classes: ['slModal']};
  const btn = (label, then) => ({innerText: label, disabled: false,
    getBoundingClientRect: () => box(m.open), click: () => { log.push(label); then(); }});
  m.buttons = [btn('Cancelar', () => { m.open = false; }),
               btn('Trocar', () => { m.open = false; })];
  Object.defineProperty(m, 'innerText', {get: () => 'Câmbio ' + state.said + ' 1 = 640.000'});
  Object.defineProperty(m, 'isConnected', {get: () => m.open});
  m.getBoundingClientRect = () => box(m.open);
  m.querySelectorAll = (sel) => {
    if (sel === 'button') return m.buttons;
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  m.closest = () => ({click: () => { log.push('fundo'); m.open = false; }});
  modals.push(m);
}
function row(seller, get, pay, mine = false) {
  const lados = [el('Você recebe ' + get, {querySelector: () => el(get)}),
                 el('Você paga ' + pay, {querySelector: () => el(pay)})];
  const button = {innerText: mine ? 'Cancelar' : 'Trocar', disabled: false, title: '',
                  click: () => { log.push('linha:' + seller); confirmModal(); }};
  return el(seller, {classList: {contains: (c) => c === 'cbMinha' && mine},
    querySelector: (sel) => ({'.cbVendedor': el(seller), 'button.cbComprar': button})[sel],
    querySelectorAll: (sel) => { if (sel === '.cbLado') return lados; throw new Error(sel); }});
}
const rows = {buy: [row('mear', '10', '6.400.000', true), row('outro', '10', '6.500.000'),
                    row('pressa', '10', '6.400.000')],
              sell: [row('pressa', '6.400.000', '10')]};
const side = (id, label) => el(label, {getAttribute: () => String(state.pressed === id),
  click: () => { log.push('lado:' + id); state.pressed = id; }});
const sides = [side('buy', 'Comprar diamantes você paga em ouro'),
               side('sell', 'Vender diamantes você recebe ouro')];
const win = {querySelectorAll: (sel) => {
  if (sel === '.slTab') return [el('Câmbio', {click: () => log.push('aba')})];
  if (sel === 'button.cbLadoBt') return sides;
  if (sel === '.cbLinha') return rows[state.pressed];
  throw new Error('seletor inesperado na janela: ' + sel);
}};
globalThis.document = {
  querySelector: (sel) => (sel === '.slWin.slPanel-market' ? win : null),
  querySelectorAll: (sel) => {
    if (sel === '.slModal') return modals.filter((m) => m.open);
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""


def _take(tmp_path: Path, setup: str, **arg: object) -> dict[str, Any]:
    assert NODE is not None
    source = tmp_path / "take.js"
    full = {"side": "Comprar diamantes", "seller": "pressa", "get": "10", "pay": "6.400.000",
            "until": 4102444800000, **arg}  # fmt: skip
    source.write_text(
        _TAKE_DOM + setup + f"\n({ui.TAKE_EXCHANGE_JS})({json.dumps(full)}).then((r) => "
        "console.log(JSON.stringify({r, log, open: modals.filter((m) => m.open).length})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-800:]
    out: dict[str, Any] = json.loads(result.stdout)
    return out


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_take_picks_the_sellers_row_and_confirms_only_the_exact_trade(tmp_path: Path) -> None:
    out = _take(tmp_path, "")
    # Lado certo, a linha do vendedor com os dois valores (nem a nossa nem a de outro preço).
    assert out["log"] == ["aba", "lado:buy", "linha:pressa", "Trocar"]
    assert out["r"] == {"ok": True} and out["open"] == 0
    # O confirm cita outra conta: cancela e nunca troca.
    out = _take(tmp_path, "state.said = 'Você recebe 10 e paga 6.500.000. Confirmar a troca?';")
    assert out["log"][-1] == "Cancelar" and "Trocar" not in out["log"]
    assert out["r"]["ok"] is False and out["r"]["why"] == "confirmacao_diferente"
    assert out["open"] == 0
    # O número tem que ser inteiro: 100 não é 10.
    out = _take(tmp_path, "state.said = 'Você recebe 100 e paga 6.400.000. Confirmar a troca?';")
    assert out["r"]["why"] == "confirmacao_diferente" and "Trocar" not in out["log"]
    out = _take(tmp_path, "state.said = 'Você recebe 10 e paga 6.400.000.000. Confirmar a troca?';")
    assert out["r"]["why"] == "confirmacao_diferente" and "Trocar" not in out["log"]
    # Sem a linha (o vendedor tirou a oferta): nada é clicado além do lado.
    out = _take(tmp_path, "", seller="sumiu", until=0)
    assert out["r"] == {"ok": False, "why": "nao_achei"} and "Trocar" not in out["log"]
    # Vender no lance: o outro lado da lista.
    out = _take(tmp_path, "state.pressed = 'buy'; state.said = "
                "'Você recebe 6.400.000 e paga 10. Confirmar a troca?';",
                side="Vender diamantes", get="6.400.000", pay="10")  # fmt: skip
    assert out["log"] == ["aba", "lado:sell", "linha:pressa", "Trocar"] and out["r"]["ok"]
