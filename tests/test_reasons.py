"""Os motivos em português (dono, 20/12: "Vamos melhorar só os feedbacks mesmo"): cada código que
os scripts das telas devolvem numa recusa tem frase própria, e nenhuma frase mostra o código."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.reasons import TEXTS, explain, known, say

ROOT = Path(__file__).resolve().parents[1]
ROUTINES = ROOT / "app" / "routines"
SCRIPTS = [ROUTINES / "dungeon_ui.py", ROUTINES / "mine_ui.py", ROUTINES / "cards_ui.py",
           ROUTINES / "throne_ui.py", ROOT / "app" / "market" / "ui.py"]  # fmt: skip
# As recusas: `{ok: false, why: '...'}`, `fail('...')`, `why = '...'` e os `Result(False, "...")`.
FAILS = [
    re.compile(r"ok: false, why: '([a-z_]+)'"),
    re.compile(r"fail\('([a-z_]+)'"),
    re.compile(r"\bno\('([a-z_]+)'"),
    re.compile(r"return '((?:sem|nao)_[a-z_]+)'"),
    re.compile(r"T\.why = '([a-z_]+)'"),
    re.compile(r"\bwhy = '([a-z_]+)'"),
    re.compile(r"Result\(False, \"([a-z_]+)\""),
]


def script_codes() -> set[str]:
    codes: set[str] = set()
    for path in SCRIPTS:
        text = path.read_text(encoding="utf-8")
        for pattern in FAILS:
            codes.update(pattern.findall(text))
    return codes


def test_the_scripts_still_return_codes() -> None:
    # Guarda do próprio teste: os padrões acima ainda acham as recusas.
    assert {"sem_botao_do_grupo", "sem_detalhe", "sem_item", "entrar_desligado"} <= script_codes()


@pytest.mark.parametrize("code", sorted(script_codes()))
def test_every_refusal_code_has_a_sentence(code: str) -> None:
    # Código com parte variável (`'sem_portal_' + name`): o do portal vermelho.
    full = code + "vermelho" if code.endswith("_") else code
    assert known(full), f"falta a frase de {code!r} em app/reasons.py"


@pytest.mark.parametrize(
    ("code", "sentence"),
    [
        ("sem_bilhete_vermelho", "o jogo não tem bilhete vermelho"),
        ("sem_bilhete_azul", "o jogo não tem bilhete azul"),
        ("sem_portal_dourado", "o portal dourado não apareceu"),
        ("estado_locked", "o destino não está liberado no jogo"),
        ("mercado: sem_janela", "o mercado: a janela do jogo não abriu"),
        ("TimeoutError", "a tela do jogo demorou demais para responder"),
        ("", "sem motivo"),
    ],
)
def test_codes_with_a_variable_part(code: str, sentence: str) -> None:
    assert explain(code) == sentence


def test_an_unknown_code_keeps_the_code_for_whoever_fixes_it() -> None:
    assert not known("codigo_novo")
    assert explain("codigo_novo").endswith("(codigo_novo)")


def test_say_shows_the_game_text_only_when_it_helps() -> None:
    assert say("entrar_desligado", "Praça de novo em 3:20") == (
        "o jogo deixou o botão Entrar desligado (Praça de novo em 3:20)"
    )
    assert say("sem_detalhe", "#lst-918") == explain("sem_detalhe")
    assert say("entrar_desligado") == explain("entrar_desligado")


def test_no_sentence_has_a_raw_code() -> None:
    for code, sentence in TEXTS.items():
        assert not re.search(r"\b[a-z]+_[a-z_]+\b", sentence), (code, sentence)
