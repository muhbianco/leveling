"""Chaves liga/desliga das rotinas do slot (mercado, chaves e pedras, masmorras, mina, cartas,
Trono da Tormenta, lucro em ouro e o cérebro), gravadas em /data/slots/<n>/routines.json (600).
Começam desligadas: ligar é sempre do dono, pelo painel. `resume` guarda as que o keeper desligado
desligou junto, para religar como estavam quando ele volta (dono, 20/12)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from app.state import utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

# Os minérios da mina na prioridade padrão: as raras da mais valiosa para a menos e o cristal por
# último (enche as esperas).
ORES = ("rubra", "lunar", "ambar", "cristal")
# As chaves que o keeper desligado desliga junto e que voltam como estavam quando ele religa.
RESUMABLE = ("market", "materials", "dungeons", "mine", "mine_blue", "mine_gold", "cards",
             "throne", "brain", "brain_auto")  # fmt: skip


# Árvore no Trono, árvore na caçada e Status (01/01, dono: "pra hunt uso talento tree 1. pra esse
# boss, vamos usar talento tree 2. status é sempre o 2").
OWNER_BUILDS = (2, 1, 2)


@dataclass(frozen=True, slots=True)
class Flags:
    market: bool = False
    dungeons: bool = False
    # Lucro em ouro (30/11, dono: "o script do keeper lucra em diamante, vamos lucrar em ouro agora
    # pra equilibrar"): a sobra de cada volta fica em ouro, sem compra nova de cristal.
    gold_profit: bool = False
    # Cérebro (F5, 01/12): o Claude pela API, só por gatilho. `brain_auto` desligado = modo
    # conselho (o ajuste espera o ok do dono no painel); a regra de janela vale sempre.
    brain: bool = False
    brain_auto: bool = False
    changed_at: str = ""
    # Quando a chave de masmorras foi ligada por último (01/12, dono: "somente 1 slot faz masmorra
    # por vez, a chave que ligar primeiro bloqueia o outro slot"): decide quem tem a vez.
    dungeons_at: str = ""
    # Mina vermelha (08/12, dono: "um toogle que vai fazer os portais vermelho de madrugada, onde
    # tem menos players. as 4 da manha por exemplo"): uma viagem por dia, a partir de `mine_hour`
    # (hora de Brasília, 0 a 23).
    mine: bool = False
    mine_hour: int = 4
    # Portal azul (13/12, dono: "criar toogle pra fazer o portal azul tbm"): na mesma viagem, depois
    # dos bilhetes vermelhos. `mine` segue sendo a chave do portal vermelho.
    mine_blue: bool = False
    # O que minerar, em ordem de prioridade (13/12, dono: "sub toogles pra escolher qual minerio
    # focar: cristal bruto, ambar, rubro, lunar" e "fazer as toogles seguir prioridade por ordem.
    # ex. 1 - cristal bruto 2 - ambar"): os minérios ligados, o 1º primeiro. Ver `mine.plan`.
    mine_prio: tuple[str, ...] = ORES
    # Bilhete dourado (17/12, dono: "a toogle vai entrar em qualquer mineracao com ticket dourado
    # ligado. caso a conta nao tenha ticket dourado, fica entendido que precisa comprar. custa 10
    # diamante" e "o keeper deve primeiro consumir as viagens free. e depois usar dourado. mas o
    # usuario decide se vai usar e quantos vai usar"): depois dos bilhetes do dia, `mine_gold_count`
    # dourados por dia no portal `mine_gold_portal` ("blue" ou "red").
    mine_gold: bool = False
    mine_gold_count: int = 1
    mine_gold_portal: str = "blue"
    # Modo na Praça (18/12, dono: "não quero mais entrar hostil, vamos sempre pacífico. ou coloque
    # toogle pra isso tbm"): Pacífico por padrão; ligada, Hostil.
    mine_hostile: bool = False
    # A Fornalha Viva (19/12, dono: "nosso objetivo é aprender a matar a fornalha viva. quando o
    # banner dela aparecer, vamos segui-la"): ligada, na Praça o herói luta com ela quando acorda
    # (segue o banner, desvia dos golpes, pega os sacos); desligada, os veios perto dela ficam de
    # lado, como antes.
    mine_boss: bool = False
    # Cartas (20/12, dono: "nossa missao, eh dar upgrade no maximo de cartas de ataques equipadas
    # possiveis" e "uma toogle que faz o keeper a upar a carta de ataque mais 'proxima'"): a chave
    # da rotina e a sombra escolhida no painel ("precisa ter uma caixa pra selecionar qual das
    # sombras/cartas upar"; vazio = a mais próxima de subir).
    cards: bool = False
    cards_target: str = ""
    # Chaves e pedras (20/12, dono: "quero que o keeper volte a dar atenção pras compras de chaves
    # e venda de pedras" e "sub rotina do mercado, com toogle nova"): só na vaga do mercado, e só
    # roda com a chave Mercado ligada.
    materials: bool = False
    # Trono da Tormenta (01/01, dono: "é ele quem vai fazer esse boss"): a luta do dia com prêmio.
    # `throne_trick`: entra sem as peças e veste no meio (dono: "sempre com esse truque").
    throne: bool = False
    throne_trick: bool = True
    # Talentos e Status: 1, 2 ou 0 = não trocar. O padrão da vaga do dono é `OWNER_BUILDS`; nas
    # outras é não trocar nada: as árvores dele não são as delas.
    throne_talent: int = 0
    hunt_talent: int = 0
    status_slot: int = 0
    # Desenho econômico (02/01, app/draw.py; dono: "já existe um roteamento de cpu. não quero
    # apertar demais"): com ninguém na tela remota, o jogo calcula todos os quadros e desenha
    # poucos. Escolha da vaga, não rotina: fica como está quando o keeper desliga.
    light_draw: bool = False
    # O que estava ligado quando o keeper desligou (dono, 20/12: "quando a gente religar a flag
    # central. é faça as flags religarem como estavam antes de desligar"): nomes de `RESUMABLE`.
    resume: tuple[str, ...] = ()


def _resume(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(v for v in value if v in RESUMABLE))


GOLD_MAX = 10  # dourados por dia, no máximo (o seletor do painel)


def _gold_count(value: object) -> int:
    """1 a `GOLD_MAX`; outro valor (arquivo antigo, número fora) volta para 1."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= GOLD_MAX:
        return 1
    return value


def _gold_portal(value: object) -> str:
    return value if value in ("blue", "red") else "blue"


def _prio(value: object) -> tuple[str, ...]:
    """Os minérios ligados, na ordem dada (sem repetir); nenhum válido (lista vazia, valor
    estranho) volta para o padrão."""
    if not isinstance(value, (list, tuple)):
        return ORES
    picked: list[str] = []
    for ore in value:
        if ore in ORES and ore not in picked:
            picked.append(ore)
    return tuple(picked) or ORES


def _old_ores(value: object) -> tuple[str, ...]:
    """`mine_ores` do patch 17 (só quais estavam ligados, sem ordem): na prioridade padrão, que é
    o que a rotina fazia com eles (as raras da mais valiosa para a menos, o cristal nas esperas)."""
    if not isinstance(value, (list, tuple)):
        return ORES
    return tuple(ore for ore in ORES if ore in value) or ORES


CARDS_TARGET_MAX = 60  # o nome de uma espécie do jogo cabe com folga


def _cards_target(value: object) -> str:
    """O nome da sombra escolhida; outro valor (arquivo antigo, texto longo) é a mais próxima."""
    if not isinstance(value, str):
        return ""
    name = " ".join(value.split())
    return name if len(name) <= CARDS_TARGET_MAX else ""


def _build_slot(value: object, default: int) -> int:
    """Árvore ou Status 1 ou 2, 0 = não trocar; outro valor volta para o padrão."""
    if isinstance(value, bool) or not isinstance(value, int) or value not in (0, 1, 2):
        return default
    return value


def _hour(value: object) -> int:
    """Hora de 0 a 23; o resto (arquivo antigo, valor estranho) volta para as 4 da manhã."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 23:
        return 4
    return value


class FlagStore:
    def __init__(self, path: Path, builds: tuple[int, int, int] = (0, 0, 0)) -> None:
        """`builds`: a árvore no Trono, a da caçada e o Status de quem nunca escolheu no painel."""
        self._path = path
        self._lock = asyncio.Lock()
        self._builds = builds
        self.flags = Flags(throne_talent=builds[0], hunt_talent=builds[1], status_slot=builds[2])

    def load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.warning("routines file unreadable, all off: %s", type(exc).__name__)
            return
        if isinstance(raw, dict):
            # `mine_ores` (patch 17) é de antes da prioridade: vira a ordem padrão.
            old = _old_ores(raw.get("mine_ores"))
            prio = _prio(raw["mine_prio"]) if "mine_prio" in raw else old
            self.flags = Flags(
                market=raw.get("market") is True,
                dungeons=raw.get("dungeons") is True,
                gold_profit=raw.get("gold_profit") is True,
                brain=raw.get("brain") is True,
                brain_auto=raw.get("brain_auto") is True,
                changed_at=str(raw.get("changed_at", "")),
                dungeons_at=str(raw.get("dungeons_at", "")),
                mine=raw.get("mine") is True,
                mine_hour=_hour(raw.get("mine_hour")),
                mine_blue=raw.get("mine_blue") is True,
                mine_prio=prio,
                mine_gold=raw.get("mine_gold") is True,
                mine_gold_count=_gold_count(raw.get("mine_gold_count")),
                mine_gold_portal=_gold_portal(raw.get("mine_gold_portal")),
                mine_hostile=raw.get("mine_hostile") is True,
                mine_boss=raw.get("mine_boss") is True,
                cards=raw.get("cards") is True,
                cards_target=_cards_target(raw.get("cards_target")),
                materials=raw.get("materials") is True,
                throne=raw.get("throne") is True,
                throne_trick=raw.get("throne_trick") is not False,
                throne_talent=_build_slot(raw.get("throne_talent"), self._builds[0]),
                hunt_talent=_build_slot(raw.get("hunt_talent"), self._builds[1]),
                status_slot=_build_slot(raw.get("status_slot"), self._builds[2]),
                light_draw=raw.get("light_draw") is True,
                resume=_resume(raw.get("resume")),
            )

    async def set(
        self,
        market: bool | None = None,
        dungeons: bool | None = None,
        gold_profit: bool | None = None,
        brain: bool | None = None,
        brain_auto: bool | None = None,
        mine: bool | None = None,
        mine_hour: int | None = None,
        mine_blue: bool | None = None,
        mine_prio: Sequence[str] | None = None,
        mine_gold: bool | None = None,
        mine_gold_count: int | None = None,
        mine_gold_portal: str | None = None,
        mine_hostile: bool | None = None,
        mine_boss: bool | None = None,
        cards: bool | None = None,
        cards_target: str | None = None,
        materials: bool | None = None,
        throne: bool | None = None,
        throne_trick: bool | None = None,
        throne_talent: int | None = None,
        hunt_talent: int | None = None,
        status_slot: int | None = None,
        light_draw: bool | None = None,
        resume: Sequence[str] | None = None,
    ) -> Flags:
        async with self._lock:
            current = self.flags
            updated = replace(
                current,
                market=current.market if market is None else market,
                dungeons=current.dungeons if dungeons is None else dungeons,
                gold_profit=current.gold_profit if gold_profit is None else gold_profit,
                brain=current.brain if brain is None else brain,
                brain_auto=current.brain_auto if brain_auto is None else brain_auto,
                mine=current.mine if mine is None else mine,
                mine_hour=current.mine_hour if mine_hour is None else _hour(mine_hour),
                mine_blue=current.mine_blue if mine_blue is None else mine_blue,
                mine_prio=current.mine_prio if mine_prio is None else _prio(mine_prio),
                mine_gold=current.mine_gold if mine_gold is None else mine_gold,
                mine_gold_count=current.mine_gold_count
                if mine_gold_count is None
                else _gold_count(mine_gold_count),
                mine_gold_portal=current.mine_gold_portal
                if mine_gold_portal is None
                else _gold_portal(mine_gold_portal),
                mine_hostile=current.mine_hostile if mine_hostile is None else mine_hostile,
                mine_boss=current.mine_boss if mine_boss is None else mine_boss,
                cards=current.cards if cards is None else cards,
                cards_target=current.cards_target
                if cards_target is None
                else _cards_target(cards_target),
                materials=current.materials if materials is None else materials,
                throne=current.throne if throne is None else throne,
                throne_trick=current.throne_trick if throne_trick is None else throne_trick,
                throne_talent=current.throne_talent
                if throne_talent is None
                else _build_slot(throne_talent, self._builds[0]),
                hunt_talent=current.hunt_talent
                if hunt_talent is None
                else _build_slot(hunt_talent, self._builds[1]),
                status_slot=current.status_slot
                if status_slot is None
                else _build_slot(status_slot, self._builds[2]),
                light_draw=current.light_draw if light_draw is None else light_draw,
                resume=current.resume if resume is None else _resume(resume),
            )
            if updated != current:
                now = utcnow_iso()
                updated = replace(updated, changed_at=now)
                if updated.dungeons and not current.dungeons:
                    updated = replace(updated, dungeons_at=now)
                await asyncio.to_thread(write_json_atomic, self._path, asdict(updated))
                self.flags = updated
            return self.flags
