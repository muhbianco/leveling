"""Modais do jogo que param as rotinas (G10) e os que o robô sabe fechar.

Regra = o modal (classe própria do `.slModal` e o título `h3.slModalTitle` quando ele tem um; sem
classe, só o título) + o rótulo exato de um botão em `.slModalActions`. As do código ficam em
`BUILTIN_RULES`; as do cérebro (F5, 01/12) entram pelo `ModalRules.add` depois de passar no
`rule_for`, e ficam no livro.

O cérebro escolhe o botão, o código filtra (dono, 01/12: "Escolhe, código filtra"): só botão das
ações do modal com rótulo de fechar (`CLOSE_LABELS`, lista fechada). Comprar, abrir, aceitar,
ligar, entrar, ir à loja e qualquer outro rótulo ficam de fora, mesmo que o Claude escolha.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

# Rótulos que só dispensam a janela (comparados em minúsculas, espaços normalizados). "Voltar",
# "Cancelar" e "Sair" ficam de fora: no jogo eles navegam ou desfazem coisa.
CLOSE_LABELS = frozenset(
    {
        "✕",
        "×",  # noqa: RUF001 - o sinal de vezes que o jogo usa como fechar
        "x",
        "fechar",
        "continuar",
        "ok",
        "entendi",
        "entendido",
        "certo",
        "depois",
        "mais tarde",
        "agora não",
        "decidir depois",
        "dispensar",
        "ok, entendi",
    }
)
PLACE_ACTIONS = "acoes"


@dataclass(frozen=True, slots=True)
class ModalRule:
    cls: str  # classe própria do `.slModal` (vazia: pelo título)
    label: str  # rótulo do botão, em minúsculas
    name: str  # nome no evento ("fechou <name>")
    title: str = ""  # texto do `h3.slModalTitle`, quando o modal não tem classe própria

    def as_arg(self) -> list[str]:
        return [self.cls, self.label, self.name, self.title]


# "De volta do Coliseu" (`showBackHunt`, backHunt-*.js público, lido em 01/12): abre a cada volta da
# liga automática do Coliseu. O "Continuar" (`slBtn-primary`) só chama o `close()` do modal; o "Ver
# loja" abre a loja e o botão de ligar a liga fica no corpo: nenhum dos dois é tocado. Em 30/11
# 21:34 BRT ele abriu (duas vezes, empilhado) e o mercado parou até de manhã.
BUILTIN_RULES: tuple[ModalRule, ...] = (
    ModalRule("lcBackModal", "continuar", "De volta do Coliseu"),
)


@dataclass(frozen=True, slots=True)
class ModalButton:
    label: str
    place: str  # "acoes" (filho direto de .slModalActions) | "corpo"
    primary: bool = False


@dataclass(frozen=True, slots=True)
class ModalInfo:
    """Um modal desconhecido na tela, como o PREPARE_JS descreve."""

    classes: tuple[str, ...]
    title: str
    text: str
    buttons: tuple[ModalButton, ...]

    @property
    def signature(self) -> str:
        """Identidade estável do modal para esperas e regras: a classe própria (com o título, se
        tiver) ou o título."""
        if self.classes:
            tail = "|titulo:" + self.title if self.title else ""
            return "classe:" + self.classes[0] + tail
        return "titulo:" + self.title if self.title else "texto:" + self.text[:60]

    def to_prompt(self) -> dict[str, Any]:
        return {
            "classes": list(self.classes),
            "titulo": self.title,
            "texto": self.text,
            "botoes": [
                {"indice": i, "rotulo": b.label, "lugar": b.place, "principal": b.primary}
                for i, b in enumerate(self.buttons)
            ],
        }

    @classmethod
    def from_raw(cls, raw: object) -> ModalInfo | None:
        if not isinstance(raw, Mapping):
            return None
        classes = tuple(str(c) for c in raw.get("classes") or () if str(c) and c != "slModal")
        buttons: list[ModalButton] = []
        for b in raw.get("buttons") or ():
            if isinstance(b, Mapping):
                buttons.append(
                    ModalButton(
                        _norm(str(b.get("label") or ""))[:40],
                        str(b.get("place") or ""),
                        b.get("primary") is True,
                    )
                )
        return cls(
            classes[:4],
            _norm(str(raw.get("title") or ""))[:80],
            _norm(str(raw.get("text") or ""))[:600],
            tuple(buttons[:10]),
        )


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def rule_for(info: ModalInfo, index: int | None, name: str) -> ModalRule | str:
    """A regra que fecha `info` pelo botão `index` escolhido pelo Claude, ou o motivo da recusa."""
    if index is None:
        return "o Claude preferiu não clicar"
    if not 0 <= index < len(info.buttons):
        return f"botão {index} não existe"
    button = info.buttons[index]
    if button.place != PLACE_ACTIONS:
        return f"'{button.label}' não é botão de ação do modal"
    label = button.label.casefold()
    if label not in CLOSE_LABELS:
        return f"'{button.label}' não é botão de fechar"
    if not info.classes and not info.title:
        return "modal sem classe nem título para reconhecer da próxima vez"
    nice = _norm(name)[:40] or info.title[:40] or "janela"
    # A regra aprendida guarda o título junto da classe: a classe pode ser comum a vários modais
    # (aviso, confirmação), e o "ok" escolhido num não vale para o outro (revisão de 01/12).
    if info.classes:
        return ModalRule(info.classes[0], label, nice, info.title)
    return ModalRule("", label, nice, info.title)


class ModalRules:
    """As regras em uso: as do código e as que o cérebro aprendeu (carregadas do livro)."""

    def __init__(self, learned: Iterable[ModalRule] = ()) -> None:
        self._learned: list[ModalRule] = []
        for rule in learned:
            self.add(rule)

    def add(self, rule: ModalRule) -> bool:
        """Soma a regra; False se já havia uma para o mesmo modal (a mais antiga vale)."""
        if any(_same_modal(rule, r) for r in self.rules()):
            return False
        self._learned.append(rule)
        return True

    def rules(self) -> tuple[ModalRule, ...]:
        return (*BUILTIN_RULES, *self._learned)

    def learned(self) -> tuple[ModalRule, ...]:
        return tuple(self._learned)

    def as_arg(self) -> list[list[str]]:
        return [rule.as_arg() for rule in self.rules()]


def _same_modal(a: ModalRule, b: ModalRule) -> bool:
    return (a.cls, a.title) == (b.cls, b.title)


def builtin_arg() -> list[list[str]]:
    return [rule.as_arg() for rule in BUILTIN_RULES]
