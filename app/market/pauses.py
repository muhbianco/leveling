"""Por que o mercado ficou sem olhar os preços (dono, 25/12).

O intervalo entre duas olhadas cresce de propósito: sem movimento, 2, 4, 8, até 15 min (regra 15, do
dono). Esse medidor não mexe nele: só separa, em cada intervalo, o que foi a espera do timer do que
foi outra coisa (o herói na mina, as masmorras, a chave desligada, o jogo fora do ar, uma janela na
frente), e guarda os que passam de 20 min.

A regra da separação: enquanto o timer não venceu, a espera é dele, mesmo com o mercado impedido
(não olharia de todo jeito). Só o que passa do timer conta para quem impediu.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

LONG_S = 20 * 60.0
# O andamento vai para o disco de minuto em minuto: depois de um reinício, o que passou desde a
# última gravação conta como keeper fora do ar.
SAVE_EVERY_S = 60.0

TIMER = "espera normal do timer"
LOOKING = "a própria olhada, com o mercado aberto"
OFF = "a rotina de mercado estava desligada"
NOT_PLAYING = "o keeper não estava no jogo"
DOWN = "o keeper ou a rotina de mercado estava fora do ar (reinício, atualização ou erro)"
STOPPED = "a rotina de mercado parou por um erro"
NOT_ALLOWED = "o caçador da conta não está liberado para o mercado"
SCREEN = "outra rotina usava a tela"
NO_DATA = "o jogo ainda não tinha mandado os dados"
WINDOW = "havia uma janela ou aviso do jogo na frente"
FAILED = "a olhada falhou"


@dataclass(frozen=True)
class Pause:
    """Um intervalo entre duas olhadas e quantos segundos dele foram de cada causa."""

    start: float
    end: float
    causes: dict[str, float]

    @property
    def seconds(self) -> float:
        return self.end - self.start

    def ranked(self) -> list[tuple[str, int]]:
        """As causas, da que mais pesou para a que menos pesou, sem as de menos de meio minuto."""
        rows = sorted(self.causes.items(), key=lambda x: (-x[1], x[0]))
        return [(cause, round(s)) for cause, s in rows if s >= 30]

    def to_dict(self) -> dict[str, Any]:
        return {"start": self.start, "end": self.end, "seconds": round(self.seconds),
                "causes": self.ranked()}  # fmt: skip


@dataclass
class PauseMeter:
    """O intervalo em andamento. `cause` é a causa do trecho que está correndo desde `at`."""

    start: float
    at: float
    cause: str = TIMER
    causes: dict[str, float] = field(default_factory=dict)
    since: float = (
        0.0  # desde quando se mede (na primeira semana, a soma do painel é de menos dias)
    )
    saved_at: float = -math.inf

    @classmethod
    def load(cls, raw: str | None, now: float) -> PauseMeter:
        """Continua o intervalo gravado antes do reinício. Sem nada gravado (ou com o que não dá
        para ler), começa agora: não inventa pausa que ninguém mediu."""
        try:
            data = json.loads(raw or "")
            start, at = float(data["start"]), float(data["at"])
            causes = {str(k): float(v) for k, v in data["causes"].items()}
            since = float(data["since"])
        except (ValueError, TypeError, KeyError, AttributeError):
            return cls(now, now, since=now)
        if not (math.isfinite(start) and since <= start <= at <= now):
            return cls(now, now, since=now)
        return cls(start, at, DOWN, causes, since)

    def dump(self) -> str:
        return json.dumps({"since": self.since, "start": self.start, "at": self.at,
                           "causes": self.causes}, ensure_ascii=False)  # fmt: skip

    def mark(self, now: float, cause: str, spent: str | None = None) -> None:
        """O trecho até `now` foi da causa que corria (ou de `spent`, se só agora se soube); daqui
        em diante, de `cause`."""
        passed = now - self.at
        if passed > 0:
            key = spent or self.cause
            self.causes[key] = self.causes.get(key, 0.0) + passed
            self.at = now
        self.cause = cause

    def looked(self, now: float) -> Pause | None:
        """Olhou os preços: fecha o intervalo e devolve o que passou de `LONG_S`."""
        self.mark(now, LOOKING)
        pause = Pause(self.start, self.at, dict(self.causes))
        self.start, self.causes = self.at, {}
        return pause if pause.seconds > LONG_S else None

    def running(self, now: float) -> Pause | None:
        """O intervalo de agora, se já passou de `LONG_S`."""
        causes = dict(self.causes)
        if now > self.at:
            causes[self.cause] = causes.get(self.cause, 0.0) + now - self.at
        pause = Pause(self.start, max(now, self.at), causes)
        return pause if pause.seconds > LONG_S else None
