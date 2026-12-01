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

from app.market import ui
from app.routines import dungeon_ui

NODE = shutil.which("node")
SCRIPTS = {
    f"{mod.__name__}.{name}": value
    for mod in (ui, dungeon_ui)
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


@pytest.mark.parametrize("module", [ui, dungeon_ui], ids=["ui", "dungeon_ui"])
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


# DOM mínimo para os modais (o jogo monta `.slModal.<classe>` > h3, `.slModalBody`,
# `.slModalActions` > `button.slBtn`, cP/K do app-core-*.js lido em 01/12). Cada clique vai para
# `log`; o botão que fecha tira o modal da tela.
_MODAL_DOM = """
const log = [];
const modals = [];
function modal(id, cls, text, actions, body) {
  const m = {id, open: true, innerText: text};
  m.classList = {contains: (c) => cls.split(' ').includes(c)};
  m.getBoundingClientRect = () => ({width: m.open ? 400 : 0});
  const btn = ([label, closes]) => ({innerText: label, disabled: false,
    getBoundingClientRect: () => ({width: m.open ? 80 : 0}),
    click: () => { log.push(id + ':' + label); if (closes) m.open = false; }});
  m.actions = actions.map(btn);
  m.body = body.map(btn);
  m.querySelectorAll = (sel) => {
    if (sel === ':scope > .slModalActions > button') return m.actions;
    throw new Error('seletor inesperado no modal: ' + sel);
  };
  modals.push(m);
}
const none = (sel) => {
  if (sel === '*' || sel === '.slWin' || sel === '.twAfk,.dbkAfk') return [];
  throw new Error('seletor inesperado: ' + sel);
};
globalThis.window = {innerWidth: 1280, innerHeight: 720};
globalThis.document = {
  body: {textContent: '', querySelectorAll: none},
  querySelectorAll: (sel) => sel === '.slModal' ? modals.filter((m) => m.open) : none(sel),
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
modal('a', 'slModal lcBackModal', coliseu, [['VER LOJA', true], ['CONTINUAR', true]],
      [['LIGAR', false]]);
modal('b', 'slModal lcBackModal', coliseu, [['CONTINUAR', true]], []);
"""
_UNKNOWN = "modal('c', 'slModal outro', 'OUTRA COISA', [['CONTINUAR', true]], []);"


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_close_modals_clicks_only_continue_on_the_coliseum_summary(tmp_path: Path) -> None:
    # 30/11 21:34: dois "De volta do Coliseu" empilhados pararam o mercado a noite toda. Fecha os
    # dois pelo "Continuar"; "Ver loja", o botão de ligar a liga e o modal desconhecido ficam.
    known = json.dumps(ui.known_modals_arg())
    setup = _COLISEU_TWICE + _UNKNOWN
    out = _run_modal_dom(tmp_path, setup, f"({ui.CLOSE_MODALS_JS})({{known: {known}}})")
    assert out["log"] == ["a:CONTINUAR", "b:CONTINUAR"]
    assert out["r"] == {"ok": True, "detail": ["fechou De volta do Coliseu"] * 2}


@pytest.mark.skipif(NODE is None, reason="node não instalado")
def test_prepare_closes_the_coliseum_summary_and_still_stops_on_unknown_modals(
    tmp_path: Path,
) -> None:
    arg = json.dumps({"benign": ui.BENIGN_MODALS, "system": list(ui.SYSTEM_WINDOWS),
                      "own": list(ui.MARKET_WINDOWS), "popups": ui.POPUP_TITLES,
                      "known": ui.known_modals_arg()})  # fmt: skip
    out = _run_modal_dom(tmp_path, _COLISEU_TWICE, f"({ui.PREPARE_JS})({arg})")
    assert out["r"] == {"ok": True, "closed": 0, "detail": ["fechou De volta do Coliseu"] * 2}
    setup = _COLISEU_TWICE + _UNKNOWN
    out = _run_modal_dom(tmp_path, setup, f"({ui.PREPARE_JS})({arg})")
    assert out["log"] == ["a:CONTINUAR", "b:CONTINUAR"]
    assert out["r"] == {"ok": False, "why": "modal", "detail": ["OUTRA COISA"]}
