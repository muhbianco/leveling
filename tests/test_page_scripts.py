"""Os scripts que rodam na página do jogo são strings Python: um escape errado (`\\n` virando quebra
de linha dentro de uma regex) só aparecia em produção. Aqui cada um passa pelo parser do node
(29/11: o "Reivindicar tudo" novo quebrou três ciclos seguidos por isso)."""

from __future__ import annotations

import shutil
import subprocess
import warnings
from pathlib import Path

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
