"""Desenho econômico: o gancho da página no node, com um motor de mentira e relógio virtual, e o
laço da vaga com uma página de mentira."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.draw import (
    LIGHT_JS,
    LIVE_MS,
    MAX_GAP_MS,
    NORMAL_JS,
    ROUTINE,
    SESSION,
    STEP_GAP_MS,
    LightDraw,
    Pace,
)
from app.policy import Phase
from app.routines.flags import FlagStore
from tests.test_throne_scripts import fight

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node não instalado")


def arg_of(pace: Pace) -> dict[str, int]:
    return {"every": pace.every_ms, "share": pace.share, "rest": STEP_GAP_MS,
            "max": MAX_GAP_MS, "live": LIVE_MS}  # fmt: skip


# O laço do motor chama `loop.callback` a cada quadro do navegador (60 por segundo); uma imagem
# custa `COST` ms, que só aparecem no atraso do quadro seguinte.
_ENGINE = """
let now = 1000, COST = 0, drawn = 0, bare = 0, passed = 0;
performance.now = () => now;
globalThis.window = globalThis;
globalThis.document = {querySelectorAll: () => []};
const game = {loop: {running: true, callback: (t, d) => { drawn += 1; passed += d; now += COST; }},
  headlessStep: (t, d) => { bare += 1; passed += d; }};
const first = game.loop.callback;
const light = %s, normal = %s;
const go = (ms) => {
  const end = now + ms;
  drawn = bare = passed = 0;
  while (now < end) { const was = now; now += 16; game.loop.callback(now, now - was); }
  return {drawn, bare, passed};
};
const beats = async (ms, arg) => {
  const sum = {drawn: 0, bare: 0, passed: 0};
  for (let t = 0; t < ms; t += 5000) {
    await light(arg);
    const r = go(5000);
    for (const k in sum) sum[k] += r[k];
  }
  return sum;
};
"""


def page(tmp_path: Path, body: str, known: bool = True) -> Any:
    assert NODE is not None
    path = tmp_path / "draw.js"
    start = "window.__lvlMine = {game};\n" if known else ""
    path.write_text(
        _ENGINE % (LIGHT_JS, NORMAL_JS) + start + "(async () => {\n" + body + "\n})()"
        ".catch((e) => { console.error(e); process.exit(1); });\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(path)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1500:]
    return json.loads(result.stdout.strip().splitlines()[-1])


@needs_node
@pytest.mark.parametrize(("pace", "images"), [(ROUTINE, 40), (SESSION, 10)])
def test_it_computes_the_frames_and_draws_a_few(tmp_path: Path, pace: Pace, images: int) -> None:
    out = page(tmp_path, f"""
      const r = await beats(10000, {json.dumps(arg_of(pace))});
      console.log(JSON.stringify(r));
    """)  # fmt: skip
    assert images - 2 <= out["drawn"] <= images + 1  # 4 e 1 por segundo
    assert 290 <= out["drawn"] + out["bare"] <= 320  # ~30 quadros por segundo
    assert out["passed"] == pytest.approx(10000, rel=0.02)  # o tempo do jogo passa inteiro


@needs_node
@pytest.mark.parametrize(("pace", "cost"), [(ROUTINE, 600), (SESSION, 600), (SESSION, 2000)])
def test_an_expensive_image_spaces_the_others(tmp_path: Path, pace: Pace, cost: int) -> None:
    out = page(tmp_path, f"""
      COST = {cost};
      console.log(JSON.stringify(await beats(40000, {json.dumps(arg_of(pace))})));
    """)  # fmt: skip
    drawing = out["drawn"] * cost / 40000
    assert out["drawn"] >= 2 and drawing <= 1 / pace.share + 0.06


@needs_node
def test_an_image_never_waits_more_than_the_limit(tmp_path: Path) -> None:
    out = page(tmp_path, f"""
      COST = 9000;
      console.log(JSON.stringify(await beats(60000, {json.dumps(arg_of(SESSION))})));
    """)  # fmt: skip
    assert out["drawn"] >= 3


@needs_node
def test_someone_watching_brings_every_image_back_at_once(tmp_path: Path) -> None:
    out = page(tmp_path, f"""
      const arg = {json.dumps(arg_of(SESSION))};
      await beats(5000, arg);
      normal();
      const watching = go(1600);
      const again = await beats(5000, arg);
      console.log(JSON.stringify({{watching, again}}));
    """)  # fmt: skip
    assert out["watching"]["drawn"] == 100 and out["watching"]["bare"] == 0
    assert out["again"]["drawn"] <= 7 and out["again"]["bare"] >= 140


@needs_node
def test_without_news_from_the_keeper_the_page_draws_everything(tmp_path: Path) -> None:
    out = page(tmp_path, f"""
      await light({json.dumps(arg_of(SESSION))});
      go({LIVE_MS});
      console.log(JSON.stringify(go(1600)));
    """)  # fmt: skip
    assert out["drawn"] == 100 and out["bare"] == 0


@needs_node
def test_an_error_in_the_bare_step_never_stops_the_game(tmp_path: Path) -> None:
    out = page(tmp_path, f"""
      const arg = {json.dumps(arg_of(SESSION))};
      await light(arg);
      game.headlessStep = () => {{ throw new Error('sem renderer'); }};
      go(500);
      const r = await light(arg);
      console.log(JSON.stringify({{err: r.err, ...go(1600)}}));
    """)  # fmt: skip
    assert "sem renderer" in out["err"] and out["drawn"] == 100


@needs_node
def test_it_lives_with_the_limit_of_the_game_itself(tmp_path: Path) -> None:
    # O jogo embrulha a mesma função (30 por segundo com 3 min sem toque), antes ou depois do nosso.
    out = page(tmp_path, f"""
      const arg = {json.dumps(arg_of(SESSION))};
      const limit = () => {{
        const base = game.loop.callback;
        let acc = 0, last = -1;
        game.loop.callback = (t, d) => {{
          acc += d;
          if (last >= 0 && t - last < 25) return;
          const a = Math.max(0, Math.min(acc, last < 0 ? acc : t - last));
          acc = 0; last = t; base(t, a);
        }};
      }};
      limit();
      const under = await beats(10000, arg);
      limit();
      const over = await beats(10000, arg);
      console.log(JSON.stringify({{under, over, gen: __lvlDraw.gen}}));
    """)  # fmt: skip
    for side in ("under", "over"):
        assert 8 <= out[side]["drawn"] <= 12 and out[side]["bare"] >= 280
        assert out[side]["passed"] == pytest.approx(10000, rel=0.03)
    assert out["gen"] == 1  # embrulhado, mas vivo: não põe outro por cima


@needs_node
def test_a_hook_someone_took_out_goes_back_once(tmp_path: Path) -> None:
    out = page(tmp_path, f"""
      const arg = {json.dumps(arg_of(SESSION))};
      await beats(5000, arg);
      const old = game.loop.callback;
      game.loop.callback = first;
      await light(arg);
      const out = go(5000);
      await light(arg);
      const back = go(5000);
      old(now, 16);  // o antigo, se alguém ainda o chama, só repassa
      console.log(JSON.stringify({{out, back, gen: __lvlDraw.gen, steps: __lvlDraw.steps}}));
    """)  # fmt: skip
    assert out["out"]["bare"] == 0  # a batida que nota a falta é a seguinte
    assert out["back"]["bare"] >= 140 and out["gen"] == 2


@needs_node
def test_it_finds_the_game_by_itself(tmp_path: Path) -> None:
    engine = tmp_path / "vendor-phaser-abc.mjs"
    engine.write_text("export class SceneManager { processQueue() {} }\n"
                      "export const scenes = {SceneManager};\n", encoding="utf-8")  # fmt: skip
    url = engine.as_uri().replace(".mjs", ".js")
    (tmp_path / "vendor-phaser-abc.js").write_text(engine.read_text("utf-8"), encoding="utf-8")
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    out = page(tmp_path, f"""
      performance.getEntriesByType = () => [{{name: {json.dumps(url)}}}];
      const {{SceneManager}} = await import({json.dumps(url)});
      const own = SceneManager.prototype.processQueue;
      const scenes = Object.assign(new SceneManager(), {{game}});
      const frames = setInterval(() => scenes.processQueue(), 10);
      const r = await light({json.dumps(arg_of(SESSION))});
      clearInterval(frames);
      console.log(JSON.stringify({{ok: r.ok, clean: SceneManager.prototype.processQueue === own,
        hooked: game.loop.callback !== first}}));
    """, known=False)  # fmt: skip
    assert out == {"ok": True, "clean": True, "hooked": True}


@needs_node
def test_a_late_order_never_beats_the_open_screen(tmp_path: Path) -> None:
    # O keeper desistiu de esperar a batida (ela ainda procura o jogo na página) e mandou desenhar.
    out = page(tmp_path, f"""
      let found = null;
      Object.defineProperty(window, '__lvlMine', {{get: () => {{ normal(); return {{game}}; }},
        configurable: true}});
      const real = performance.now;
      performance.now = () => (now += 1);
      await light({json.dumps(arg_of(SESSION))});
      performance.now = real;
      console.log(JSON.stringify({{on: __lvlDraw.on, ...go(1600)}}));
    """, known=False)  # fmt: skip
    assert out["on"] is False and out["drawn"] == 100


@needs_node
def test_the_throne_keeps_its_own_drawing(tmp_path: Path) -> None:
    # A luta do Trono de verdade (BRAIN_JS) por cima do nosso gancho: durante ela vale o ritmo dela
    # (2 por segundo); no fim ela devolve o que achou, e o nosso segue.
    out = fight(tmp_path, "normal", f"""
      modeNow = 'semi';
      cls.delete('slTrono');
      let drawn = 0, bare = 0;
      const game = T.game;
      game.loop = {{running: true, callback: () => {{ drawn += 1; }}}};
      game.headlessStep = () => {{ bare += 1; }};
      const light = {LIGHT_JS};
      const arg = {json.dumps(arg_of(SESSION))};
      await light(arg);
      const hook = game.loop.callback;
      const run = async () => {{
        drawn = bare = 0;
        await go(4000, () => game.loop.callback(now, 30));
        return [drawn, bare];
      }};
      const before = await run();
      cls.add('slTrono');
      await go(60);
      const over = game.loop.callback !== hook;
      await light(arg);
      const during = await run();
      cls.delete('slTrono');
      await go(60);
      const back = game.loop.callback === hook;
      await light(arg);
      const after = await run();
      console.log(JSON.stringify({{before, over, during, back, after, gen: __lvlDraw.gen}}));
    """)  # fmt: skip
    assert out["over"] and out["back"] and out["gen"] == 1
    assert out["before"][0] <= 6 and out["after"][0] <= 6  # 1 por segundo
    assert 7 <= out["during"][0] <= 10 and out["during"][1] >= 100  # 2 por segundo, os dela


# --- o laço da vaga ------------------------------------------------------------------------------


class FakePage:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.answer: Any = {"ok": True, "steps": 0, "images": 0, "cost": 200, "err": ""}
        self.fail: Exception | None = None
        self.during: Any = None

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        self.calls.append(("light" if script == LIGHT_JS else "normal", arg))
        if self.during is not None:
            self.during()
        if self.fail is not None:
            raise self.fail
        return self.answer

    @property
    def said(self) -> list[str]:
        return [name for name, _ in self.calls]


class FakeSlot:
    def __init__(self) -> None:
        self.phase = Phase.JOGANDO
        self.viewers = 0
        self.calls: list[Any] = []

    def on_viewers(self, call: Any) -> None:
        self.calls.append(call)

    def watch(self, viewers: int) -> None:
        self.viewers = viewers
        for call in self.calls:
            call()


class World:
    def __init__(self, tmp_path: Path) -> None:
        self.page, self.slot = FakePage(), FakeSlot()
        self.flags = FlagStore(tmp_path / "routines.json")
        self.busy, self.now = False, 100.0
        self.draw = LightDraw(self.page, self.slot, self.flags, lambda: self.busy,
                              clock=lambda: self.now)  # fmt: skip


@pytest.fixture
def w(tmp_path: Path) -> World:
    return World(tmp_path)


async def test_switched_off_nothing_goes_to_the_page(w: World) -> None:
    await w.draw.beat()
    assert w.page.calls == [] and w.draw.status() == {"state": "off", "rates": None}


async def test_the_pace_follows_the_cpu_tier(w: World) -> None:
    await w.flags.set(light_draw=True)
    await w.draw.beat()
    w.busy = True
    await w.draw.beat()
    assert w.page.calls == [("light", arg_of(SESSION)), ("light", arg_of(ROUTINE))]


async def test_the_remote_screen_and_the_switch_bring_the_drawing_back(w: World) -> None:
    await w.flags.set(light_draw=True)
    await w.draw.beat()
    w.slot.watch(1)
    await w.draw.beat()
    await w.draw.beat()  # já avisada: nada de novo
    assert w.page.said == ["light", "normal"] and w.draw.status()["state"] == "normal"
    w.slot.watch(0)
    await w.draw.beat()
    await w.flags.set(light_draw=False)
    await w.draw.beat()
    assert w.page.said == ["light", "normal", "light", "normal"]


async def test_a_screen_opened_during_the_beat_wins(w: World) -> None:
    await w.flags.set(light_draw=True)

    def open_screen() -> None:
        w.slot.viewers = 1

    w.page.during = open_screen
    await w.draw.beat()
    assert w.page.said == ["light", "normal"]


async def test_opening_the_screen_wakes_the_loop(w: World) -> None:
    await w.flags.set(light_draw=True)
    task = asyncio.create_task(w.draw.run())
    try:
        await asyncio.sleep(0.02)
        assert w.page.said == ["light"]
        w.slot.watch(1)
        await asyncio.sleep(0.02)  # sem esperar os 5 s da batida
        assert w.page.said == ["light", "normal"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_only_with_the_hero_in_the_game(w: World) -> None:
    await w.flags.set(light_draw=True)
    w.slot.phase = Phase.ABRINDO
    await w.draw.beat()
    assert w.page.calls == [] and w.draw.status()["state"] == "espera"


@pytest.mark.parametrize("error", [PlaywrightError("recarregando"), TimeoutError()])
async def test_a_page_that_does_not_answer_is_told_again(w: World, error: Exception) -> None:
    await w.flags.set(light_draw=True)
    w.page.fail = error
    await w.draw.beat()
    w.slot.watch(1)
    await w.draw.beat()  # a ordem de voltar também se perdeu
    w.page.fail = None
    await w.draw.beat()
    await w.draw.beat()
    assert w.page.said == ["light", "normal", "normal"]


async def test_the_panel_gets_frames_and_images_per_second(w: World) -> None:
    await w.flags.set(light_draw=True)
    w.page.answer = {"ok": True, "steps": 1000, "images": 50, "cost": 220, "err": ""}
    await w.draw.beat()
    assert w.draw.status() == {"state": "economico", "rates": None}
    w.now += 5
    w.page.answer = {"ok": True, "steps": 1100, "images": 60, "cost": 220, "err": ""}
    await w.draw.beat()
    rates = {"steps": 20.0, "images": 2.0, "cost": 220.0}
    assert w.draw.status() == {"state": "economico", "rates": rates}
    w.now += 5
    w.page.answer = {"ok": True, "steps": 3, "images": 1, "cost": 220, "err": ""}
    await w.draw.beat()  # o jogo recarregou: as contas da página recomeçam
    assert w.draw.status()["rates"] == rates


@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "why": "sem_phaser"},
        None,
        {"ok": True, "steps": 1, "images": 1, "err": "quebrou"},
    ],
)
async def test_a_game_that_refuses_shows_in_the_panel(w: World, answer: Any) -> None:
    await w.flags.set(light_draw=True)
    w.page.answer = answer
    await w.draw.beat()
    assert w.draw.status() == {"state": "recusado", "rates": None}
