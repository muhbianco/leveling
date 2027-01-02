"""Desenho econômico do jogo por vaga: calcula os quadros e desenha menos com ninguém olhando.

Medido na hel1 em 01/01/2027 (3 vagas, teto de 4,5 núcleos, 100% dos períodos estrangulados): o
desenho do jogo em software (SwiftShader) levava ~3,8 dos 4,5 núcleos para mostrar 1,1, 0,3 e 0,1
imagens por segundo. O motor anda no máximo 0,1 s por quadro, então a uma imagem por segundo o mundo
andava a um décimo do tempo real, e as rotinas esperavam por uma página travada no desenho. O motor
(Phaser) tem um passo sem desenho, `headlessStep`, que a luta do Trono já usa na hel1
(`app/routines/throne_ui.py`): todos os quadros calculados, poucos desenhados.

Dono, 01/01: "não é só trono. tem um monte de outras rotinas que rodam. principalmente na vaga 1. já
existe um roteamento de cpu. não quero apertar demais". Por isso:

- é uma chave por vaga no painel (`light_draw`), desligada até o dono ligar; desligada, nada entra
  na página;
- a prioridade de CPU (`app/cpuprio.py`) e o teto do container não mudam; o ritmo do desenho segue
  os níveis dela: a vaga com rotina rodando desenha mais (`ROUTINE`) que a de sessão (`SESSION`);
- com alguém na tela remota, desenho normal, na hora;
- nenhuma rotina lê imagem. A miniatura do painel mostra a última desenhada (até `MAX_GAP_MS`).

O gancho embrulha `game.loop.callback` uma vez e fica lá, só repassando quando não é a vez dele: o
próprio jogo embrulha a mesma função (o limite dele de 30 quadros por segundo, com 3 min sem toque)
e a luta do Trono também, então tirar o nosso do meio desligaria o de outro. Com o Trono desenhando
(`__lvlThrone.draw`), o nosso repassa. Sem notícia do keeper por `LIVE_MS`, ou com um erro no passo
sem desenho, a página volta sozinha a desenhar tudo.

Laboratório de 02/01 (motor do jogo, 3 vagas, o mesmo teto; `_refs/leveling-bancada/port/desenho`):
de 1-2 para 17-24 quadros por segundo, a resposta da página às rotinas de até 1 s para até 10 ms e a
CPU de 280-450% para 200% (imagem pesada) a 320% (leve).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.policy import Phase
from app.routines.flags import FlagStore

logger = logging.getLogger(__name__)

BEAT_S = 5.0
EVAL_TIMEOUT_S = 15.0
LIVE_MS = 20_000
# Entre dois quadros calculados: ~30 por segundo, o limite do próprio jogo com ninguém mexendo.
STEP_GAP_MS = 30
# Por mais cara que seja a imagem, a seguinte não demora mais que isto.
MAX_GAP_MS = 10_000
LOG_EVERY_S = 600.0


@dataclass(frozen=True, slots=True)
class Pace:
    """O ritmo do desenho: uma imagem a cada `every_ms`, no máximo, sem passar de 1/`share` do
    tempo desenhando (uma imagem cara espaça as outras)."""

    every_ms: int
    share: int


ROUTINE = Pace(every_ms=250, share=3)
SESSION = Pace(every_ms=1000, share=5)

# Uma batida do keeper: acha o jogo, põe o gancho se ele não está lá e renova a validade. Devolve as
# contas da página (quadros calculados e imagens desde que ela abriu), para o painel e o log.
LIGHT_JS = r"""async ({every, share, rest, max, live}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const asked = performance.now();
  const D = (window.__lvlDraw = window.__lvlDraw
    || {on: false, off: -1, beat: 0, gen: 0, seen: 0, was: -1, steps: 0, images: 0, cost: 0,
      err: ''});
  const throne = () => !!(window.__lvlThrone && window.__lvlThrone.draw);
  if (!D.game) {
    D.game = (window.__lvlMine && window.__lvlMine.game)
      || (window.__lvlThrone && window.__lvlThrone.game) || null;
  }
  if (!D.game) {
    const url = performance.getEntriesByType('resource').map((e) => e.name)
      .find((n) => /\/vendor-phaser-[^/]*\.js/.test(n))
      || [...document.querySelectorAll('link[href],script[src]')].map((e) => e.href || e.src)
        .find((n) => /\/vendor-phaser-[^/]*\.js/.test(n));
    if (!url) return {ok: false, why: 'sem_phaser'};
    let mod = null;
    try { mod = await import(url); } catch (e) { return {ok: false, why: 'import_falhou'}; }
    const ns = Object.values(mod).find((v) => v && typeof v === 'object' && v.SceneManager);
    const proto = ns && ns.SceneManager && ns.SceneManager.prototype;
    if (!proto || typeof proto.processQueue !== 'function') {
      return {ok: false, why: 'sem_scenemanager'};
    }
    // O gerente de cenas passa aqui a cada quadro: um desvio de um quadro dá o jogo.
    const orig = proto.processQueue;
    let got = null;
    proto.processQueue = function (...a) { if (!got) got = this; return orig.apply(this, a); };
    try {
      for (let i = 0; i < 50 && !got; i += 1) await sl(100);
    } finally {
      proto.processQueue = orig;
    }
    if (!got || !got.game) return {ok: false, why: 'sem_quadro'};
    D.game = got.game;
  }
  const game = D.game, loop = game.loop;
  if (!loop || typeof loop.callback !== 'function' || typeof game.headlessStep !== 'function') {
    return {ok: false, why: 'sem_passo'};
  }
  // Sem chamada desde a última batida e sem estar na ponta: alguém pôs outra função no lugar.
  const lost = D.hook && loop.callback !== D.hook && D.seen === D.was;
  if ((!D.hook || lost) && !throne()) {
    const gen = (D.gen += 1);
    const base = loop.callback;
    let acc = 0, stepAt = -1e9, next = 0, began = 0;
    D.hook = loop.callback = (time, delta) => {
      const now = performance.now();
      if (gen === D.gen) D.seen += 1;
      if (gen !== D.gen || !D.on || D.err || now - D.beat > D.live || throne()) {
        acc = next = began = 0;
        base(time, delta);
        return;
      }
      if (began) {
        // O custo de uma imagem só aparece no atraso do quadro seguinte.
        D.cost = Math.round(now - began);
        next = Math.min(now + D.max, Math.max(began + D.every, now + (D.share - 1) * D.cost));
        began = 0;
      }
      acc += delta;
      const image = now >= next;
      if (!image && now - stepAt < D.rest) return;
      const passed = acc;
      acc = 0;
      stepAt = now;
      D.steps += 1;
      if (image) {
        D.images += 1;
        began = now;
        base(time, passed);
        return;
      }
      // Um erro aqui pararia o laço do jogo: daqui em diante a página desenha tudo.
      try { game.headlessStep(time, passed); } catch (e) {
        D.err = String(e && e.message).slice(0, 120) || 'erro';
      }
    };
  }
  D.was = D.seen;
  // Mandaram voltar ao normal enquanto esta batida procurava o jogo: a ordem mais nova vale.
  const on = D.off < asked;
  Object.assign(D, {every, share, rest, max, live, beat: performance.now(), on});
  return {ok: true, steps: D.steps, images: D.images, cost: D.cost, err: D.err};
}"""

# O gancho fica e passa a só repassar: o quadro seguinte já sai desenhado.
NORMAL_JS = """() => {
  const D = window.__lvlDraw;
  if (D) { D.on = false; D.off = performance.now(); }
  return {ok: true};
}"""


class DrawPage(Protocol):
    async def evaluate(self, script: str, arg: Any = None, wait_s: float = ...) -> Any: ...


class DrawSlot(Protocol):
    phase: Phase

    @property
    def viewers(self) -> int: ...
    def on_viewers(self, call: Callable[[], None]) -> None: ...


class LightDraw:
    """O laço da vaga: a cada `BEAT_S`, diz à página se é para desenhar pouco. Não usa o lock da
    tela: não clica em nada nem lê a tela."""

    def __init__(
        self,
        page: DrawPage,
        slot: DrawSlot,
        flags: FlagStore,
        busy: Callable[[], bool],
        name: str = "slot",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`busy`: a vaga está com rotina rodando (os níveis de `Routines.cpu_tier`)."""
        self._page = page
        self._slot = slot
        self._flags = flags
        self._busy = busy
        self._name = name
        self._clock = clock
        self._wake = asyncio.Event()
        self._told = False  # a página foi avisada de desenhar pouco (e ainda não do contrário)
        self._last: tuple[float, int, int] | None = None  # (hora, quadros, imagens) da batida
        self._rates: dict[str, float] | None = None
        self._err = ""
        self._logged = -LOG_EVERY_S
        slot.on_viewers(self.wake)

    def wake(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        while True:
            self._wake.clear()
            await self.beat()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=BEAT_S)

    def _wanted(self) -> bool:
        return (
            self._flags.flags.light_draw
            and self._slot.viewers == 0
            and self._slot.phase is Phase.JOGANDO
        )

    async def beat(self) -> None:
        if not self._wanted():
            self._last = self._rates = None
            if self._told:
                await self._normal()
            return
        pace = ROUTINE if self._busy() else SESSION
        arg = {"every": pace.every_ms, "share": pace.share, "rest": STEP_GAP_MS,
               "max": MAX_GAP_MS, "live": LIVE_MS}  # fmt: skip
        self._told = True  # antes: com a resposta perdida, a página pode ter ouvido
        try:
            raw = await self._page.evaluate(LIGHT_JS, arg, wait_s=EVAL_TIMEOUT_S)
        except (PlaywrightError, TimeoutError) as exc:
            # Recarregando ou travada: sem batida, ela volta sozinha ao normal.
            logger.debug("%s: light draw beat lost: %s", self._name, type(exc).__name__)
            self._last = self._rates = None
            return
        if not self._wanted():  # abriram a tela remota enquanto a página respondia
            await self._normal()
            return
        self._read(raw)

    async def _normal(self) -> None:
        try:
            await self._page.evaluate(NORMAL_JS, None, wait_s=EVAL_TIMEOUT_S)
        except (PlaywrightError, TimeoutError) as exc:
            # Tenta de novo na batida seguinte; sem conseguir, a validade vence na página.
            logger.debug("%s: normal draw not told: %s", self._name, type(exc).__name__)
            return
        self._told = False

    def _read(self, raw: Any) -> None:
        if not isinstance(raw, dict) or not raw.get("ok"):
            why = str(raw.get("why", "")) if isinstance(raw, dict) else "sem resposta"
            if why != self._err:
                logger.warning("%s: light draw not in place: %s", self._name, why)
            self._err, self._last, self._rates = why, None, None
            return
        err = str(raw.get("err") or "")
        if err and err != self._err:
            logger.warning("%s: light draw refused by the game, drawing all: %s", self._name, err)
        self._err = err
        now = self._clock()
        steps, images = int(raw.get("steps") or 0), int(raw.get("images") or 0)
        cost = float(raw.get("cost") or 0)
        last, self._last = self._last, (now, steps, images)
        if last is None or now - last[0] < 1.0 or steps < last[1]:  # página nova: conta de novo
            return
        span = now - last[0]
        self._rates = {"steps": round((steps - last[1]) / span, 1),
                       "images": round((images - last[2]) / span, 1), "cost": cost}  # fmt: skip
        if now - self._logged >= LOG_EVERY_S:
            self._logged = now
            logger.info("%s: light draw: %s steps/s, %s images/s, %.0f ms each (%s)", self._name,
                        self._rates["steps"], self._rates["images"], cost,
                        "routine" if self._busy() else "session")  # fmt: skip

    def status(self) -> dict[str, Any]:
        """Para o painel: o estado e, desenhando pouco, quadros e imagens por segundo."""
        if not self._flags.flags.light_draw:
            state = "off"
        elif self._slot.phase is not Phase.JOGANDO:
            state = "espera"
        elif self._slot.viewers:
            state = "normal"
        elif self._err:
            state = "recusado"
        else:
            state = "economico"
        return {"state": state, "rates": self._rates if state == "economico" else None}
