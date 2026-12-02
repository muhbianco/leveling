"""Modais do jogo que param as rotinas (G10) e os que o robô sabe fechar.

Regra = o modal (classe própria do `.slModal` e o título `h3.slModalTitle` quando ele tem um; sem
classe, só o título) + o rótulo exato de um botão e onde ele fica: em `.slModalActions` ("acoes")
ou o ✕ do próprio modal ("fechar", 01/12: o `button.slFechar` filho da caixa ou do cabeçalho, que
o jogo usa só para fechar). As do código ficam em `BUILTIN_RULES`; as do cérebro (F5, 01/12)
entram pelo `ModalRules.add` depois de passar no `rule_for`, e ficam no livro.

O cérebro escolhe o botão, o código filtra (dono, 01/12: "Escolhe, código filtra"): só botão das
ações do modal ou o ✕ dele, com rótulo de fechar (`CLOSE_LABELS`, lista fechada). Botão do corpo
(um ✕ dentro do conteúdo pode ser "remover"), comprar, abrir, aceitar, ligar, entrar, ir à loja e
qualquer outro rótulo ficam de fora, mesmo que o Claude escolha.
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
PLACE_CLOSE = "fechar"
PLACES = frozenset({PLACE_ACTIONS, PLACE_CLOSE})


@dataclass(frozen=True, slots=True)
class ModalRule:
    cls: str  # classe própria do `.slModal` (vazia: pelo título)
    label: str  # rótulo do botão, em minúsculas
    name: str  # nome no evento ("fechou <name>")
    title: str = ""  # texto do `h3.slModalTitle`, quando o modal não tem classe própria
    place: str = PLACE_ACTIONS  # onde o botão fica: "acoes" | "fechar" (o ✕ do próprio modal)

    def as_arg(self) -> list[str]:
        return [self.cls, self.label, self.name, self.title, self.place]


# "De volta do Coliseu" (`showBackHunt`, backHunt-*.js público, lido em 01/12): abre a cada volta da
# liga automática do Coliseu. O "Continuar" (`slBtn-primary`) só chama o `close()` do modal; o "Ver
# loja" abre a loja e o botão de ligar a liga fica no corpo: nenhum dos dois é tocado. Em 30/11
# 21:34 BRT ele abriu (duas vezes, empilhado) e o mercado parou até de manhã.
# "Ficha de sombra" (`openSheetDialog`, detail-*.js público, lido em 01/12): as dicas do tutorial
# (`hint_affinity`/`hint_training`, tutorial-*.js) abrem o painel Sombras e a ficha sozinhas, uma
# vez por personagem. Em 01/12 15:22 BRT ela parou o mercado até o dono fechar: as ações são
# Treinar, Equipar e Adicionar ao time (mexem na conta) e o único fechar é o
# `button.slFechar.slShModalClose` filho da caixa `.slModal.slShModal.slShSheetModal`, que só chama
# o `close()` do modal.
# Formulários do mercado que o próprio robô abre (create-*.js, lido em 01/12): `ne(título,
# 'mkModalCard')`, com "Cancelar" (`variant: secondary`, `onClick: () => i.close()`) e o botão que
# publica (`.mkComprar`). A classe é comum aos formulários, por isso a regra vai pelo título. Em
# 01/12 21:20 BRT a conexão caiu no meio do "pedir 50 Chave do Minotauro": o formulário ficou
# aberto com "Conexão perdida", o cérebro recusou o "Cancelar" (fora de `CLOSE_LABELS`, que vale
# para modal desconhecido) e o mercado parou. Pedido publicado ou não, o "Meus pedidos" da olhada
# seguinte diz.
BUILTIN_RULES: tuple[ModalRule, ...] = (
    ModalRule("lcBackModal", "continuar", "De volta do Coliseu"),
    ModalRule("slShSheetModal", "✕", "Ficha de sombra", place=PLACE_CLOSE),
    ModalRule("mkModalCard", "cancelar", "Novo pedido de compra", "Novo pedido de compra"),
    ModalRule("mkModalCard", "cancelar", "Anunciar no mercado", "Anunciar no mercado"),
)


@dataclass(frozen=True, slots=True)
class ModalButton:
    label: str
    place: str  # "acoes" (filho direto de .slModalActions) | "fechar" (✕ do modal) | "corpo"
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
    if button.place not in PLACES:
        return f"'{button.label}' não é botão de ação nem o fechar do modal"
    label = button.label.casefold()
    if label not in CLOSE_LABELS:
        return f"'{button.label}' não é botão de fechar"
    if not info.classes and not info.title:
        return "modal sem classe nem título para reconhecer da próxima vez"
    nice = _norm(name)[:40] or info.title[:40] or "janela"
    # A regra aprendida guarda o título junto da classe: a classe pode ser comum a vários modais
    # (aviso, confirmação), e o "ok" escolhido num não vale para o outro (revisão de 01/12).
    if info.classes:
        return ModalRule(info.classes[0], label, nice, info.title, button.place)
    return ModalRule("", label, nice, info.title, button.place)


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
