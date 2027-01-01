"""O Trono da Tormenta pela página: scripts de uma execução, como os da mina e das masmorras.
Aprendido na tela em 01/01/2027, com o dono (chefe Abyron, Normal, Desafio 2).

O que é de onde:
- DOM: a janela `.slWin.slPanel-trono-tormenta` (dock EVENTOS → "Trono da Tormenta"). Os chefes são
  `button.tnCard` (`is-dark` ainda não chegou, `is-done` "Vencido hoje"); os Desafios, `.tnDot`
  (`is-next` o da vez, `is-won`, `is-locked`); o botão de baixo, `.tnStart`, diz "CRIAR GRUPO" e
  depois "COMEÇAR A LUTA"; `.tnCount` é o tamanho do grupo ("1/5"). Na luta o `<html>` tem `slTrono`
  e, na mecânica, `slCinema`. O fim é um `.slHudPopup` ("VITÓRIA NO TRONO", "NÃO FOI DESSA VEZ!").
- A luta: o motor do chefe, dentro do jogo (`world.torreFx.art`). `motor.FX.avisos` são os golpes
  marcados no chão (círculo, cone ou linha, com a hora do impacto em `tImp`, no relógio
  `motor.rel`), `motor.GO.M.estado()` o que segue ativo depois da marca (o jato, as ondas) e
  `motor.B.mapa.grid` onde dá para pisar. `mec.motor.ME.m()` é a mecânica em andamento: qual é,
  em que fase está e as peças dela. O gancho só lê; nada é mandado ao servidor por fora do jogo: o
  herói anda pelas teclas, toca no desenho do jogo e usa os botões, como o jogador.
- As peças: a bolsa (`.slWin.slPanel-inventory`), com um `.slInvEq` por lugar do corpo.
- Talentos e Status: as árvores são `button.slTalSlot` e os slots de atributos `button.slCharSlot`
  (`aria-pressed`). A troca é grátis, sem pergunta, e só na cidade inicial (Seul).

Regras medidas na luta (01/01):
- A vida do chefe sai do Poder do herói na hora em que ele entra, até o primeiro dano: 5 bi com as
  peças, 107 milhões sem elas (Poder de 18,3 milhões para 0,15). Depois do primeiro dano, ela só é
  refeita em passos de até 3x, para cima ou (no começo de uma mecânica) para baixo, mantendo a
  porcentagem, e em exatos 50% ele fica imune até o passo seguinte. É o truque do dono ("tenta
  remover os itens, entra na luta. depois equipa"): entrar sem as peças, dar um dano, desviar até
  acertar uma mecânica com a vida dele já pequena, vestir tudo e gastar os golpes de uma vez. Cerca
  de 1:30 de luta, contra 5:41 da normal.
- Perder não gasta nada e não tira o Desafio; são 5 corações, e cada queda gasta um.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.market.ui import Page
from app.routines.dungeon_ui import Result, _result

# Os chefes cujas mecânicas o keeper sabe. Os outros chegam com o tempo (o 2º, no Desafio 5 do
# Abyron) e trazem cinco mecânicas novas: ficam para quando o dono ensinar.
KNOWN_BOSSES = ("Abyron",)
# Os golpes do Arqueiro que o truque usa: o que aumenta o dano, os pequenos (até os 50%), o que
# passa dos 50% e o maior (logo depois do passo da vida). Sem eles (outra classe), a luta é normal.
SKILLS: dict[str, Any] = {
    "buff": "Foco do Caçador",
    "small": ["Disparo Duplo", "Tiro Preciso"],
    "gate": "Chuva de Flechas",
    "big": "Sentença do Julgamento",
    # A vida que o estouro tira antes de o jogo refazer a dele (~1 s): a Sentença tirou de 72 a 132
    # milhões nas 12 entradas de 01/01.
    "burst": 60_000_000,
    # Sem as peças são ~0,17 milhão por segundo: com a vida nisto, menos de 2 min até o fim.
    "naked": 20_000_000,
}
SLOT_TALENTS = "talents"
SLOT_STATUS = "status"

_HELP = r"""
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\s+/g, ' ').trim();
"""

# O que a rotina olha a cada passo, só DOM.
STATE_JS = (
    "() => {"
    + _HELP
    + r"""
  const cls = document.documentElement.classList;
  const end = [...document.querySelectorAll('.slHudPopup')].filter(vis)
    .find((p) => /VITÓRIA NO TRONO|NÃO FOI DESSA VEZ/i.test(text(p)));
  return {
    inThrone: cls.contains('slTrono') && !cls.contains('slTronoMenu'),
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(text(m))),
    ended: !!end,
    won: !!end && /VITÓRIA NO TRONO/i.test(text(end)),
    text: end ? text(end).replace(/✕|FECHAR|TENTAR DE NOVO/gi, '').trim().slice(0, 400) : '',
    skills: [...document.querySelectorAll('button.slHudSkill')]
      .map((b) => (b.getAttribute('aria-label') || '').trim()).filter(Boolean),
  };
}"""
)

# As janelas que o jogo abre por cima ao entrar (o aviso do evento de guilda, a fila de avisos) e
# que não são `.slModal`, das quais as rotinas já cuidam: com uma na frente, a tecla da bolsa não
# abre nada (visto em 01/01, com o herói sem as peças depois de a página recarregar). Só pelo ✕ ou
# por "Fechar"/"Entendi" dela; o aviso de AFK nunca é tocado.
CLEAR_JS = (
    "async () => {"
    + _HELP
    + r"""
  const closed = [];
  for (let round = 0; round < 5; round += 1) {
    const top = [...document.querySelectorAll('.slLayer-modal > *')].filter(vis)
      .filter((e) => !e.matches('.slModalFundo,.slModal,.twAfk,.dbkAfk')
        && !e.querySelector('.slModal,.twAfk,.dbkAfk')
        && !/ainda está aí|ESTOU AQUI/i.test(text(e))).pop();
    if (!top) break;
    const b = [...top.querySelectorAll('button')].filter(vis)
      .find((x) => /^(✕|Fechar|Entendi)$/i.test(text(x))
        || /^Fechar$/i.test(x.getAttribute('aria-label') || ''));
    if (!b) break;
    closed.push((text(top.querySelector('h1,h2,h3,h4')) || text(top)).slice(0, 40));
    b.click();
    await sl(400);
  }
  return {ok: true, detail: closed};
}"""
)

CLOSE_END_JS = (
    "async () => {"
    + _HELP
    + r"""
  const end = [...document.querySelectorAll('.slHudPopup')].filter(vis)
    .find((p) => /VITÓRIA NO TRONO|NÃO FOI DESSA VEZ/i.test(text(p)));
  if (!end) return {ok: true, why: 'sem_fim'};
  const b = [...end.querySelectorAll('button')].find((x) => /^Fechar$/i.test(text(x)));
  if (!b) return {ok: false, why: 'sem_fechar'};
  b.click();
  for (let i = 0; i < 40 && document.documentElement.classList.contains('slTrono'); i += 1) {
    await sl(500);
  }
  return document.documentElement.classList.contains('slTrono')
    ? {ok: false, why: 'ainda_no_trono'} : {ok: true};
}"""
)

_PANEL = (
    _HELP
    + r"""
  const panel = () => document.querySelector('.slWin.slPanel-trono-tormenta');
  const openPanel = async () => {
    if (!panel()) {
      const dock = [...document.querySelectorAll('button.slHudDockBtn')]
        .find((b) => b.dataset.cat === 'events');
      if (!dock) return 'sem_dock';
      dock.click();
      await sl(600);
      const item = [...document.querySelectorAll('button.slHudDrawerItem')]
        .filter(vis).find((b) => /^Trono da Tormenta/i.test(text(b)));
      if (!item) return 'sem_trono';
      item.click();
    }
    for (let i = 0; i < 40 && !(panel() && panel().querySelector('.tnCard')); i += 1) await sl(250);
    if (!panel()) return 'sem_painel';
    if (!panel().querySelector('.tnCard')) return 'sem_chefes';
    const tab = [...panel().querySelectorAll('.slTab')].find((b) => /^Lutar$/i.test(text(b)));
    if (tab && !tab.classList.contains('slTabOn')) { tab.click(); await sl(500); }
    return '';
  };
  const closePanel = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  const read = () => ({
    cards: [...panel().querySelectorAll('.tnCard')].map((c) => ({
      text: text(c),
      done: c.classList.contains('is-done') || /Vencido hoje/i.test(text(c)),
      dark: c.classList.contains('is-dark'),
    })),
    // "Normal, Desafio 2": o Desafio escolhido, entre as duas setas.
    stage: text(panel().querySelector('.tnStep b')),
    count: parseInt(text(panel().querySelector('.tnCount')), 10) || 0,
  });
"""
)

READ_PANEL_JS = (
    "async () => {"
    + _PANEL
    + r"""
  const why = await openPanel();
  if (why) { closePanel(); return {ok: false, why}; }
  const out = read();
  closePanel();
  return {ok: true, ...out};
}"""
)

START_JS = (
    "async ({boss}) => {"
    + _PANEL
    + r"""
  const why = await openPanel();
  if (why) { closePanel(); return {ok: false, why}; }
  const no = (code, detail) => { closePanel(); return {ok: false, why: code, detail}; };
  const card = () => [...panel().querySelectorAll('.tnCard')].find((c) => text(c).includes(boss));
  if (!card()) return no('sem_chefe');
  if (!card().classList.contains('on')) { card().click(); await sl(700); }
  // O Desafio da vez, que o painel já traz escolhido.
  const next = panel().querySelector('.tnDot.is-next');
  if (next && !next.classList.contains('on')) { next.click(); await sl(500); }
  const go = () => panel() && panel().querySelector('.tnStart');
  if (go() && /^Criar grupo$/i.test(text(go()))) {
    go().click();
    for (let i = 0; i < 24 && !(go() && /^Começar a luta$/i.test(text(go()))); i += 1) {
      await sl(250);
    }
  }
  const {stage, count} = read();
  // Só sozinho: o grupo com outros jogadores é do dono.
  if (count > 1) return no('grupo_com_outros', [String(count)]);
  if (!go() || !/^Começar a luta$/i.test(text(go()))) return no('sem_comecar', [text(go())]);
  if (go().disabled) return no('comecar_desligado');
  // Aceito, o botão vira "Cancelar" (a contagem de 10 s) e a janela fecha sozinha. 01/01: um
  // clique logo depois de outra luta não pegou, e a janela ficou aberta.
  const old = new Set(document.querySelectorAll('.slToast-error'));
  const counting = () => !go() || /^Cancelar$/i.test(text(go()));
  for (let k = 0; k < 3 && !counting(); k += 1) {
    go().click();
    for (let i = 0; i < 10 && !counting(); i += 1) await sl(200);
  }
  if (counting()) return {ok: true, detail: [stage]};
  const said = [...document.querySelectorAll('.slToast-error')].find((t) => !old.has(t));
  if (said) return no('recusado', [text(said).slice(0, 120)]);
  return no('sem_contagem');
}"""
)

# O cérebro da luta: posto uma vez por luta, roda na página a cada 30 ms enquanto o keeper olha
# (`WATCH_JS` renova o `beat`; 8 s sem ele, solta as teclas). Parte da página porque o truque e o
# desvio pedem respostas de décimos de segundo.
#
# - Mecânicas: `MEC` tem uma função por mecânica do Abyron, com as peças que o motor dá. O toque é
#   no desenho do jogo, no lugar da peça; com uma janela na frente, não toca.
# - Desvio: entre 16 direções e 6 distâncias, o ponto fora de todos os golpes na hora em que cada um
#   cai, perto, a boa distância do chefe (o Arqueiro alcança) e longe das paredes. Sem tempo de sair
#   andando, o Rolamento na hora do golpe.
# - O truque, por fases: `nu` (automático até o primeiro dano), `espera` (só desvia até a vida do
#   chefe caber no estouro, depois bate; até acertar uma mecânica), `pronto` (para e espera a
#   recarga), `vestir`, `estouro` (golpes pequenos até os 50%), `final` (o golpe grande e o resto).
#   Se sobrar vida, `normal`: a luta comum. No plano `pelado`, depois da `espera` vem a `cozinha`:
#   bate sem as peças até o fim.
BRAIN_JS = r"""async ({plan, skills}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const V = 1;
  const T = (window.__lvlThrone = window.__lvlThrone || {});
  T.plan = plan;
  T.skills = skills;
  // 'truque': entra sem as peças e veste na hora certa; 'pelado': sem elas até o fim; 'vestir': só
  // veste (o keeper voltou no meio da luta); 'normal': a luta comum, já vestido.
  T.phase = {truque: 'nu', pelado: 'nu', vestir: 'vestir'}[plan] || 'normal';
  T.bare = plan !== 'normal';
  T.bareAtStart = plan === 'truque' || plan === 'pelado';
  T.beat = Date.now();
  T.log = [];
  T.mecs = [];
  T.stats = {dodges: 0, rolls: 0, downs: 0};
  T.dressTries = 0;
  T.castAt = {};
  T.dressing = false;
  T.dressAt = 0;
  T.m = null;
  T.why = '';
  T.err = '';
  T.boss = null;
  T.wasMec = false;
  T.mecEnd = 0;
  T.dir = -1;
  T.spin = 0;
  T.at = performance.now();
  if (!T.game) {
    const known = window.__lvlMine && window.__lvlMine.game;
    if (known) T.game = known;
  }
  if (!T.game) {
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
    const orig = proto.processQueue;
    let got = null;
    proto.processQueue = function (...a) { if (!got) got = this; return orig.apply(this, a); };
    for (let i = 0; i < 30 && !got; i += 1) await sl(100);
    proto.processQueue = orig;
    if (!got || !got.game) return {ok: false, why: 'sem_quadro'};
    T.game = got.game;
  }
  if (T.v === V && T.iv) return {ok: true, why: 'ja'};
  if (T.iv) clearInterval(T.iv);
  T.v = V;

  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const say = (m) => {
    T.log.push(Math.round(performance.now() - T.at) + ' ' + m);
    if (T.log.length > 160) T.log.shift();
  };
  T.say = say;
  const million = (n) => (n / 1e6).toFixed(1);
  const world = () => T.game.scene.getScene('world');
  const css = () => document.documentElement.classList;

  // --- teclado e ponteiro
  const KEYS = {w: 'KeyW', a: 'KeyA', s: 'KeyS', d: 'KeyD', i: 'KeyI', ' ': 'Space'};
  const key = (type, k) => window.dispatchEvent(new KeyboardEvent(type,
    {key: k, code: KEYS[k] || 'Digit' + k, bubbles: true, cancelable: true}));
  const tap = (k) => { key('keydown', k); setTimeout(() => key('keyup', k), 40); };
  T.keys = new Set();
  const press = (dirs) => {
    const want = new Set(dirs);
    for (const k of [...T.keys]) if (!want.has(k)) { key('keyup', k); T.keys.delete(k); }
    for (const k of want) if (!T.keys.has(k)) { key('keydown', k); T.keys.add(k); }
  };
  const stop = () => { if (T.keys.size) press([]); };
  T.stop = stop;
  // Do mapa para a tela: a câmera do próprio jogo.
  const client = (x, y) => {
    const cam = world().cameras.main;
    const r = T.game.canvas.getBoundingClientRect();
    return {x: r.x + (x - cam.worldView.x) * cam.zoom * r.width / cam.width,
      y: r.y + (y - cam.worldView.y) * cam.zoom * r.height / cam.height};
  };
  const fire = (el, type, p, down) => {
    const C = type.startsWith('pointer') ? PointerEvent : MouseEvent;
    el.dispatchEvent(new C(type, {bubbles: true, cancelable: true, clientX: p.x, clientY: p.y,
      button: 0, buttons: down ? 1 : 0, pointerId: 1, pointerType: 'mouse', isPrimary: true}));
  };
  // O toque só vai para o desenho do jogo (canvas): com uma janela ou um botão na frente, não toca.
  const canvasAt = (p) => {
    const el = document.elementFromPoint(p.x, p.y);
    return el && el.tagName === 'CANVAS' ? el : null;
  };
  const touch = (x, y) => {
    const p = client(x, y);
    const el = canvasAt(p);
    if (!el) return false;
    fire(el, 'pointermove', p, false);
    fire(el, 'pointerdown', p, true);
    fire(el, 'mousedown', p, true);
    fire(el, 'pointerup', p, false);
    fire(el, 'mouseup', p, false);
    fire(el, 'click', p, false);
    return true;
  };
  const aim = (x, y) => {
    const p = client(x, y);
    const el = canvasAt(p);
    if (!el) return;
    fire(el, 'pointermove', p, false);
    fire(el, 'mousemove', p, false);
  };

  // --- o que o jogo mostra
  const actorOf = (id) => {
    const e = world().entities.entries.get(id);
    return e && e.actor;
  };
  const motor = () => {
    const fx = world().torreFx;
    return fx && fx.art && fx.art.motor ? fx.art.motor : null;
  };
  const mecMotor = () => {
    const fx = world().torreFx;
    return fx && fx.art && fx.art.mec && fx.art.mec.motor ? fx.art.mec.motor : null;
  };
  const skill = (name) => [...document.querySelectorAll('button.slHudSkill')]
    .filter((b) => !b.classList.contains('slHudRoll') && !b.classList.contains('slHudAttack'))
    .map((b, i) => ({b, i, name: (b.getAttribute('aria-label') || '').trim()}))
    .find((s) => s.name === name);
  const ready = (s) => !!s && !s.b.classList.contains('slHudSkillOff');
  const cast = (name) => {
    const s = skill(name);
    // A barra só mostra a recarga um instante depois: a mesma tecla de novo atrasaria os outros.
    const now = performance.now();
    if (!ready(s) || now - (T.castAt[name] || -1e9) < 450) return false;
    T.castAt[name] = now;
    tap(String(s.i + 1));
    say(name);
    return true;
  };
  const mode = () => {
    const f = document.querySelector('.slFs');
    if (!f || !vis(f)) return '';
    return ['auto', 'semi', 'manual'].find((m) => f.classList.contains('is-' + m)) || '';
  };
  const setMode = (want) => {
    const now = mode();
    if (!now || now === want) return now === want;
    const item = document.querySelector('.slFsItem.is-' + want);
    if (item) { item.click(); return false; }
    if (performance.now() - (T.chipAt || 0) < 150) return false;
    T.chipAt = performance.now();
    const chip = document.querySelector('button.slFsChip');
    if (chip) chip.click();
    const now2 = document.querySelector('.slFsItem.is-' + want);
    if (now2) now2.click();
    return false;
  };

  // --- as mecânicas (estado `m`: {c: qual, f: entra/joga/fim, j: peças, certos, erros})
  const every = (name, ms) => {
    const S = T.m.t;
    const now = performance.now();
    if (now - (S[name] || -1e9) < ms) return false;
    S[name] = now;
    return true;
  };
  const MEC = {
    // A ordem das runas: uma pedra por onda, e o herói em cima dela antes de `on[i]`.
    mare(m, tj, me) {
      const i = m.j.foi.length;
      const stone = m.j.p.find((p) => p.s === m.j.o[i]);
      if (!stone) return;
      if (Math.hypot(me.x - stone.x, me.y - stone.y) < 14) return;
      if (every('go' + i, 450)) touch(stone.x, stone.y);
    },
    // `o[lugar]` = concha; a da pérola é `p`.
    perolas(m, tj, me, J, base) {
      if (m.j.f !== 'escolhe' || m.j.q !== -1) return;
      const at = J.perolas.X[m.j.o.indexOf(m.j.p)];
      if (at && every('abre' + m.j.n, 500)) touch(base.x + at[0], base.y + at[1] - 70);
    },
    // Cada válvula pede um tanto de giro para o lado dela (`s`); `a` é o que já girou.
    valvulas(m, tj, me, J) {
      const v = m.j.v.find((x) => !x.ok && Math.abs(x.a) < J.valvulas.ALVO);
      const S = T.m;
      if (S.drag && S.drag.v !== v) {
        fire(S.drag.el, 'pointerup', S.drag.p, false);
        fire(S.drag.el, 'mouseup', S.drag.p, false);
        S.drag = null;
        S.freeAt = performance.now();
      }
      if (!v || performance.now() - (S.freeAt || 0) < 120) return;
      const c = J.valvulas.meio(v);
      const spot = (g) => client(c.x + 42 * Math.cos(g), c.y + 42 * Math.sin(g));
      if (!S.drag) {
        const p = spot(-Math.PI / 2);
        const el = canvasAt(p);
        if (!el) return;
        S.drag = {v, el, g: -Math.PI / 2, p};
        fire(el, 'pointermove', p, false);
        fire(el, 'pointerdown', p, true);
        fire(el, 'mousedown', p, true);
        return;
      }
      for (let k = 0; k < 2; k += 1) {
        S.drag.g += v.s * 0.245;
        S.drag.p = spot(S.drag.g);
        fire(S.drag.el, 'pointermove', S.drag.p, true);
        fire(S.drag.el, 'mousemove', S.drag.p, true);
      }
    },
    // Andar até a bolha clara; a roxa (`r`) envenena.
    folego(m, tj, me) {
      const b = m.j.b;
      if (!b) return;
      if (b !== T.m.bubble) { T.m.bubble = b; T.m.t.ar = 0; }
      if (every('ar', 450)) touch(b.x, b.y);
    },
    // Os que sobem (`s`) sem aliado preso (`al`).
    tentaculos(m, tj, me, J) {
      const v = m.j.v.filter((x) => x.s && !x.r && !x.al && tj - x.t > 120)
        .sort((a, b) => a.t + a.ms - b.t - b.ms)[0];
      if (!v) return;
      const p = J.tentaculos.p(v);
      if (every('bate' + v.t, 260)) touch(p.x, p.y - 60);
    },
    // Ligar os nós na ordem da luz, depois que ela termina (`t1`).
    selo(m, tj) {
      if (tj < m.j.t1 + 60) return;
      const node = m.j.n[m.j.o[m.j.f.length]];
      if (node && every('no' + m.j.f.length, 420)) touch(node.x, node.y);
    },
    // Pisar na laje acesa (`a`) e atirar.
    disparo(m, tj, me) {
      const p = m.j.p[m.j.a];
      if (!p || m.certos) return;
      const d = Math.hypot(me.x - p.x, me.y - p.y);
      if (d > 20) { if (every('vai' + m.j.a, 350)) touch(p.x, p.y); return; }
      if (every('tiro', 300)) tap(' ');
    },
  };
  const mechanic = (mm) => {
    const ME = mm.ME;
    const m = ME.m();
    if (!m) return;
    if (!T.m || T.m.ref !== m) {
      T.m = {ref: m, t: {}, c: m.c, known: !!MEC[m.c]};
      say('mecanica ' + m.c + (MEC[m.c] ? '' : ' (desconhecida)'));
    }
    if (m.f === 'fim' && !T.m.end) {
      T.m.end = true;
      const g = m.g || {};
      T.mecs.push({c: m.c, ok: !!(g.ok || m.r), perf: !!g.perf, certos: m.certos, erros: m.erros});
      say('fim ' + m.c + ' ' + (g.ok || m.r ? 'certa' : 'errada') + (g.perf ? ' perfeita' : ''));
    }
    if (m.f !== 'joga' || !T.m.known) return;
    const fx = world().torreFx;
    MEC[m.c](m, ME.tj(), fx.art.mec.body || actorOf(world().entities.own), ME.J, mm.pos());
  };

  // --- desviar dos golpes marcados no chão
  // Medido na luta (01/01): as medidas do golpe valem `k` (2) vezes o número dele, e o servidor
  // cobra o golpe ~0,2 s antes da hora da marca (`EARLY`). Quem está rolando não leva.
  const R = 24, SPEED = 165, EARLY = 230;
  const inside = (a, x, y, pad, k) => {
    const f = a.f;
    const ray = (f.raio || 120) * k;
    return a.centros.some((c) => {
      const dx = x - c.x, dy = y - c.y, d = Math.hypot(dx, dy);
      if (f.tipo === 'cone') {
        if (d >= ray + pad) return false;
        if (d < pad + 8) return true;
        let g = Math.abs(Math.atan2(dy, dx) - f.ang) % (2 * Math.PI);
        if (g > Math.PI) g = 2 * Math.PI - g;
        return g < f.arco / 2 + Math.atan2(pad, d);
      }
      if (f.tipo === 'linha') {
        const u = dx * Math.cos(f.ang) + dy * Math.sin(f.ang);
        const v = Math.abs(-dx * Math.sin(f.ang) + dy * Math.cos(f.ang));
        return u > -pad && u < ray + pad && v < (f.largura || 80) * k / 2 + pad;
      }
      return d < ray + pad;
    });
  };
  T.inside = inside;
  // Os golpes de agora: as marcas e o que segue ativo depois delas (o jato e as ondas).
  const threats = (mo, bo) => {
    const k = mo.k || 2;
    const rel = mo.rel;
    const out = (mo.FX.avisos || []).filter((a) => a.tImp > rel - 150)
      .map((a) => ({dt: Math.max(0, a.tImp - rel - EARLY),
        hit: (x, y, pad) => inside(a, x, y, pad, k)}));
    const live = mo.GO.M && typeof mo.GO.M.estado === 'function' ? mo.GO.M.estado() : {};
    const jet = live.jorro;
    if (jet && jet.ate > rel) {
      const a = {f: {tipo: 'linha', raio: jet.R, ang: jet.ang, largura: 86}, centros: [bo]};
      out.push({dt: 0, hit: (x, y, pad) => inside(a, x, y, pad, k)});
    }
    for (const o of live.ondas || []) {
      const left = (o.R || 600) + 80 - Math.hypot(o.x - o.x0, o.y - o.y0);
      const hit = (x, y, pad) => {
        const u = (x - o.x) * o.ux + (y - o.y) * o.uy;
        const v = Math.abs(-(x - o.x) * o.uy + (y - o.y) * o.ux);
        return u > -50 && u < left && v < (o.L || 132) / 2 + pad;
      };
      out.push({dt: 250, hit});
    }
    return out;
  };
  // Onde dá para pisar: o mapa da arena do próprio jogo (quadrados de 32, '0' = livre), menos as
  // faixas estreitas. Dono, 01/01: "na parte mais baixa do mapa. tem um portao, e se vc desvia pra
  // la. nao da pra andar pro lado, pq fica preso na 'escada' da arena": a escada tem 7 quadrados de
  // largura, e entre as colunas há cantos de 2 a 8.
  const WIDE = 10;
  const floorOf = (g) => {
    if (T.floor && T.floorOf === g) return T.floor;
    T.floorOf = g;
    T.floor = g.map((row) => {
      const ok = [];
      for (const run of row.matchAll(/0+/g)) {
        if (run[0].length < WIDE) continue;
        for (let i = 0; i < run[0].length; i += 1) ok[run.index + i] = true;
      }
      return ok;
    });
    return T.floor;
  };
  const free = (mo, x, y) => {
    const g = mo.B && mo.B.mapa && mo.B.mapa.grid;
    if (!g) return Math.hypot((x - ARENA.x) / 560, (y - ARENA.y) / 250) < 1;
    const row = floorOf(g)[Math.floor(y / 32)];
    return !!row && !!row[Math.floor(x / 32)];
  };
  // Parede mesmo. Com o herói já numa faixa estreita, o caminho para fora passa por ela.
  const wall = (mo, x, y) => {
    const g = mo.B && mo.B.mapa && mo.B.mapa.grid;
    return !!g && (g[Math.floor(y / 32)] || '')[Math.floor(x / 32)] !== '0';
  };
  // A arena é oval, e fugir reto acaba na parede: "a arena é curcular, a tendencia é desviar em
  // circulos" (dono, 01/01). `edge` diz o quanto o ponto está perto da borda (1 = nela), e `turn` o
  // quanto a direção roda em volta do centro (-1 a 1; 0 = reto): o herói segue para o mesmo lado.
  const ARENA = {x: 912, y: 832, rx: 688, ry: 288};
  const edge = (x, y) => Math.hypot((x - ARENA.x) / ARENA.rx, (y - ARENA.y) / ARENA.ry);
  const turn = (x, y, ux, uy) => {
    const px = (x - ARENA.x) / ARENA.rx, py = (y - ARENA.y) / ARENA.ry;
    const vx = ux / ARENA.rx, vy = uy / ARENA.ry;
    return (px * vy - py * vx) / ((Math.hypot(px, py) * Math.hypot(vx, vy)) || 1);
  };
  const DIRS = [];
  for (let i = 0; i < 16; i += 1) DIRS.push([Math.cos(i * Math.PI / 8), Math.sin(i * Math.PI / 8)]);
  const NEAR = 350, FAR = 430;
  // O melhor ponto para estar quando cada golpe cair: fora de todos, perto, a boa distância.
  const choose = (me, bo, mo, list) => {
    const stuck = !free(mo, me.x, me.y);
    const blocked = (x, y) => (stuck ? wall(mo, x, y) : !free(mo, x, y));
    const cost = (ux, uy, dist) => {
      let s = 0;
      for (const a of list) {
        const walk = Math.min(dist, SPEED * a.dt / 1000);
        const x = me.x + ux * walk, y = me.y + uy * walk;
        if (a.hit(x, y, R)) s += 1e4 - Math.min(a.dt, 2000) * 0.25;
        else if (a.hit(x, y, R + 18)) s += 50;
      }
      const x = me.x + ux * dist, y = me.y + uy * dist;
      for (let d = 32; d <= dist; d += 32) if (blocked(me.x + ux * d, me.y + uy * d)) s += 1500;
      if (!free(mo, x, y)) s += 1500;
      for (const [ex, ey] of [[70, 0], [-70, 0], [0, 60], [0, -60]]) {
        if (!free(mo, x + ex, y + ey)) s += 22;
      }
      s += Math.max(0, edge(x, y) - 0.75) * 500;
      if (dist) s += Math.max(0, -T.spin * turn(me.x, me.y, ux, uy)) * 110;
      const d = Math.hypot(x - bo.x, y - bo.y);
      if (d < NEAR) s += (NEAR - d) * 0.9;
      else if (d > FAR) s += (d - FAR) * 0.9;
      return s + dist * 0.2;
    };
    const here = cost(0, 0, 0);
    let best = {s: here, d: 0, i: -1};
    DIRS.forEach(([ux, uy], i) => {
      for (const dist of [40, 80, 130, 190, 260, 340]) {
        let s = cost(ux, uy, dist);
        if (i === T.dir) s -= 40;
        if (s < best.s) best = {s, d: dist, i};
      }
    });
    return {best, here};
  };
  const dodge = (me, bo, mo) => {
    const list = threats(mo, bo);
    const {best, here} = choose(me, bo, mo, list);
    const danger = list.some((a) => a.hit(me.x, me.y, R));
    const move = best.i >= 0 && (danger || here - best.s > (T.dir >= 0 ? 10 : 55));
    if (danger && !T.danger) T.stats.dodges += 1;
    T.danger = danger;
    if (!move) { T.dir = -1; stop(); } else {
      T.dir = best.i;
      const [ux, uy] = DIRS[best.i];
      const t = turn(me.x, me.y, ux, uy);
      if (Math.abs(t) > 0.4) T.spin = Math.sign(t);
      const dirs = [];
      if (ux > 0.38) dirs.push('d');
      if (ux < -0.38) dirs.push('a');
      if (uy > 0.38) dirs.push('s');
      if (uy < -0.38) dirs.push('w');
      press(dirs);
    }
    // Andando não sai a tempo: o Rolamento, para a hora do golpe cair no meio dele.
    const now = performance.now();
    const late = list.filter((a) => a.dt < 200 && a.hit(me.x, me.y, 10));
    if (late.length && now - (T.rollAt || 0) > 520) {
      T.rollAt = now;
      T.stats.rolls += 1;
      tap(' ');
    }
  };

  // --- vestir de volta no meio da luta ("Equipar melhores")
  const dress = async () => {
    T.dressing = true;
    T.dressTries += 1;
    const t0 = performance.now();
    const own = () => actorOf(world().entities.own) || {};
    const before = own().maxHp || 1;
    try {
      cast(T.skills.buff);
      await sl(60);
      const panel = () => document.querySelector('.slPanel-inventory');
      if (!panel()) tap('i');
      for (let i = 0; i < 30 && !panel(); i += 1) await sl(25);
      if (!panel()) { say('a bolsa nao abriu'); return false; }
      let best = null;
      for (let i = 0; i < 30 && !best; i += 1) {
        best = panel() && panel().querySelector('.slInvBestBtn');
        if (!best) await sl(25);
      }
      // As de combate já no corpo (o keeper voltou depois de elas voltarem): nada a fazer.
      const worn = () => (panel() ? panel().querySelectorAll('.slInvEq .slSlotFull').length : 0);
      if (worn() >= 5) { say('ja estava vestido'); return true; }
      if (!best) { say('sem Equipar melhores'); return false; }
      best.click();
      let ok = null;
      for (let i = 0; i < 40 && !ok; i += 1) {
        await sl(25);
        // O botão nasce desligado por ~50 ms (a conta das peças): o clique antes disso se perde.
        ok = [...document.querySelectorAll('.slModal button')].filter((b) => vis(b) && !b.disabled)
          .find((b) => /^Equipar melhores$/i.test((b.innerText || '').trim()));
      }
      if (!ok) { say('sem a pergunta do Equipar melhores'); return false; }
      ok.click();
      for (let i = 0; i < 60; i += 1) {
        await sl(25);
        if ((own().maxHp || 0) > before * 3) break;
      }
      const done = (own().maxHp || 0) > before * 3 || worn() >= 5;
      say((done ? 'vestido' : 'nao vestiu') + ' em ' + Math.round(performance.now() - t0) + ' ms');
      return done;
    } finally {
      const w = document.querySelector('.slPanel-inventory .slWinClose');
      if (w) w.click();
      T.dressing = false;
    }
  };

  const tick = () => {
    if (Date.now() - T.beat > 8000 || !css().contains('slTrono')) { stop(); return; }
    const w = world();
    const mo = motor();
    const me = w && actorOf(w.entities.own);
    if (!w || !mo || !me) { stop(); return; }
    const bo = actorOf(w.torreFx.boss);
    const mm = mecMotor();
    const playing = !!(mm && mm.ME.ativo && mm.ME.ativo());
    if (me.hp <= 0 && !T.down) { T.down = true; T.stats.downs += 1; say('caiu'); }
    if (me.hp > 0) T.down = false;
    if (bo) {
      // No truque, a vida do chefe a cada passo fica no registro (o estouro dura ~2 s).
      const was = T.boss;
      const burst = T.phase === 'estouro' || T.phase === 'final';
      if (was && T.bareAtStart && (was.max !== bo.maxHp
          || (burst && was.hp - bo.hp > bo.maxHp * 0.02))) {
        say('vida ' + million(bo.hp) + '/' + million(bo.maxHp));
      }
      T.boss = {hp: bo.hp, max: bo.maxHp};
    }
    if (playing) {
      // Uma mecânica no meio do estouro: ele recomeça depois dela, com a vida de agora.
      if (bo) T.ref = bo.maxHp;
      T.burstAt = T.finalAt = performance.now();
      T.wasMec = true;
      stop();
      T.dir = -1;
      mechanic(mm);
      return;
    }
    if (T.wasMec) { T.wasMec = false; T.mecEnd = performance.now(); }
    if (T.m && T.m.drag) T.m.drag = null;
    const hud = mode();
    if (!hud || !bo || T.down || css().contains('slCinema')) { stop(); return; }
    const now = performance.now();
    if (T.phase === 'nu') {
      // Sem as peças: o automático até o primeiro dano (é ele que trava a vida do chefe)...
      if (bo.hp < bo.maxHp) {
        T.phase = 'espera';
        say('primeiro dano ' + million(bo.hp) + '/' + million(bo.maxHp));
        setMode('manual');
      } else if (hud !== 'auto') setMode('auto');
      return;
    }
    if (T.phase === 'espera') {
      // ...depois só desviar: no começo de cada mecânica o jogo refaz a vida dele pelo dano médio,
      // e com quase nenhum ela cai a um terço (107, 36, 17 milhões). Bater antes disso atrasa: sem
      // as peças são ~0,2 milhão por segundo. Quando a vida já cabe no estouro, aí sim ele bate
      // (SEMI) até a mecânica certa, que deixa o dano 20 a 35% maior por ~15 s (dono, 01/01: "vamos
      // 'cozinhando' ele").
      if (T.plan === 'pelado') {
        // O plano B do dono, feito por ele à mão (3:41): encolhida a vida, bate sem as peças até o
        // fim.
        if (bo.maxHp <= T.skills.naked || T.mecs.length >= 4) {
          T.phase = 'cozinha';
          say('cozinhando com ' + million(bo.hp) + '/' + million(bo.maxHp));
        } else if (hud !== 'manual') setMode('manual');
        dodge(me, bo, mo);
        return;
      }
      const need = bo.hp < bo.maxHp * 0.495 ? bo.hp : bo.maxHp * 1.5;
      const fits = need <= T.skills.burst;
      const last = T.mecs[T.mecs.length - 1];
      // Só logo depois de uma: a vida encolhe no começo da seguinte, e vestir ali seria vestir com
      // ela entrando na tela (visto em 01/01).
      const fresh = T.mecEnd && now - T.mecEnd < 4000 && last;
      // Sem as peças cada golpe é uma queda, e são 5 corações: na 3ª, veste e luta.
      const risky = T.stats.downs >= 3;
      if ((fresh && ((last.ok && fits) || T.mecs.length >= 4)) || risky) {
        T.phase = 'pronto';
        T.readyAt = now;
        say('pronto com ' + million(bo.hp) + '/' + million(bo.maxHp) + (risky ? ' (quedas)' : ''));
      } else if (hud !== (fits ? 'semi' : 'manual')) setMode(fits ? 'semi' : 'manual');
      dodge(me, bo, mo);
      return;
    }
    if (T.phase === 'cozinha') {
      if (hud !== 'semi') setMode('semi');
      dodge(me, bo, mo);
      return;
    }
    if (T.phase === 'pronto') {
      // Para de bater e espera os golpes voltarem da recarga, com o aumento de dano ainda valendo.
      if (hud !== 'manual') setMode('manual');
      const all = [T.skills.big, T.skills.buff, ...T.skills.small];
      const late = all.filter((n) => !ready(skill(n)));
      if ((!late.length && hud === 'manual') || now - T.readyAt > 7000) {
        T.phase = 'vestir';
        if (late.length) say('ainda em recarga: ' + late.join(', '));
      }
      dodge(me, bo, mo);
      return;
    }
    if (T.phase === 'vestir') {
      stop();
      if (T.dressing) return;
      if (T.dressTries >= 4) { T.phase = 'normal'; T.why = 'nao_vestiu'; return; }
      if (now - T.dressAt < 400) return;
      T.ref = bo.maxHp;
      T.open = bo.hp < bo.maxHp * 0.495;
      dress().then((ok) => {
        T.dressAt = performance.now();
        if (!ok) return;
        T.bare = false;
        T.phase = T.plan === 'truque' && !T.why ? 'estouro' : 'normal';
        T.burstAt = performance.now();
      });
      return;
    }
    if (T.phase === 'estouro') {
      if (T.dressing) return;
      aim(bo.x, bo.y - 60);
      // Nos 50% ele fica imune até o jogo refazer a vida (3x) ou, às vezes, só voltar a sentir: o
      // golpe grande, que leva ~0,8 s para cair, sai no que vier primeiro.
      // Já cozido abaixo dos 50%, não há imunidade: direto.
      if (T.open || bo.maxHp > T.ref * 1.5 || bo.hp < bo.maxHp * 0.495) {
        T.phase = 'final';
        T.finalAt = now;
        say('hora do golpe');
        cast(T.skills.big);
        return;
      }
      if (now - T.burstAt > 9000) { T.phase = 'normal'; T.why = 'sem_estouro'; return; }
      if (every2('golpe', 110)) {
        if (bo.hp / bo.maxHp > 0.52) { if (!cast(T.skills.small[0])) cast(T.skills.small[1]); }
        else cast(T.skills.gate);
      }
      return;
    }
    if (T.phase === 'final') {
      aim(bo.x, bo.y - 60);
      if (hud !== 'semi' && now - T.finalAt > 120) setMode('semi');
      if (now - T.finalAt > 15000) { T.phase = 'normal'; T.why = 'sobrou_vida'; return; }
      if (every2('golpe', 90)) {
        for (const s of [T.skills.big, T.skills.gate, ...T.skills.small]) if (cast(s)) break;
      }
      return;
    }
    // A luta comum: ele bate sozinho (SEMI) e o keeper desvia. Ainda sem as peças, tenta de novo.
    if (T.bare && now - T.dressAt > 8000) { T.dressTries = 0; T.phase = 'vestir'; return; }
    if (hud !== 'semi') setMode('semi');
    dodge(me, bo, mo);
  };
  const last = {};
  const every2 = (name, ms) => {
    const now = performance.now();
    if (now - (last[name] || -1e9) < ms) return false;
    last[name] = now;
    return true;
  };
  T.iv = setInterval(() => {
    try { tick(); } catch (e) { T.err = String(e && e.stack || e).slice(0, 300); }
  }, 30);
  return {ok: true, why: 'posto'};
}"""

WATCH_JS = r"""() => {
  const T = window.__lvlThrone;
  if (!T) return {ok: false, why: 'sem_gancho'};
  T.beat = Date.now();
  const b = T.boss || {};
  return {ok: true, phase: T.phase, why: T.why || '', err: T.err || '', hp: Number(b.hp || 0),
    max: Number(b.max || 0), bare: !!T.bare, mecs: T.mecs, stats: T.stats, log: T.log.slice(-60)};
}"""

STOP_JS = r"""() => {
  const T = window.__lvlThrone;
  if (T) { T.beat = 0; if (T.stop) T.stop(); if (T.iv) clearInterval(T.iv); T.iv = 0; T.v = 0; }
  return {ok: true};
}"""

# A bolsa. O detalhe da peça clicada diz o nome com o refino ("Coroa da Ruína +11"), a raridade e,
# nas de combate, o Poder; é por eles que a peça é conferida na volta.
_GEAR = r"""
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\s+/g, ' ').trim();
  const panel = () => document.querySelector('.slWin.slPanel-inventory');
  const open = async () => {
    if (!panel()) {
      for (const t of ['keydown', 'keyup']) {
        window.dispatchEvent(new KeyboardEvent(t, {key: 'i', code: 'KeyI', bubbles: true}));
      }
    }
    const doll = () => panel() && panel().querySelector('.slInvEq');
    for (let i = 0; i < 40 && !doll(); i += 1) await sl(100);
    if (!panel()) return false;
    const seg = [...panel().querySelectorAll('.slInvHxSegBtn')]
      .find((b) => /^Equipamento$/i.test(text(b)));
    if (seg && !seg.classList.contains('on')) { seg.click(); await sl(400); }
    return !!panel().querySelector('.slInvEq');
  };
  const close = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  // "+11 CAPACETE 5.306": o lugar da peça e o Poder dela.
  const slots = () => [...panel().querySelectorAll('.slInvEq')].map((e) => {
    const s = e.querySelector('.slSlot');
    const label = (text(e).match(/[A-ZÀ-Ý]{4,}/) || [''])[0];
    return {s, label, full: !!s && s.classList.contains('slSlotFull')};
  }).filter((x) => x.s && x.label);
  const at = (label) => slots().find((x) => x.label === label);
  const detail = () => panel() && panel().querySelector('.slInvDetail');
  const read = () => {
    const d = detail();
    const raw = ((d && d.innerText) || '').replace(/\u00a0/g, ' ');
    const lines = raw.split('\n').map((x) => x.trim()).filter(Boolean);
    const power = raw.replace(/\s+/g, ' ').match(/PODER ([\d.]+)/i);
    return {name: lines[0] || '', rank: lines[1] || '', power: power ? power[1] : '',
      worn: /Equipada pelo ca[çc]ador/i.test(raw), raw};
  };
  // Clica e espera o detalhe ser o da peça (o anterior fica na tela por um instante).
  const pick = async (get) => {
    const old = detail() && [...detail().querySelectorAll('button')].find((b) => text(b) === '✕');
    if (old) { old.click(); await sl(80); }
    const el = get();
    if (!el) return null;
    el.click();
    for (let i = 0; i < 25; i += 1) {
      await sl(60);
      const r = read();
      if (r.name && !/^Nenhum item/i.test(r.name)) return r;
    }
    return null;
  };
  const act = (re) => detail() && [...detail().querySelectorAll('button')].filter(vis)
    .find((b) => re.test(text(b)) && !b.disabled);
  const wait = async (cond, ms) => {
    for (let t = 0; t < ms; t += 60) { if (cond()) return true; await sl(60); }
    return !!cond();
  };
"""

GEAR_READ_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const pieces = [];
  for (const {label, full} of slots()) {
    if (!full) continue;
    const r = await pick(() => (at(label) || {}).s);
    if (!r || !r.worn) { close(); return {ok: false, why: 'peca_nao_lida', detail: [label]}; }
    pieces.push({slot: label, name: r.name, rank: r.rank, power: r.power});
  }
  close();
  return {ok: true, pieces};
}"""
)

GEAR_OFF_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  for (const label of slots().filter((x) => x.full).map((x) => x.label)) {
    for (let k = 0; k < 2 && (at(label) || {}).full; k += 1) {
      const r = await pick(() => (at(label) || {}).s);
      const b = r && r.worn && act(/^Desequipar$/i);
      if (!b) continue;
      b.click();
      await wait(() => !(at(label) || {}).full, 2500);
    }
  }
  const left = slots().filter((x) => x.full).map((x) => x.label);
  close();
  return {ok: !left.length, why: left.length ? 'sobrou_peca' : '', detail: left};
}"""
)

# "Equipar melhores" veste as de combate de uma vez (0,1 s); os acessórios da Mineração ficam de
# fora dele. Cada peça é conferida depois, uma a uma (`GEAR_PIECE_JS`).
GEAR_BEST_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const best = panel().querySelector('.slInvBestBtn');
  if (!best) { close(); return {ok: false, why: 'sem_equipar_melhores'}; }
  const worn = slots().filter((x) => x.full).length;
  best.click();
  const yes = () => [...document.querySelectorAll('.slModal button')]
    .filter((b) => vis(b) && !b.disabled).find((b) => /^Equipar melhores$/i.test(text(b)));
  const ok = await wait(yes, 2500);
  if (ok) {
    yes().click();
    await wait(() => slots().filter((x) => x.full).length > worn, 4000);
    await sl(300);
  } else {
    const no = [...document.querySelectorAll('.slModal.slInvBest button')].filter(vis)
      .find((b) => /^Cancelar$/i.test(text(b)));
    if (no) no.click();
  }
  close();
  return ok ? {ok: true} : {ok: false, why: 'sem_pergunta_melhores'};
}"""
)

GEAR_PIECE_JS = (
    "async ({piece}) => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const p = piece;
  const same = (r) => !!r && r.name === p.name && r.rank === p.rank;
  const worn = async () => !!(at(p.slot) || {}).full
    && same(await pick(() => (at(p.slot) || {}).s));
  if (await worn()) { close(); return {ok: true, why: 'ja_estava'}; }
  const search = async (q) => {
    const i = panel() && panel().querySelector('.slInvSearch');
    if (!i) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, q);
    i.dispatchEvent(new Event('input', {bubbles: true}));
    await sl(450);
  };
  await search(p.name.replace(/\s*\+\d+$/, ''));
  const cells = () => [...panel().querySelectorAll('.slInvCell.slSlotFull')];
  // Com duas peças iguais na bolsa, a de mesmo Poder.
  const found = [];
  for (let i = 0; i < Math.min(cells().length, 24); i += 1) {
    const r = await pick(() => cells()[i]);
    if (same(r) && !r.worn) found.push({i, power: r.power});
    if (same(r) && !r.worn && r.power === p.power) break;
  }
  const hit = found.find((f) => f.power === p.power) || found[0];
  let why = hit ? 'peca_nao_vestiu' : 'peca_sumiu';
  if (hit) {
    const r = await pick(() => cells()[hit.i]);
    // Nunca o "Equipar e transferir": ele destrói a peça de onde sai o refino.
    const b = same(r) && (act(/^Equipar normalmente$/i) || act(/^Equipar$/i));
    if (b) {
      b.click();
      await sl(700);
      if (await worn()) why = '';
    }
  }
  await search('');
  close();
  return {ok: !why, why, detail: [p.name]};
}"""
)

SLOT_JS = (
    "async ({kind, want}) => {"
    + _HELP
    + r"""
  const K = kind === 'talents'
    ? {panel: '.slWin.slPanel-talents', slot: 'button.slTalSlot', key: 'k', code: 'KeyK'}
    : {panel: '.slWin.slPanel-character', slot: 'button.slCharSlot', key: 'c', code: 'KeyC'};
  const panel = () => document.querySelector(K.panel);
  const close = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  if (!panel()) {
    for (const t of ['keydown', 'keyup']) {
      window.dispatchEvent(new KeyboardEvent(t, {key: K.key, code: K.code, bubbles: true}));
    }
  }
  for (let i = 0; i < 40 && !(panel() && panel().querySelector(K.slot)); i += 1) await sl(100);
  if (!panel()) return {ok: false, why: 'sem_painel'};
  // "ÁRVORE 1", "STATUS 2": pelo número escrito no botão; os slots de Dungeon, Coliseu e Mina não.
  const slot = () => [...panel().querySelectorAll(K.slot)]
    .find((b) => new RegExp('(ÁRVORE|STATUS) ' + want + '(?!\\d)', 'i').test(text(b)));
  const on = () => !!slot() && slot().getAttribute('aria-pressed') === 'true';
  if (!slot()) { close(); return {ok: false, why: 'sem_slot'}; }
  if (on()) { close(); return {ok: true, why: 'ja_estava'}; }
  // Um slot vazio deixaria o herói sem talento (ou sem atributo) nenhum.
  const points = text(slot()).match(/([\d.]+) (pontos|investidos)/i);
  if (!points || points[1] === '0') {
    close();
    return {ok: false, why: 'slot_vazio', detail: [text(slot()).slice(0, 60)]};
  }
  const old = new Set(document.querySelectorAll('.slToast-error'));
  slot().click();
  for (let i = 0; i < 30 && !on(); i += 1) await sl(100);
  const said = [...document.querySelectorAll('.slToast-error')].find((t) => !old.has(t));
  const ok = on();
  close();
  return ok ? {ok: true, why: 'trocou'}
    : {ok: false, why: 'slot_nao_trocou', detail: said ? [text(said).slice(0, 120)] : []};
}"""
)


@dataclass(frozen=True, slots=True)
class Piece:
    """Uma peça do herói: o lugar do corpo, o nome com o refino, a raridade e o Poder ("" nos
    acessórios da Mineração)."""

    slot: str
    name: str
    rank: str = ""
    power: str = ""


@dataclass(frozen=True, slots=True)
class BossCard:
    text: str
    done: bool = False  # "Vencido hoje": o prêmio do dia já foi
    dark: bool = False  # ainda não chegou


@dataclass(frozen=True, slots=True)
class ThroneState:
    in_throne: bool = False
    afk: bool = False
    ended: bool = False
    won: bool = False
    text: str = ""
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FightView:
    ok: bool
    phase: str = ""
    why: str = ""
    err: str = ""
    hp: int = 0
    max_hp: int = 0
    bare: bool = False
    mecs: tuple[dict[str, Any], ...] = ()
    stats: dict[str, int] = field(default_factory=dict)
    log: tuple[str, ...] = ()


def read_piece(raw: object) -> Piece | None:
    if not isinstance(raw, Mapping) or not raw.get("slot") or not raw.get("name"):
        return None
    return Piece(str(raw["slot"]), str(raw["name"]), str(raw.get("rank") or ""),
                 str(raw.get("power") or ""))  # fmt: skip


def can_trick(skills: Sequence[str]) -> bool:
    """O herói tem os golpes do truque (os do Arqueiro)."""
    need = [SKILLS["buff"], *SKILLS["small"], SKILLS["gate"], SKILLS["big"]]
    return all(name in skills for name in need)


class ThroneUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def state(self) -> ThroneState:
        raw = await self._page.evaluate(STATE_JS)
        if not isinstance(raw, dict):
            return ThroneState()
        return ThroneState(bool(raw.get("inThrone")), bool(raw.get("afk")), bool(raw.get("ended")),
                           bool(raw.get("won")), str(raw.get("text") or ""),
                           tuple(str(s) for s in raw.get("skills") or ()))  # fmt: skip

    async def read_panel(self) -> tuple[Result, list[BossCard], str]:
        raw = await self._page.evaluate(READ_PANEL_JS)
        result = _result(raw)
        cards: list[BossCard] = []
        if result.ok and isinstance(raw, dict):
            for item in raw.get("cards") or []:
                if isinstance(item, dict):
                    cards.append(BossCard(str(item.get("text") or ""), bool(item.get("done")),
                                          bool(item.get("dark"))))  # fmt: skip
        stage = str(raw.get("stage") or "") if isinstance(raw, dict) else ""
        return result, cards, stage

    async def start(self, boss: str) -> Result:
        return _result(await self._page.evaluate(START_JS, {"boss": boss}))

    async def brain(self, plan: str) -> Result:
        return _result(await self._page.evaluate(BRAIN_JS, {"plan": plan, "skills": SKILLS}))

    async def watch(self) -> FightView:
        raw = await self._page.evaluate(WATCH_JS)
        if not isinstance(raw, dict) or not raw.get("ok"):
            return FightView(False)
        mecs = tuple(m for m in raw.get("mecs") or [] if isinstance(m, dict))
        found = raw.get("stats")
        stats: dict[str, Any] = found if isinstance(found, dict) else {}
        return FightView(True, str(raw.get("phase") or ""), str(raw.get("why") or ""),
                         str(raw.get("err") or ""), int(raw.get("hp") or 0),
                         int(raw.get("max") or 0), bool(raw.get("bare")), mecs,
                         {str(k): int(v) for k, v in stats.items() if isinstance(v, int | float)},
                         tuple(str(x) for x in raw.get("log") or ()))  # fmt: skip

    async def stop(self) -> Result:
        return _result(await self._page.evaluate(STOP_JS))

    async def clear(self) -> Result:
        """Fecha as janelas que o jogo abriu por cima; `detail` diz quais."""
        return _result(await self._page.evaluate(CLEAR_JS))

    async def close_end(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_END_JS))

    async def read_gear(self) -> tuple[Result, list[Piece]]:
        raw = await self._page.evaluate(GEAR_READ_JS)
        result = _result(raw)
        items = raw.get("pieces") if isinstance(raw, dict) else None
        pieces = [p for item in items or [] if (p := read_piece(item)) is not None]
        return result, pieces

    async def gear_off(self) -> Result:
        return _result(await self._page.evaluate(GEAR_OFF_JS))

    async def gear_best(self) -> Result:
        return _result(await self._page.evaluate(GEAR_BEST_JS))

    async def gear_piece(self, piece: Piece) -> Result:
        arg = {"piece": {"slot": piece.slot, "name": piece.name, "rank": piece.rank,
                         "power": piece.power}}  # fmt: skip
        return _result(await self._page.evaluate(GEAR_PIECE_JS, arg))

    async def slot(self, kind: str, want: int) -> Result:
        """Deixa a árvore de talentos (`SLOT_TALENTS`) ou o Status (`SLOT_STATUS`) `want` ativo."""
        return _result(await self._page.evaluate(SLOT_JS, {"kind": kind, "want": want}))
