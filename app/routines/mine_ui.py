"""A mina pela página: scripts JS de uma execução, como os das masmorras. Aprendido na tela em 08/12
(portal azul, com o dono), para a rotina da mina vermelha (`app.routines.mine`).

O que é DOM e o que não é:
- DOM: `<html>` com `slMine slInMine` dentro da mina (`slMinePve` só no portal azul); a placa
  `.mnPlate` ("Tempo 22:28 | Bag 14/23 | AUTO Ligado") com `button.mnAuto`; o cartão `.mnCard`
  do veio que o herói está minerando ("rubra | 0:21 | restantes | 32 / 50 | 1 | 20%", "a caminho",
  "para voltar", "cheio" = as duas vagas do veio ocupadas).
- O mapa é o Phaser (canvas). Os veios chegam pelo `miningPush` do próprio cliente do jogo
  (`room`: id, kind, x, y, done/loads, respawn_ms, as duas vagas `left`/`right`). O gancho
  (`HOOK_JS`) acha o jogo uma vez e só escuta: nada é enviado ao servidor por fora do jogo.
- O clique num veio é o do próprio jogo (`world.mine.click`, o que o toque no canvas chama): o
  servidor leva o herói até ele, na tela ou não. Clique no chão não anda na mina; as setas (WASD)
  andam, mas presas entre paredes (testado em 08/12, ficou de fora).

Regras do jogo vistas em 08/12 (portal azul):
- Cada veio colorido (rubra, lunar, âmbar) tem 2 cargas de ~60 s (50 pedrinhas + 20% de chance da
  pedra) e volta em ~300 s depois da última. O AUTO ligado encadeia a 2ª carga no mesmo veio e
  depois vai para o veio mais perto (quase sempre cristal). Desligar o AUTO no meio da carga não
  a interrompe: só não encadeia a próxima.
- Vermelho (Praça, PvP): quem cai perde 25% das pedrinhas e metade das raras e fica caído até
  clicar em "Renascer" (o bilhete corre); 60 s protegido depois; quem pega rara fica MARCADO (não
  sai nem troca de sala). A bag da praça só é guardada na saída.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from playwright.async_api import Error as PlaywrightError

from app.market.ui import BENIGN_MODALS, Page
from app.routines.dungeon_ui import Result, _result

logger = logging.getLogger(__name__)

# Dono, 17/12: o dourado "custa 10 diamante". Preço maior no botão do jogo: não compra.
GOLD_PRICE_MAX = 10
# O Entrar num portal com bilhete em uso (a conexão caiu no meio dele): o mesmo bilhete, sem gastar
# outro. E o que ele responde quando o bilhete em uso é o do outro portal.
RESUMED = "retomado"
HELD_ELSEWHERE = "bilhete_no_outro_portal"
NO_HELD = "sem_bilhete_em_uso"
# Poção de vida na Praça (dono, 18/12: "no portal vermelho, tu precisa usar pot de vida quando
# estivermos com vida baixa. baixou 70% da vida, pode potar"): com a vida do herói nesta fração ou
# menos, a poção de vida da barra rápida (a "Poção Grande" do Z, 299 na conta), uma a cada 1,5 s.
POT_BELOW = 0.70

# Acha o jogo (o SceneManager do Phaser chama `processQueue` a cada quadro: um desvio de 1 quadro
# guarda o `game` e sai) e assina o `miningPush` do cliente do jogo. Fica em `window.__lvlMine`:
# os veios e as bolsas no chão (deltas do `room`, `full` = retrato inteiro), a última queda
# (`down`), o resumo do fim e as raras de cada carga (`blow`). Idempotente.
#
# Os mini-jogos do veio (18/12, dono: "uma bola aparece se fechando, se conseguir clicar ali a
# tempo, um bônus vai se acumulando" e "as vezes começa um mini-game mais rápido, começando de uma
# bola enumerada 1, 2, 3, 4, podendo ir até 7"), vistos no cliente e ao vivo: a bolinha é o
# `world.mine.crack` ({id, vein, dx, dy, until, ms: 920}, posição em `crackAt(agora)`); a sequência
# é o `world.mine.rachar` ({id, vein, pts: [{dx, dy, at, ms: 700, done, sent}]}, posição veio + d *
# 1,85). O jogo confere o toque em `strikeCrack(x, y)` (o mesmo do clique no canvas) e responde
# `strike` ({perfect, combo, bonus, burst; comboMax 8}) e `rachar` ({hits, over, broke, ore}). Um
# laço na página (a cada 20 ms, dentro da mina e com o passo rodando) toca a bolinha a 60% do tempo
# dela e cada bola da sequência a 45% da dela, no centro (ao vivo: todas `perfect`; a sequência de 4
# quebrou a pedra com +3 pedras). `M.games` conta os toques e o que o jogo devolveu, por bilhete. Um
# defeito do cliente, visto ao vivo em 18/12: com um quadro atrasado, alguma bola da sequência não
# chega a ser desenhada e `racharNums` (os números na tela) fica com buraco; o `endRachar` do jogo
# quebra nele (`destroy` de undefined) antes de se limpar, e toda sequência nova morre no `onRachar`
# (que chama o `endRachar` antes de guardar a nova): a página fica sem o 2º mini-jogo até recarregar
# (horas de keeper). Fora de sequência, o laço tira os buracos (`fixed`).
HOOK_JS = """async ({reset, potBelow}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const M = (window.__lvlMine = window.__lvlMine || {veins: new Map(), bags: new Map(), rares: {},
    loads: 0, downs: 0, summary: null, down: null, pushes: 0});
  // A página vive dias: as contas são da viagem ("trip") e a bag, de cada bilhete ("ticket").
  if (reset === 'trip') { M.rares = {}; M.loads = 0; M.downs = 0; }
  if (reset === 'trip' || reset === 'ticket' || !M.games) {
    M.games = {crack: 0, rachar: 0, perfect: 0, bursts: 0, broke: 0, ore: 0};
  }
  if (reset === 'trip' || reset === 'ticket') { M.bag = []; M.tunnels = null; }
  if (potBelow !== undefined) M.potBelow = potBelow;
  if (!M.game) {
    const url = performance.getEntriesByType('resource').map((e) => e.name)
      .find((n) => /\\/vendor-phaser-[^/]*\\.js/.test(n));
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
    for (let i = 0; i < 20 && !got; i += 1) await sl(100);
    proto.processQueue = orig;
    if (!got || !got.game) return {ok: false, why: 'sem_quadro'};
    M.game = got.game;
  }
  const world = M.game.scene.getScene('world');
  if (!world) return {ok: false, why: 'sem_cena'};
  const net = (world.mineFocus && world.mineFocus.d && world.mineFocus.d.net) || null;
  if (!net || typeof net.onPush !== 'function') return {ok: false, why: 'sem_net'};
  // A página dura mais que o keeper: um keeper novo troca o ouvinte e o laço de um antigo (`V`;
  // sobe a cada mudança no laço: 3 = a poção de vida de 18/12).
  const V = 3;
  if (M.net !== net || M.hookV !== V) {
    if (M.off) { try { M.off(); } catch (e) { /* cliente antigo */ } }
    M.net = net;
    M.hookV = V;
    M.off = net.onPush('miningPush', (e) => {
      try {
        const t = e.event;
        M.pushes += 1;
        if (t.case === 'room') {
          const v = t.value;
          const now = performance.now();
          if (v.full) { M.veins = new Map(); M.bags = new Map(); }
          for (const x of v.veins) {
            if (x.gone) M.veins.delete(x.id);
            else M.veins.set(x.id, {vein: x, at: now});
          }
          for (const b of v.bags) { if (b.gone) M.bags.delete(b.id); else M.bags.set(b.id, b); }
          M.pvp = !!v.pvp;
          M.roomAt = now;
        } else if (t.case === 'blow') {
          const v = t.value;
          if (v.bag && v.bag.length) M.bag = v.bag.map((x) => ({itemId: x.itemId, qty: x.qty}));
          if (v.done) M.loads += 1;
          if (v.rareId && v.rares) M.rares[v.rareId] = (M.rares[v.rareId] || 0) + Number(v.rares);
        } else if (t.case === 'down') {
          M.downs += 1;
          M.down = {at: Date.now()};
        } else if (t.case === 'summary') {
          M.summary = {at: Date.now()};
        } else if (t.case === 'strike') {
          if (t.value.perfect) M.games.perfect += 1;
          if (t.value.burst) M.games.bursts += 1;
        } else if (t.case === 'rachar' && t.value.over && t.value.broke) {
          M.games.broke += 1;
          M.games.ore += Number(t.value.ore || 0);
        }
      } catch (err) { M.err = String(err); }
    });
  }
  // Gancho posto com o herói já dentro (keeper reiniciado no meio): o `room` só traz o que mudou.
  // O retrato inteiro é o Map que o próprio jogo remonta a cada `room` (new Map(anterior) chama o
  // `set` de cada veio): um desvio do `Map.prototype.set` por até 10 s copia os que faltam (13/12:
  // em 4 s nem sempre vinha um `room`).
  if (document.documentElement.classList.contains('slInMine') && M.veins.size < 3) {
    const orig = Map.prototype.set;
    let full = null;
    Map.prototype.set = function (k, v) {
      try {
        if (v && v.vein && /MineVein/.test(String(v.vein.$typeName || ''))) full = this;
      } catch (e) { /* nada */ }
      return orig.call(this, k, v);
    };
    try {
      for (let i = 0; i < 100 && !full; i += 1) await sl(100);
    } finally {
      Map.prototype.set = orig;
    }
    if (full && full !== M.veins) {
      full.forEach((e, id) => { if (!M.veins.has(id)) M.veins.set(id, {vein: e.vein, at: e.at}); });
    }
  }
  // Os túneis do mapa (portais em par), lidos uma vez do desenho do próprio jogo: a camada escura
  // da mina recebe {tunnels, traps, lava} a cada quadro (18/12: 6 portais, 10 buracos e 3 poças de
  // lava no vermelho). O passo conta com eles no custo da caminhada.
  const dark = world.mine && world.mine.dark;
  if (document.documentElement.classList.contains('slInMine') && !M.tunnels && dark
      && typeof dark.update === 'function') {
    const mine = Object.prototype.hasOwnProperty.call(dark, 'update');
    const orig = dark.update;
    let got = null;
    dark.update = function (...a) { if (!got) got = a[3]; return orig.apply(this, a); };
    try {
      for (let i = 0; i < 20 && !got; i += 1) await sl(100);
    } finally {
      if (mine) dark.update = orig; else delete dark.update;
    }
    if (got && Array.isArray(got.tunnels)) {
      M.tunnels = got.tunnels.map((t) => ({x: t.x, y: t.y, index: t.index, pair: t.pair}));
    }
  }
  if (M.strikeV !== V) {
    if (M.strikeIv) clearInterval(M.strikeIv);
    M.strikeV = V;
    const struck = new Set();
    M.strikeIv = setInterval(() => {
      try {
        if (!document.documentElement.classList.contains('slInMine') || !M.game) return;
        // Só com a rotina jogando (o passo roda a cada ~1 s): o dono minerando na mão nesta página
        // joga os mini-jogos dele.
        if (!M.stepAt || Date.now() - M.stepAt > 5000) return;
        // Vida baixa na Praça: a poção de vida da barra rápida (`.slHudQuickBtn` com aria-label
        // "Poção ...", fora a de mana e a de sombra), no máximo uma a cada 1,5 s.
        const w = M.game.scene.getScene('world');
        const hero = w && (w.entities.entries.get(w.entities.own) || {}).actor;
        if (M.potBelow && !document.documentElement.classList.contains('slMinePve') && hero
            && !hero.dead && hero.maxHp > 0 && hero.hp / hero.maxHp <= M.potBelow
            && Date.now() - (M.lastPot || 0) > 1500) {
          M.lastPot = Date.now();
          const pot = [...document.querySelectorAll('.slHudQuickBtn')].find((b) => {
            const name = b.getAttribute('aria-label') || '';
            return /^Poção\\b/i.test(name) && !/Mana|Sombra/i.test(name)
              && !b.classList.contains('slHudQuickBlocked')
              && b.getAttribute('aria-disabled') !== 'true';
          });
          if (pot) { pot.click(); M.games.pots = (M.games.pots || 0) + 1; }
          else M.games.nopot = (M.games.nopot || 0) + 1;
        }
        const mine = w && w.mine;
        if (!mine || typeof mine.strikeCrack !== 'function') return;
        const now = performance.now();
        const r = mine.rachar;
        const nums = mine.racharNums;
        if (!r && Array.isArray(nums) && nums.filter((x) => x).length !== nums.length) {
          mine.racharNums = nums.filter((x) => x);
          M.games.fixed = (M.games.fixed || 0) + 1;
        }
        if (r) {
          const e = M.veins.get(r.vein);
          if (!e) return;
          for (const p of r.pts) {
            if (p.done || p.sent || now > p.at + p.ms + 100) continue;
            if (now < p.at + p.ms * 0.45) break;
            const x = e.vein.x + p.dx * M.ia;
            if (mine.strikeCrack(x, e.vein.y + p.dy * M.ia)) M.games.rachar += 1;
            break;
          }
          return;
        }
        const c = mine.crack;
        if (!c || struck.has(c.id) || now < c.until - c.ms * 0.4) return;
        const at = mine.crackAt(now);
        struck.add(c.id);
        if (struck.size > 300) struck.clear();
        if (!at) return;
        // A escala do veio (1,85 em 18/12) sai da própria bolinha: a sequência usa a mesma.
        const e = M.veins.get(c.vein);
        if (e && Math.abs(c.dx) > 5) M.ia = (at.x - e.vein.x) / c.dx;
        if (mine.strikeCrack(at.x, at.y)) M.games.crack += 1;
      } catch (err) { M.strikeErr = String(err); }
    }, 20);
  }
  M.ia = M.ia || 1.85;
  return {ok: true, veins: M.veins.size};
}"""

# O que a rotina precisa ver a cada passo, só DOM (o gancho não é necessário).
STATE_JS = """({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const cls = document.documentElement.classList;
  const benignRe = new RegExp(benign);
  const plate = document.querySelector('.mnPlate');
  const card = document.querySelector('.mnCard');
  const rise = [...document.querySelectorAll('.mnDown')].find(vis)
    || [...document.querySelectorAll('button')].filter(vis)
      .find((b) => /^Renascer$/i.test((b.innerText || '').trim()));
  return {
    inMine: cls.contains('slInMine'),
    pvp: cls.contains('slInMine') && !cls.contains('slMinePve'),
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText)),
    modals: [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && !benignRe.test(m.innerText))
      .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' ')),
    plate: plate && vis(plate) ? plate.innerText.replace(/\\n+/g, ' | ') : '',
    card: card && vis(card) ? card.innerText.replace(/\\n+/g, ' | ') : '',
    down: !!rise,
  };
}"""

# Um passo do ciclo dentro da mina (chamado ~1 vez por segundo), sem o AUTO do jogo (dono, 18/12:
# "não quero mais que utilizemos o auto e a prioridade da mineração, a que o jogo oferece ... ela
# acaba abandonando o veio na metade, pra priorizar outra coisa, mas a pedra rara só dropa no fim do
# veio"): o AUTO fica sempre desligado e o herói só anda por clique nosso. Uma carga começada num
# veio colorido nunca é largada (a rara cai no fim da carga), nem o veio colorido começado (o jogo
# segue sozinho na carga seguinte); a de cristal larga na hora, quando um colorido fica pronto. O
# alvo é o colorido pronto da lista (`focus`, a rara mais alta da prioridade do painel, e `fill`, as
# outras acima do cristal, onde estiverem; `near`, as abaixo dele, só a uma tela do herói) com o
# menor custo: a caminhada (reta ou por um túnel) mais 20 s por posição na prioridade (dono, 18/12:
# "estava do lado de uma pedra lunar, ela ta com prioridade 2, e o boneco não pega ... ficamos
# passeando por minutos"). Andando para um, só troca por outro 10 s melhor. Sem nenhum pronto,
# minera o cristal (ou o veio rico) mais perto do que volta primeiro (`crystal` falso: parado). Sem
# nada da lista na sala: o cristal mais perto. `slack` não é mais usado (era a folga do plano de
# 08/12).
# `speed` em unidades do mundo por segundo (~150 andando, medido em 08/12).
#
# O clique no veio é o do próprio jogo (`world.mine.click(x, y)`, o mesmo que o toque no canvas
# chama depois de converter o ponto): o servidor leva o herói até o veio por onde der, com o veio na
# tela ou não. Com o navegador a 100% a câmera mostra só ~1.400 x 850 do mundo (08/12: o caminho
# por veios visíveis e setas ficava preso entre paredes); e o toque no canvas em cima de um rival,
# na Praça, miraria nele.
STEP_JS = """async ({focus, load, speed, slack, fill, crystal, near: nearby, boss}) => {
  const M = window.__lvlMine;
  if (!M || !M.game) return {ok: false, why: 'sem_gancho'};
  const cls = document.documentElement.classList;
  if (!cls.contains('slInMine')) return {ok: true, inMine: false};
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const S = (M.step = M.step || {tgt: null, lastTap: 0, lastColored: 0, log: []});
  M.stepAt = Date.now();
  M.bossOn = !!boss;
  const say = (m) => { S.log.push(m); if (S.log.length > 30) S.log.shift(); };
  const world = M.game.scene.getScene('world');
  if (!world || !world.mine || typeof world.mine.click !== 'function' || !window.__lvlPerf) {
    return {ok: false, why: 'sem_mina'};
  }
  const own = window.__lvlPerf.inspect().own;
  if (!own) return {ok: false, why: 'sem_heroi'};
  const autoBtn = document.querySelector('button.mnAuto');
  const autoOn = () => !!autoBtn && (autoBtn.getAttribute('aria-pressed') === 'true'
    || (!autoBtn.classList.contains('off') && !/Desligado/.test(autoBtn.innerText)));
  if (autoOn()) {
    autoBtn.click();
    say('AUTO desligado');
  }
  const cardEl = document.querySelector('.mnCard');
  const cardText = cardEl && vis(cardEl) ? cardEl.innerText.replace(/\\n+/g, ' ') : '';
  const mm = cardText.match(/(\\d+):(\\d\\d)/);
  const card = {
    kind: /rubr/i.test(cardText) ? 'rubra' : /lunar/i.test(cardText) ? 'lunar'
      : /âmbar|ambar/i.test(cardText) ? 'ambar' : /rico/i.test(cardText) ? 'rico'
        : /cristal/i.test(cardText) ? 'cristal' : (cardText.split(' ')[0] || ''),
    state: /restantes/.test(cardText) ? 'mine' : /a caminho/.test(cardText) ? 'walk'
      : /para voltar/.test(cardText) ? 'back' : /cheio/.test(cardText) ? 'full'
        : (cardText ? '?' : ''),
    rem: mm ? Number(mm[1]) * 60 + Number(mm[2]) : 0,
  };
  const plain = (k) => k === 'cristal' || k === 'rico';
  // A carga colorida medida no próprio cartão (18/12: ~45 s com a Picareta Nobre; muda com a
  // picareta): o tempo que ele mostra no começo da carga.
  const hm = cardText.match(/restantes\\s*(\\d+)\\s*\\/\\s*(\\d+)/);
  if (card.state === 'mine' && hm && Number(hm[1]) <= 3 && card.rem > 5 && !plain(card.kind)
      && !/grande/i.test(cardText)) {
    S.loadS = card.rem + 1;
  }
  const colored = S.loadS || load;
  // As vagas do veio (`left`/`right`: {entity, total, coming, ...}). A do próprio herói não
  // conta (18/12: com ela, o veio em que ele minerava parecia ocupado na troca de carga e o passo
  // o tirava de lá com o veio pela metade).
  const E = world.entities;
  const seat = (x) => (x && !x.coming && x.total > 0 && x.entity !== E.own ? 1 : 0);
  const sits = (x) => !!x && !x.coming && x.entity === E.own;
  const base = (k) => String(k || '').replace(/-grande$/, '');
  const now = performance.now();
  const veins = [];
  M.veins.forEach((e) => {
    const v = e.vein;
    const left = v.respawnMs ? Math.max(0, (Number(v.respawnMs) - (now - e.at)) / 1000) : 0;
    const seats = seat(v.left) + seat(v.right);
    const free = /-grande$/.test(v.kind) && seats ? 0 : v.loads - v.done - seats;
    veins.push({id: v.id, kind: base(v.kind), big: /-grande$/.test(v.kind), x: v.x, y: v.y, left,
      free: Math.max(0, free), rest: Math.max(0, v.loads - v.done), gone: !!v.gone,
      ready: !v.gone && free > 0 && left <= 0, crowd: (v.crowd || []).length,
      seated: sits(v.left) || sits(v.right)});
  });
  if (!veins.length) return {ok: true, inMine: true, phase: 'esperando os veios', card: cardText};
  const ownKind = ((E.entries.get(E.own) || {}).actor || {}).kind;
  const rivals = [];
  for (const [id, e] of E.entries) {
    const a = e.actor;
    if (id !== E.own && a && a.kind === ownKind && a.alive !== false) rivals.push(a);
  }
  const bossCard = [...document.querySelectorAll('.mnBoss')].find(vis);
  const bossAt = bossCard && /ACORDAD/i.test(bossCard.innerText) && world.mine.bossMove;
  const nearBoss = (v) => !!bossAt && Math.hypot(bossAt.x - v.x, bossAt.y - v.y) < 500;
  const crowded = (v) => nearBoss(v)
    || rivals.some((a) => Math.hypot(a.x - v.x, a.y - (v.y - 30)) < 110);
  const click = (v) => {
    S.lastTap = Date.now();
    S.tgt = v.id;
    // Saiu do veio começado (no fim dele, ou com a última carga na vaga de um rival): ele não
    // chama mais o herói de volta.
    if (S.vein !== v.id) S.vein = null;
    return world.mine.click(v.x, v.y - 30) !== false;
  };
  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  // A caminhada: reta, ou por um túnel do mapa (os portais em par, ~2 s na passagem; 18/12 o
  // herói foi de um lado da Praça ao outro por um deles).
  const ways = M.tunnels || [];
  const secs = (a, b) => {
    let d = dist(a, b);
    for (const t of ways) {
      const o = ways.find((x) => x.index === t.pair);
      if (o) d = Math.min(d, dist(a, t) + 300 + dist(o, b));
    }
    return d * 1.2 / speed;
  };
  const loadOf = (v) => (v.big ? colored * 1.6 : colored);
  const when = (v) => Math.max(v.free > 0 ? v.left : (v.left > 0 ? v.left : loadOf(v) + 15),
    secs(own, v));
  const bag = {};
  for (const st of M.bag || []) bag[st.itemId] = (bag[st.itemId] || 0) + Number(st.qty || 0);
  const F = M.fight;
  const fight = F ? {on: !!boss, fight: !!F.fight, collecting: !!F.collecting, awake: !!F.awake,
    hp: Number(F.hp || 0), killMs: (F.lastKill || {}).ms || 0, stats: F.stats || {}} : {};
  const out = (phase, extra) => ({ok: true, inMine: true, phase, card: cardText, auto: autoOn(),
    rares: M.rares, loads: M.loads, bag, games: M.games || {}, log: S.log.slice(-6), fight,
    ...(extra || {})});
  // A Fornalha (19/12): com a chave, a luta e os sacos são do laço da página (`BOSS_JS`); o passo
  // não clica em veio nenhum enquanto isso (o clique tiraria o herói da luta).
  if (boss && F && (F.fight || F.collecting)) {
    return out(F.fight ? 'Fornalha: lutando' : 'Fornalha: pegando os sacos');
  }
  // Carga começada num colorido: nunca larga (a rara cai no fim da carga).
  if (card.state === 'mine' && !plain(card.kind)) {
    S.lastColored = Date.now();
    const v = veins.find((x) => x.seated && x.kind === card.kind)
      || veins.find((x) => x.id === S.tgt && x.kind === card.kind);
    if (v) S.vein = v.id;
    return out('minerando ' + card.kind);
  }
  // A carga acabou agora: o servidor ainda conta o veio (`done`) por um instante.
  if (Date.now() - S.lastColored < 1500) return out('entre cargas');
  const go = (T, why) => {
    if (card.state === 'walk' && card.kind === T.kind && S.tgt === T.id) {
      return out(why + ': a caminho');
    }
    if (card.state === 'mine' && plain(card.kind) && plain(T.kind) && S.tgt === T.id) {
      return out(why);
    }
    if (Date.now() - S.lastTap < 2500) return out(why);
    if (!click(T)) return out(why + ': o jogo não aceitou o clique');
    say('alvo ' + T.kind + ' ' + T.id + ' (' + why + ')');
    return out(why);
  };
  // E o veio colorido começado vai até o fim (dono, 18/12: "a pedra rara só dropa no fim do
  // veio"; ao vivo, os âmbares de uma carga só ficaram pela metade, sem a pedra): na troca de
  // carga o jogo segue sozinho no mesmo veio; parado ali por 6 s, o clique nele. Sai só com o veio
  // no fim, tomado por outro ou com o chefe acordado do lado.
  const here = veins.find((v) => v.id === S.vein);
  if (here && !here.gone && here.rest > 0 && here.free > 0 && !nearBoss(here)) {
    const why = 'terminando o veio de ' + here.kind;
    if (Date.now() - S.lastColored < 6000) return out(why);
    return go(here, why);
  }
  const hunt = fill || ['lunar', 'ambar'];
  const close = nearby || [];
  // "Perto" é a tela da Prioridade do AUTO do jogo ("cerca de uma tela": ~1.400 x 850 a 100%).
  const order = [focus, ...hunt, ...close];
  const rank = (k) => (order.indexOf(k) < 0 ? 99 : order.indexOf(k));
  const usable = (v) => v.ready && !v.crowd && !crowded(v);
  // Sem nada colorido a fazer: o cristal (ou o veio rico) mais perto de `at`, ou parado. A carga
  // de cristal larga na hora (18/12, ao vivo: com 12 de 64 golpes, o clique num âmbar tirou o herói
  // do cristal em 0,2 s; e com 39, o da rubra pronta), então toda espera é de cristal.
  const filler = (at, why) => {
    if (crystal === false) return out(why + ': parado');
    if (card.state === 'mine' && plain(card.kind)) return out(why);
    const cs = veins.filter((v) => plain(v.kind) && usable(v))
      .map((v) => ({v, d: dist(v, at) + (v.kind === 'rico' ? -150 : 0)}))
      .sort((a, b) => a.d - b.d);
    if (!cs.length) return out(why + ': sem cristal livre');
    if (card.state === 'walk' && plain(card.kind) && cs.some((c) => c.v.id === S.tgt)) {
      return out(why);
    }
    return go(cs[0].v, why);
  };
  // O alvo (dono, 18/12: "estava do lado de uma pedra lunar, ela ta com prioridade 2, e o boneco
  // não pega ... ficamos passeando por minutos do lado de uma pedra lunar"): o colorido pronto da
  // lista com o menor custo, a caminhada até ele mais `RANK_S` segundos por posição na prioridade.
  // A rubra a poucos passos vem antes do lunar do lado; o lunar do lado, antes da rubra do outro
  // lado do mapa. Veio dividido com um rival (uma vaga livre) também serve: a pedra é por carga.
  const RANK_S = 20;
  const want = (v) => !plain(v.kind) && (v.kind === focus || hunt.includes(v.kind)
    || (close.includes(v.kind) && dist(v, own) < 700));
  const cost = (v) => secs(own, v) + rank(v.kind) * RANK_S;
  const ok = veins.filter((v) => want(v) && usable(v)).sort((a, b) => cost(a) - cost(b));
  // Indo para um, só troca por outro 10 s melhor (andando, os custos mudam a cada passo).
  const cur = ok.find((v) => v.id === S.tgt);
  const best = cur && cost(cur) <= cost(ok[0]) + 10 ? cur : ok[0];
  if (best) return go(best, best.kind + ' pronta');
  // Nenhum pronto: o cristal perto do que volta primeiro (o da prioridade mais alta, no empate).
  const next = veins.filter((v) => want(v) && !v.gone && !nearBoss(v))
    .sort((a, b) => (when(a) + rank(a.kind) * RANK_S) - (when(b) + rank(b.kind) * RANK_S))[0];
  if (!next) return filler(own, focus ? 'sem veio ' + focus + ' na sala' : 'cristal');
  const busy = next.left <= 0;
  const label = next.kind + (busy ? ' ocupada' : ' em ' + Math.round(next.left) + 's');
  if (!busy && next.left <= secs(own, next) + 4) return filler(next, label + ': indo');
  return filler(next, 'esperando ' + label);
}"""

# Painel da Mineração (dock AVENTURA → "Mineração", `.slWin.slPanel-mining`, aba ENTRAR), visto
# na tela em 08/12: os portais são `button.pgC.b`/`button.pgC.r` (radio, `aria-checked`); a seção
# `section.pg` diz o escolhido em `data-gate` (pve = azul, pvp = vermelho); no vermelho, as salas
# da Praça são `button.pgB` (a da faixa do herói tem `.pgYou` "VOCÊ · Nv 449"; as de baixo têm
# `.low` "invadir · 10 min"); os bilhetes são `button.pgTkC.blue/.gold/.red` com a quantidade em
# `.x`; `button.goGate` "Entrar | 400+ · 1h" entra. `portal`: 'red' ou 'blue' (13/12, portal azul
# na mesma viagem). NUNCA uma sala `.low`. O Dourado ("Dourado x2 · 1h · qualquer portal") e a
# compra dele (`.pgTkBuy` "Comprar dourado 💎10", title "Comprar 1", que pede "Comprar o bilhete de
# hoje por 10 diamantes?" [COMPRAR]) só com `gold`/`buy` (17/12, dono: "caso a conta nao tenha
# ticket dourado, fica entendido que precisa comprar"); o Entrar com ele pede "USAR O BILHETE
# DOURADO?" [USAR DOURADO]. Sem `gold`, o Dourado nunca é escolhido. Com bilhete do dia sobrando
# num portal de `commons` (os de chave ligada), nem usa nem compra (dono, 17/12: "enquanto houver
# tickets comuns, o keeper nao consome nem compra dourado"); os dois aparecem na seção, o do
# outro portal desligado. O de chave desligada não conta (dono, 17/12: "as toogles devem ser
# isoladas").
ENTER_JS = """async ({benign, portal, gold, buy, maxPrice, commons, resume, aside}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const red = portal === 'red';
  const name = red ? 'vermelho' : 'azul';
  let bought = 0;
  const fail = (why, detail) => ({ok: false, why, detail: [...(detail || ['', '']),
    String(bought)].slice(-3)});
  const benignRe = new RegExp(benign);
  // O aviso do bilhete guardado (`.mnCut`, ver SUMMARY_JS) não é pergunta da entrada.
  const opened = () => [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !/\\bmnCut\\b/.test(m.className) && !benignRe.test(m.innerText));
  // Janela que já estava aberta não é pergunta da entrada (vaga 3, 31/12 e 01/01: o resumo do
  // bilhete anterior e o "De volta do Coliseu" ficaram na tela; o Entrar entrava, o keeper lia a
  // janela velha como recusa e dava a viagem por acabada com o herói minerando sozinho). As duas
  // que se sabe fechar fecham; a que ficar não conta.
  for (const m of opened()) {
    const c = m.classList;
    const re = c.contains('mnSum') ? /^FECHAR$/i
      : c.contains('lcBackModal') ? /^continuar$/i : null;
    const b = re && [...m.querySelectorAll('button')].find((x) => re.test(text(x)));
    if (b) { b.click(); await sl(400); }
  }
  const stale = new Set(opened());
  const asks = () => opened().filter((m) => !stale.has(m));
  // Uma confirmação que não é a do dourado pedido (invadir, o dourado sem pedir): volta e não
  // entra.
  const refuse = (m) => {
    const back = [...m.querySelectorAll('button')]
      .find((b) => /^(Voltar|Cancelar|N[ãa]o)$/i.test(text(b)));
    if (back) back.click();
    return fail('confirmacao_inesperada', [text(m).slice(0, 120), '']);
  };
  const panel = () => document.querySelector('.slWin.slPanel-mining');
  let w = panel();
  if (!w) {
    const dock = [...document.querySelectorAll('button.slHudDockBtn')]
      .find((b) => b.dataset.cat === 'adventure');
    if (!dock) return {ok: false, why: 'sem_dock'};
    dock.click();
    await sl(600);
    const item = [...document.querySelectorAll('button.slHudDrawerItem')]
      .filter(vis).find((b) => /^Minera[çc][ãa]o/i.test(text(b)));
    if (!item) return {ok: false, why: 'sem_mineracao'};
    item.click();
    for (let i = 0; i < 30 && !(w = panel()); i += 1) await sl(250);
    if (!w) return {ok: false, why: 'sem_painel'};
    await sl(600);
  }
  const tab = [...w.querySelectorAll('.mnTabs button,.mnTabs [role=tab]')]
    .find((b) => /^ENTRAR$/i.test(text(b)));
  if (tab) { tab.click(); await sl(500); }
  let sec = null;
  for (let i = 0; i < 20 && !sec; i += 1) {
    sec = w.querySelector('section.pg');
    if (!sec) await sl(300);
  }
  if (!sec) return {ok: false, why: 'sem_portais'};
  const card = w.querySelector(red ? 'button.pgC.r' : 'button.pgC.b');
  if (!card) return {ok: false, why: 'sem_portal_' + name};
  if (card.getAttribute('aria-checked') !== 'true') card.click();
  const gate = red ? 'pvp' : 'pve';
  for (let i = 0; i < 20; i += 1) {
    await sl(300);
    sec = w.querySelector('section.pg');
    if (sec && sec.dataset.gate === gate) break;
  }
  if (!sec || sec.dataset.gate !== gate) return {ok: false, why: 'portal_nao_trocou'};
  if (red) {
    const own = [...sec.querySelectorAll('button.pgB')].find((b) => b.querySelector('.pgYou'));
    if (!own) return {ok: false, why: 'sem_sala_da_faixa'};
    if (own.classList.contains('low')) {
      return {ok: false, why: 'sala_de_invasor', detail: [text(own)]};
    }
    if (own.getAttribute('aria-pressed') !== 'true') { own.click(); await sl(500); }
  }
  // A compra redesenha a seção (17/12: a `section.pg` velha ficou com "Dourado x1"): lida de novo.
  const secNow = () => w.querySelector('section.pg') || sec;
  // Bilhete em uso neste portal (painel do jogo, 19/12): no lugar dos bilhetes, `.pgKeep` com
  // "Bilhete em uso: {tempo}" e "Sua conexão caiu: volte em até {tempo} ou ele se perde." (ou
  // "Entre de novo para continuar."), e o Entrar ligado. Entrar continua o mesmo bilhete, sem
  // gastar outro (dono, 19/12: "Se ainda existe tempo na mesma mineração. O keeper precisa
  // reentrar. Sem gastar ticket"). Bilhete em uso no outro portal: `.pgAside` ("Bilhete azul
  // guardado: {tempo}").
  const keep = [...w.querySelectorAll('.pgKeep')].find(vis);
  if (keep) {
    const held = text(keep);
    const go = secNow().querySelector('button.goGate');
    // "Praça de novo em {tempo}" (volta à Praça com espera), "Entradas encerradas hoje" (azul).
    if (!go || go.disabled) return fail('entrar_desligado', [text(go), held]);
    if (/invad/i.test(text(go))) return fail('sala_de_invasor', [text(go), held]);
    const label = text(go);
    go.click();
    await sl(2500);
    const ask = asks();
    if (ask.length) return refuse(ask[ask.length - 1]);
    return {ok: true, why: 'retomado', detail: [label, held, String(bought)]};
  }
  const elsewhere = [...w.querySelectorAll('.pgAside')].find(vis);
  if (resume) return fail('sem_bilhete_em_uso', [text(elsewhere), '']);
  if (elsewhere && aside !== false) {
    return fail('bilhete_no_outro_portal',
      [text(elsewhere), elsewhere.classList.contains('r') ? 'red' : 'blue']);
  }
  const count = (b) => parseInt(text(b && b.querySelector('.x')).replace(/\\D/g, ''), 10) || 0;
  const goldTk = () => secNow().querySelector('button.pgTkC.gold');
  const on = (p) => (commons || []).includes(p);
  if (gold) {
    const reds = on('red') ? count(secNow().querySelector('button.pgTkC.red')) : 0;
    const blues = on('blue') ? count(secNow().querySelector('button.pgTkC.blue')) : 0;
    if (reds > 0 || blues > 0) return fail('tem_bilhete_comum', [String(reds), String(blues)]);
  }
  if (gold && count(goldTk()) < 1) {
    // Sem dourado: compra 1 com diamante (17/12), só com o saldo do HUD (`.slMoneyDia`) cobrindo
    // o preço do botão e o preço no teto combinado com o dono.
    if (!buy) return fail('sem_bilhete_dourado');
    const b = sec.querySelector('.pgTkBuy') || w.querySelector('.pgTkBuy');
    if (!b || b.disabled) return fail('sem_compra');
    const price = parseInt(text(b).replace(/\\D/g, ''), 10) || 0;
    const dia = parseInt(text(document.querySelector('.slMoneyDia')).replace(/\\D/g, ''), 10);
    if (!price || Number.isNaN(dia)) return fail('sem_preco', [String(dia), String(price)]);
    if (price > maxPrice) return fail('preco_mudou', [String(dia), String(price)]);
    if (dia < price) return fail('sem_diamante', [String(dia), String(price)]);
    b.click();
    // 17/12, ao vivo: "COMPRAR 1 · Comprar o bilhete de hoje por 10 diamantes? Ele é vinculado."
    // [Cancelar] [COMPRAR]; comprado, o saldo do HUD cai e o Dourado sobe na hora.
    for (let i = 0; i < 25 && count(goldTk()) < 1; i += 1) {
      await sl(300);
      if (bought) continue;
      const ask = [...document.querySelectorAll('.slModal')]
        .filter((m) => vis(m) && /compr/i.test(m.innerText) && /diamante/i.test(m.innerText));
      if (!ask.length) continue;
      const m = ask[ask.length - 1];
      const btn = (re) => [...m.querySelectorAll('button')].find((x) => re.test(text(x)));
      const pm = text(m).match(/por (\\d+) diamante/i);
      if (!pm || Number(pm[1]) > maxPrice) {
        const c = btn(/^(Cancelar|Voltar)$/i);
        if (c) c.click();
        return fail('preco_mudou', [String(dia), pm ? pm[1] : '?']);
      }
      const ok = btn(/^COMPRAR$/i);
      if (!ok) return fail('compra_sem_botao', [text(m).slice(0, 120), String(price)]);
      ok.click();
      bought = Number(pm[1]);
    }
    if (count(goldTk()) < 1) return fail('compra_falhou', [String(dia), String(price)]);
    sec = secNow();
  }
  const tk = gold ? goldTk() : sec.querySelector(red ? 'button.pgTkC.red' : 'button.pgTkC.blue');
  if (!tk || tk.disabled || count(tk) < 1) {
    return fail(gold ? 'sem_bilhete_dourado' : 'sem_bilhete_' + name);
  }
  if (tk.getAttribute('aria-pressed') !== 'true') { tk.click(); await sl(500); }
  const other = [...secNow().querySelectorAll('button.pgTkC')]
    .some((b) => b !== tk && b.getAttribute('aria-pressed') === 'true');
  if (tk.getAttribute('aria-pressed') !== 'true' || other) return fail('bilhete_errado');
  const go = secNow().querySelector('button.goGate');
  if (!go || go.disabled) return fail('entrar_desligado', [text(go), '']);
  if (/invad/i.test(text(go))) return fail('sala_de_invasor', [text(go), '']);
  const label = text(go);
  const left = count(tk);
  go.click();
  await sl(2500);
  let ask = asks();
  if (gold && ask.length && /BILHETE DOURADO/i.test(ask[ask.length - 1].innerText)) {
    // 17/12: "USAR O BILHETE DOURADO? Ele vale em qualquer portal. Usar agora no Portal azul
    // (1h)? Você ainda tem 2 bilhete(s) do dia deste portal." [Cancelar] [USAR DOURADO]. Com
    // bilhete do dia sobrando, o próprio jogo avisa: com a chave do portal ligada, cancela (a
    // conta acima já devia ter visto); desligada, o dourado segue (chaves isoladas).
    const m = ask[ask.length - 1];
    const left = Number((m.innerText.match(/ainda tem (\\d+) bilhete/i) || [])[1] || 0);
    if (left > 0 && on(portal)) {
      const c = [...m.querySelectorAll('button')].find((b) => /^Cancelar$/i.test(text(b)));
      if (c) c.click();
      return fail('tem_bilhete_comum', red ? [String(left), '0'] : ['0', String(left)]);
    }
    const use = [...m.querySelectorAll('button')]
      .find((b) => /^USAR DOURADO$/i.test(text(b)));
    if (use) {
      use.click();
      // 20/12 (vaga 2: o dourado comprado e 4 Entrar sem entrar): desde 19/12 o Entrar do jogo
      // anima e só pede a entrada 1,7 s depois do clique, e só com o painel aberto (o `onClose`
      // do painel desliga o pedido). O keeper esperava 1,5 s e fechava o painel: a entrada nunca
      // saía. Agora espera o jogo fechar o painel (entrou), outra confirmação ou 5 s.
      const other = () => asks().filter((m) => !/BILHETE DOURADO/i.test(m.innerText));
      await sl(500);
      for (let i = 0; i < 18 && vis(panel()) && !other().length; i += 1) await sl(250);
      ask = asks();
    }
  }
  // Uma confirmação aqui (fora a do dourado pedido) é de invadir ou do dourado sem pedir: nunca é
  // a do bilhete do dia.
  if (ask.length) return refuse(ask[ask.length - 1]);
  return {ok: true, why: label, detail: [label, String(left), String(bought)]};
}"""

# Modo do AUTO na Praça: `button.mnSt.peace` ("Pacífico: o AUTO só minera e não bate em ninguém")
# e `button.mnSt.war` ("Hostil: o AUTO larga a pedra e ataca quem aparecer na tela"),
# `aria-pressed`. É o modo do AUTO, e o keeper não usa o AUTO (18/12); fica Pacífico por padrão
# (dono, 18/12: "não quero mais entrar hostil, vamos sempre pacífico. ou coloque toogle").
STANCE_JS = """async ({war}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const b = document.querySelector(war ? 'button.mnSt.war' : 'button.mnSt.peace');
  if (!b) return {ok: false, why: 'sem_modo'};
  if (b.getAttribute('aria-pressed') !== 'true') { b.click(); await sl(500); }
  return {ok: b.getAttribute('aria-pressed') === 'true', why: war ? 'hostil' : 'pacifico'};
}"""

# A Fornalha Viva (19/12, dono: "nosso objetivo é aprender a matar a fornalha viva. quando o banner
# dela aparecer, vamos segui-la e vc vai aprender a desviar, mata-la sem morrer"; "a tecla espaço é
# o dash. quando nao der pra sair andando, o dash pode ser usado"). Aprendido ao vivo no dourado
# vermelho de 19/12 (Fornalha Nv 500 acordada às 13:42, caiu às 13:48, o herói nunca caiu; vida
# 11,9 mi, Arqueira na build de PvP):
# - O estado da sala é o que o jogo entrega ao `world.mine.stamps(sala, camadas, agora)` a cada
#   quadro: `boss` (id da entidade, 0 = caída), `bossAwake`, `bossHp` (fração), `bags` (Map dos
#   sacos no chão: x, y, qty, rares, rareId) e `stamps`, as marcas no chão antes do golpe ({x, y, r,
#   at: performance.now() do impacto, warn: ms de aviso, boss: 1|2|3, rock, fromX/fromY}). Um desvio
#   na instância (`mine.stamps`) guarda a sala em `M.room`; o jogo segue desenhando igual.
# - Os golpes: `boss 3` raio 110, aviso ~0,65-0,75 s, em cima do herói (~1,85 mi); `boss 2` bola de
#   fogo, raio 150, aviso ~1,05-1,15 s, em cima do herói, e o fogo fica ~2 s no chão (~3,1 mi, o
#   mais difícil: ~170 de caminhada em ~1 s); `boss 1` pancada, raio 300 em volta dela, aviso 1,55 s
#   (~5,1 mi); perto dela (< ~170) bate na mão, sem marca (~1,7 mi). Os desabamentos (`rock`, raio
#   85, de 3 em 3, aviso 1,2/1,45/1,7 s) são da mina, não dela.
# - O que funcionou: o banner (`button.mnBoss`, "Clique para ir até o boss": o `setTarget` do
#   próprio jogo) leva o herói a atacar; ele fica a ~320 dela (o alcance do arco). Com ela a menos
#   de `NEAR`, as setas afastam até `FAR` (fora da mão, na borda da pancada); com o herói dentro de
#   uma marca (+`MARGIN`), as setas (8 direções, a que sai da marca e fica na faixa) até sair; de
#   volta, o banner de novo. Andando ~175/s: quando andar não sai a tempo, o Rolamento (Espaço,
#   `.slHudRoll`, recarga 3 s) logo no começo — ao vivo ele rende só ~20 de distância e não pareceu
#   dar invencibilidade. Direção que não anda (parede) fica bloqueada por 1,2 s. A poção é a do
#   laço do gancho (≤ 70%). Ao vivo: 112 desvios, 43 rolamentos, 8 golpes levados em 6 min.
# - Ela caiu (`boss` vira 0): 8 sacos (~1.690 pedrinhas e 2-3 rubras cada) "para quem pegar
#   primeiro". Com a bag cheia de pedrinha o saco não entra (ao vivo, outro caçador levou os 8):
#   a rotina abre casas na bag durante a luta, e o laço anda por cima dos sacos (os de rara
#   primeiro) por até `COLLECT_MS`; saco que não vem em 2,5 s com o herói em cima fica para trás.
# - Ela dorme: volta 30 min depois de cair e acorda sozinha a cada 15 min (ou com um golpe, pela
#   caixinha BOSS do Tab e uma habilidade; o clique no corpo dela não mira). A rotina não a acorda:
#   só luta quando o banner aparece.
# Só com a chave (`M.bossOn`, posta pelo passo), na Praça e com a rotina jogando (o passo roda a
# cada ~1 s); fora disso solta as setas e não mexe. `M.fight` guarda o estado e as contas.
BOSS_JS = """async () => {
  const M = window.__lvlMine;
  if (!M || !M.game) return {ok: false, why: 'sem_gancho'};
  const V = 1;
  if (M.bossV === V && M.bossIv) return {ok: true, why: 'ja'};
  if (M.bossIv) clearInterval(M.bossIv);
  M.bossV = V;
  const NEAR = 260, FAR = 340, MARGIN = 22, STEP = 130, SPEED = 175, POOL_MS = 2100;
  const COLLECT_MS = 35000;
  const F = (M.fight = M.fight || {stats: {fights: 0, kills: 0, dodges: 0, rolls: 0, kites: 0,
    hits: 0, bags: 0}});
  F.keys = new Set();
  F.blocked = {};
  F.skip = {};
  F.on = {};
  const cls = document.documentElement.classList;
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const key = (type, k) => {
    const ev = new KeyboardEvent(type, {key: k, code: k === ' ' ? 'Space' : k, bubbles: true});
    window.dispatchEvent(ev);
    document.dispatchEvent(ev);
  };
  const press = (dirs) => {
    const want = new Set(dirs);
    for (const k of [...F.keys]) if (!want.has(k)) { key('keyup', k); F.keys.delete(k); }
    for (const k of want) if (!F.keys.has(k)) { key('keydown', k); F.keys.add(k); }
  };
  const stop = () => { if (F.keys.size) press([]); F.dodging = false; F.kiting = false; };
  const R = 'ArrowRight', L = 'ArrowLeft', U = 'ArrowUp', D = 'ArrowDown', Q = Math.SQRT1_2;
  const DIRS = [[1, 0, [R]], [-1, 0, [L]], [0, -1, [U]], [0, 1, [D]], [Q, -Q, [R, U]],
    [-Q, -Q, [L, U]], [Q, Q, [R, D]], [-Q, Q, [L, D]]];
  const follow = () => {
    const b = [...document.querySelectorAll('button.mnBoss')].find(vis);
    if (b) b.click();
    return !!b;
  };
  const rollReady = () => {
    const b = document.querySelector('.slHudRoll');
    return !!b && !b.classList.contains('slHudSkillOff');
  };
  const roll = () => {
    key('keydown', ' ');
    setTimeout(() => key('keyup', ' '), 50);
    F.stats.rolls += 1;
    F.rollAt = performance.now();
  };
  // A sala: um desvio no `stamps` da instância da mina (a cena troca a instância ao entrar de
  // novo: o laço confere a cada passo).
  const wrap = (world) => {
    const mine = world && world.mine;
    if (!mine || typeof mine.stamps !== 'function' || mine.__lvlRoom === V) return;
    // O original é o do protótipo (sem empilhar o desvio de uma versão antiga); num cliente que
    // ponha o `stamps` na própria instância, o dela: chamar um que não existe quebraria o
    // desenho de cada quadro do jogo.
    const proto = Object.getPrototypeOf(mine);
    const base = proto && typeof proto.stamps === 'function' ? proto.stamps : mine.stamps;
    mine.stamps = function (n, a, r) {
      M.room = n;
      M.roomNow = r;
      M.roomAt = performance.now();
      return base.call(this, n, a, r);
    };
    mine.__lvlRoom = V;
  };
  wrap(M.game.scene.getScene('world'));
  M.bossIv = setInterval(() => {
    try {
      const world = M.game.scene.getScene('world');
      wrap(world);
      const pnow = performance.now();
      const n = M.room;
      const live = cls.contains('slInMine') && !cls.contains('slMinePve') && !!M.bossOn
        && !!M.stepAt && Date.now() - M.stepAt < 5000 && !!n && pnow - (M.roomAt || 0) < 2000;
      if (!live || !world) {
        stop();
        F.fight = false;
        F.collecting = false;
        return;
      }
      const E = world.entities;
      const actor = (id) => (E.entries.get(id) || {}).actor;
      const h = actor(E.own);
      if (!h) { stop(); return; }
      const now = M.roomNow || pnow;
      const awake = !!(n.bossAwake && n.boss);
      F.awake = awake;
      F.hp = Number(n.bossHp || 0);
      if (awake && !F.fight) {
        F.fight = true;
        F.collecting = false;
        F.stats.fights += 1;
        F.startAt = Date.now();
        F.lastHp = h.hp;
        follow();
      }
      if (!awake && F.fight) {
        F.fight = false;
        stop();
        const ms = Date.now() - (F.startAt || Date.now());
        if (!n.boss || F.hp <= 0) {
          F.stats.kills += 1;
          F.lastKill = {ms};
          F.collecting = true;
          F.collectUntil = pnow + COLLECT_MS;
          F.skip = {};
          F.on = {};
        } else {
          F.lastEnd = {ms};
        }
      }
      if (h.dead) { stop(); return; }
      if (F.fight && F.lastHp && h.maxHp > 0 && F.lastHp - h.hp > h.maxHp * 0.05) F.stats.hits += 1;
      F.lastHp = h.hp;
      const bags = n.bags && typeof n.bags.values === 'function' ? [...n.bags.values()] : [];
      if (F.collecting) {
        if (F.near && !bags.some((b) => b.id === F.near && !b.gone)) F.stats.bags += 1;
        F.near = null;
        const left = bags.filter((b) => !b.gone && !F.skip[b.id]);
        if (!left.length || pnow > F.collectUntil) { stop(); F.collecting = false; return; }
        const dist = (b) => Math.hypot(b.x - h.x, b.y - h.y);
        left.sort((a, b) => ((b.rares > 0) - (a.rares > 0)) || dist(a) - dist(b));
        const t = left[0];
        const d = dist(t);
        if (d < 60) F.near = t.id;
        if (d < 30) {
          F.on[t.id] = F.on[t.id] || pnow;
          if (pnow - F.on[t.id] > 2500) F.skip[t.id] = true;
        }
        const dx = t.x - h.x, dy = t.y - h.y;
        const dirs = [];
        if (dx > 12) dirs.push(R);
        if (dx < -12) dirs.push(L);
        if (dy > 12) dirs.push(D);
        if (dy < -12) dirs.push(U);
        press(d < 8 ? [] : dirs);
        return;
      }
      if (!F.fight) { stop(); return; }
      const ba = actor(n.boss);
      const bdOf = (p) => (ba ? Math.hypot(p.x - ba.x, p.y - ba.y) : 1e9);
      const bd = bdOf(h);
      const danger = [];
      for (const a of n.stamps || []) {
        const t = a.at - now;
        const pool = a.boss === 2 ? POOL_MS : 150;
        if (t < -pool || t > (a.warn || 3000) + 200) continue;
        danger.push({x: a.x, y: a.y, r: a.r + MARGIN, rr: a.r, t});
      }
      const clear = (p) => danger.reduce((m, d) => Math.min(m, Math.hypot(p.x - d.x, p.y - d.y)
        - d.r), 1e9);
      const here = clear(h);
      const moved = F.pos ? Math.hypot(h.x - F.pos.x, h.y - F.pos.y) : 99;
      if ((F.dodging || F.kiting) && F.dir !== undefined && F.keys.size
          && pnow - (F.dirAt || 0) > 250 && moved < 2) {
        F.blocked[F.dir] = pnow + 1200;
      }
      F.pos = {x: h.x, y: h.y};
      const tooNear = !!ba && (F.kiting ? bd < FAR : bd < NEAR);
      if (here >= 0 && !tooNear) {
        if (F.dodging) F.stats.dodges += 1;
        else if (F.kiting) F.stats.kites += 1;
        if (F.dodging || F.kiting) { stop(); setTimeout(follow, 120); }
        return;
      }
      let best = null;
      DIRS.forEach((d, i) => {
        if ((F.blocked[i] || 0) > pnow) return;
        const p = {x: h.x + d[0] * STEP, y: h.y + d[1] * STEP};
        const pb = bdOf(p);
        let s = Math.min(clear(p), 400);
        s += pb < FAR ? -(FAR - pb) * 0.8 : -Math.max(0, pb - 460) * 0.1;
        if (i === F.dir) s += 10;
        if (!best || s > best.s) best = {i, s, keys: d[2]};
      });
      if (!best) return;
      if (here < 0) F.dodging = true;
      else F.kiting = true;
      if (F.dir !== best.i) { F.dir = best.i; F.dirAt = pnow; }
      press(best.keys);
      // Andando não sai da marca a tempo: o Rolamento já (não na última hora).
      let need = -1;
      for (const d of danger) {
        const dd = Math.hypot(h.x - d.x, h.y - d.y);
        if (d.t > 0 && dd < d.rr + 20) {
          need = Math.max(need, ((d.rr + 20 - dd) / SPEED) * 1000 - d.t + 60);
        }
      }
      if (need > 0 && rollReady() && pnow - (F.rollAt || 0) > 500 && pnow - (F.dirAt || 0) > 40) {
        roll();
      }
    } catch (err) { F.err = String(err); }
  }, 40);
  return {ok: true, why: 'posto'};
}"""

# Fim do bilhete: o jogo tira o herói da mina e abre `.slModal.mnSum` ("FIM DA MINERAÇÃO | PORTAL
# ... | 5.485 | Pedrinha da Mina | ... | Tudo foi para a sua mochila. | Ir para a oficina |
# FECHAR"). Dois avisos usam a mesma classe com `mnCut` e NÃO são o fim do bilhete (cutCard-*.js,
# 28/12): "Sua visita à mina foi interrompida" (o servidor reiniciou) e "Sua mina está esperando
# você" (a conexão caiu), com "Agora não" (ou "Fechar") e "Voltar para a mina (mm:ss)". Lidos como
# resumo, davam por acabado um bilhete com tempo: aqui só fecham pelo "Agora não" (o tempo fica
# guardado) e a volta é a de sempre, pelo portal, sem gastar outro bilhete.
SUMMARY_JS = """async (waitMs) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const t0 = Date.now();
  while (Date.now() - t0 < waitMs) {
    const cut = [...document.querySelectorAll('.slModal.mnSum.mnCut')].find(vis);
    if (cut) {
      const later = [...cut.querySelectorAll('.slModalActions > button')]
        .find((b) => /^(Agora não|Fechar)$/i.test((b.innerText || '').trim()));
      if (later) { later.click(); await sl(500); }
    }
    const m = [...document.querySelectorAll('.slModal.mnSum:not(.mnCut)')].find(vis);
    if (m) {
      const tiles = [...m.querySelectorAll('.mnSumTile')]
        .map((t) => (t.innerText || '').replace(/\\n+/g, ' | '));
      const close = [...m.querySelectorAll('button')]
        .find((b) => /^FECHAR$/i.test((b.innerText || '').trim()));
      if (close) { close.click(); await sl(500); }
      return {ok: true, detail: tiles};
    }
    await sl(300);
  }
  return {ok: false, why: 'sem_resumo'};
}"""

CLOSE_PANEL_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-mining');
  if (w) { const x = w.querySelector('.slWinClose'); if (x) x.click(); }
  return {ok: true};
}"""

# Liga o AUTO (rotina desligada no meio da viagem: o herói segue minerando sozinho).
AUTO_ON_JS = """async () => {
  const b = document.querySelector('button.mnAuto');
  if (!b) return {ok: false, why: 'sem_auto'};
  const on = b.getAttribute('aria-pressed') === 'true'
    || (!b.classList.contains('off') && !/Desligado/.test(b.innerText));
  if (!on) b.click();
  return {ok: true};
}"""

# Sai da mina: só com a chave do bilhete desligada no painel e a perda confirmada lá (dono, 19/12:
# "O keeper nunca sai de uma mineração. Se a flag for desligada durante a mineração. Exigir
# confirmação no keeper e avisar que vai perder x tempo de mineração"). No jogo (19/12): o "Sair"
# do HUD é o mesmo da caçada (`.slHudQbLeave`) e pergunta "SAIR DA MINA · Sair agora perde o resto
# do bilhete. ..." [Cancelar] [Sair da mina].
LEAVE_MINE_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const cls = document.documentElement.classList;
  if (!cls.contains('slInMine')) return {ok: false, why: 'fora_da_mina'};
  const btn = [...document.querySelectorAll('.slHudQbLeave')].find(vis);
  if (!btn) return {ok: false, why: 'sem_sair'};
  btn.click();
  let confirm = null;
  for (let k = 0; k < 12 && !confirm; k += 1) {
    await sl(300);
    const md = [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && /resto do bilhete|Sair da mina/i.test(m.innerText));
    confirm = md.length && [...md[md.length - 1].querySelectorAll('button')]
      .find((b) => /^Sair da mina$/i.test(text(b)));
  }
  if (!confirm) return {ok: false, why: 'sem_confirmacao'};
  confirm.click();
  for (let k = 0; k < 40 && cls.contains('slInMine'); k += 1) await sl(250);
  return cls.contains('slInMine') ? {ok: false, why: 'ainda_na_mina'} : {ok: true, why: 'saiu'};
}"""

# Bag cheia no vermelho (17/12, dono: "sempre que a bag no portal vermelho encher ... quase encher
# ou chegar próximo de encher, o keeper precisa desprezar as pedrinhas comuns, para caber mais pedra
# rara"; "≤2 livres → deixa 4"). A bag conta pilhas: cada `.mnCell` é uma casa (pedrinha até 300
# por casa; cada rara a sua) e a placa diz "Bag 1/28" (as casas mudam por conta e por portal: 42 no
# azul, 28 no vermelho na mesma conta). Só na Praça a célula vira botão (`.mnCell.tap`, "Clique
# para jogar fora: Pedrinha da Mina"; no azul "nada se perde"); o clique abre "JOGAR FORA" com a
# quantidade (`input.slNumInput`, padrão: tudo) e `.slBtn-danger` "Jogar fora" (visto ao vivo: 10
# de 168 saíram; com 182 + 30 de 3 pilhas, a bag foi de 4/30 para 3/30). Joga fora só a Pedrinha da
# Mina: as menores pilhas que liberam as casas que faltam para ficar com `keep` livres. Raras,
# Cristal Bruto, Coração e as casas `.next` ("Ampliar a bag da praça") nunca.
DISCARD_JS = """async ({below, keep, margin}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const cls = document.documentElement.classList;
  if (!cls.contains('slInMine') || cls.contains('slMinePve')) {
    return {ok: false, why: 'fora_da_praca'};
  }
  const plate = document.querySelector('button.mnBagB');
  const m = text(plate).match(/(\\d+)\\s*\\/\\s*(\\d+)/);
  if (!m) return {ok: false, why: 'sem_bag'};
  const used = Number(m[1]);
  const total = Number(m[2]);
  const free = total - used;
  const at = used + '/' + total;
  if (free > below) return {ok: true, why: 'folga', detail: ['0', at]};
  let bag = document.querySelector('aside.mnBag');
  const opened = !vis(bag);
  if (opened) {
    plate.click();
    for (let i = 0; i < 10 && !vis(bag); i += 1) {
      await sl(200);
      bag = document.querySelector('aside.mnBag');
    }
    if (!vis(bag)) return {ok: false, why: 'sem_bag_aberta', detail: ['0', at]};
  }
  const close = () => {
    const b = document.querySelector('aside.mnBag');
    const x = b && b.querySelector('header button');
    if (opened && x) x.click();
  };
  const stone = (c) => /pedrinha-da-mina\\.png/.test((c.querySelector('img') || {}).src || '')
    && /Pedrinha da Mina/.test(c.title || '');
  const cells = [...bag.querySelectorAll('.mnGrid .mnCell.tap')].filter(stone);
  const qty = (c) => parseInt(text(c.querySelector('b')).replace(/\\D/g, ''), 10) || 0;
  const piles = cells.map(qty).filter((n) => n > 0).sort((a, b) => a - b);
  const need = Math.max(1, keep - free);
  const piles0 = piles.slice(0, need).reduce((a, n) => a + n, 0);
  if (!piles0) { close(); return {ok: false, why: 'sem_pedrinha', detail: ['0', at]}; }
  // As pedrinhas seguem entrando enquanto a pergunta está aberta: um tanto a mais (`margin`) para a
  // pilha pequena sair inteira (ao vivo, 182 + 30: a casa saiu e 30 vieram de uma pilha cheia).
  const total0 = cells.map(qty).reduce((a, n) => a + n, 0);
  const drop = Math.min(total0, piles0 + margin);
  cells[0].click();
  let ask = null;
  for (let i = 0; i < 10 && !ask; i += 1) {
    await sl(200);
    ask = [...document.querySelectorAll('.slModal')].filter(vis)
      .find((x) => /JOGAR FORA/i.test(x.innerText)) || null;
  }
  if (!ask) { close(); return {ok: false, why: 'sem_pergunta', detail: ['0', at]}; }
  const cancel = () => {
    const c = [...ask.querySelectorAll('button')].find((b) => /^Cancelar$/i.test(text(b)));
    if (c) c.click();
  };
  const input = ask.querySelector('input.slNumInput');
  const item = text(ask.querySelector('.mnDiscard .it b'));
  if (!input || item !== 'Pedrinha da Mina' || Number(input.max) < drop) {
    cancel();
    close();
    const max = input ? input.max : '?';
    return {ok: false, why: 'pergunta_estranha', detail: ['0', at, item + ' max ' + max]};
  }
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  set.call(input, String(drop));
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(new Event('change', {bubbles: true}));
  await sl(200);
  if (input.value !== String(drop)) {
    cancel();
    close();
    return {ok: false, why: 'quantidade_nao_pegou', detail: ['0', at, input.value]};
  }
  const go = [...ask.querySelectorAll('button.slBtn-danger')]
    .find((b) => /^Jogar fora$/i.test(text(b)));
  if (!go) { cancel(); close(); return {ok: false, why: 'sem_jogar_fora', detail: ['0', at]}; }
  go.click();
  await sl(1200);
  const after = text(plate).match(/(\\d+)\\s*\\/\\s*(\\d+)/);
  close();
  const now = after ? after[1] + '/' + after[2] : '?';
  return {ok: true, why: 'jogou', detail: [String(drop), at, now]};
}"""

# Caído na Praça (PvP). Visto em 08/12 (caiu 2 vezes seguidas para o mesmo caçador, Nv 463, ~1 min
# depois de renascer na mesma sala): `.slPvpDownBox.mnDown` "VOCÊ CAIU | DERRUBADO POR | ... | CAIU
# DA SUA BAG | ..." com `.mnDownRise` (Renascer), `.mnDownSwap` ("Trocar de sala em 29s", desligado
# até poder) e `.mnDownLeave` (Sair da mina). O bilhete corre caído. Com `swap`, espera o "Trocar de
# sala" (até `waitMs`) e troca, para sair de perto de quem derrubou; o jogo não troca com pedra rara
# na bag ("não com pedra rara ou Coração na bag"): sem trocar, renasce na mesma sala.
RISE_JS = """async ({swap, waitMs}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const box = () => [...document.querySelectorAll('.mnDown')].find(vis) || null;
  const text = (e) => ((e && e.innerText) || '').replace(/\\n+/g, ' | ').slice(0, 300);
  let b = box();
  if (!b) return {ok: false, why: 'nao_caido'};
  const seen = text(b);
  if (swap) {
    const t0 = Date.now();
    while (Date.now() - t0 < waitMs) {
      b = box();
      if (!b) return {ok: true, why: 'levantou', detail: [seen]};
      const sw = b.querySelector('.mnDownSwap');
      if (sw && !sw.disabled && !sw.classList.contains('slBtn-busy')) {
        sw.click();
        for (let i = 0; i < 12 && box(); i += 1) await sl(500);
        if (!box()) return {ok: true, why: 'trocou_de_sala', detail: [seen]};
        break;
      }
      await sl(500);
    }
  }
  b = box();
  if (!b) return {ok: true, why: 'levantou', detail: [seen]};
  const rise = b.querySelector('.mnDownRise') || [...b.querySelectorAll('button')]
    .find((x) => /^Renascer$/i.test((x.innerText || '').trim()));
  if (!rise) return {ok: false, why: 'sem_renascer', detail: [seen]};
  rise.click();
  await sl(1200);
  return {ok: !box(), why: 'renasceu', detail: [seen]};
}"""


@dataclass(frozen=True, slots=True)
class MineState:
    in_mine: bool = False
    pvp: bool = False
    afk: bool = False
    modals: tuple[str, ...] = ()
    plate: str = ""
    card: str = ""
    down: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    ok: bool
    why: str = ""
    in_mine: bool = True
    phase: str = ""
    card: str = ""
    rares: dict[str, int] = field(default_factory=dict)
    loads: int = 0
    bag: dict[str, int] = field(default_factory=dict)
    log: tuple[str, ...] = ()
    games: dict[str, int] = field(default_factory=dict)
    fight: Fight = field(default_factory=lambda: Fight())


@dataclass(frozen=True, slots=True)
class Fight:
    """A Fornalha Viva vista pelo passo: o laço da página lutando (`fight`) ou pegando os sacos
    (`collecting`), a vida dela (fração) e as contas da página (lutas, quedas dela, desvios,
    rolamentos, afastadas, golpes levados, sacos), que só sobem."""

    on: bool = False
    fight: bool = False
    collecting: bool = False
    awake: bool = False
    hp: float = 0.0
    kill_ms: int = 0
    stats: dict[str, int] = field(default_factory=dict)


class MineUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def hook(self, reset: str = "") -> tuple[bool, str]:
        raw = await self._page.evaluate(HOOK_JS, {"reset": reset, "potBelow": POT_BELOW})
        if not isinstance(raw, dict):
            return False, "resposta_invalida"
        if raw.get("ok"):
            # O laço da Fornalha (19/12) só age com a chave, que vem a cada passo. Sem ele a mina
            # segue (a chave vem desligada): o gancho falho pararia o bilhete de todo mundo.
            try:
                boss = await self._page.evaluate(BOSS_JS)
            except PlaywrightError as exc:
                boss = {"ok": False, "why": type(exc).__name__}
            if not isinstance(boss, dict) or not boss.get("ok"):
                why = boss.get("why") if isinstance(boss, dict) else "resposta_invalida"
                logger.warning("mine: Fornalha loop not set (%s)", why)
        return bool(raw.get("ok")), str(raw.get("why") or "")

    async def state(self) -> MineState:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return MineState()
        return MineState(
            in_mine=bool(raw.get("inMine")),
            pvp=bool(raw.get("pvp")),
            afk=bool(raw.get("afk")),
            modals=tuple(str(m) for m in raw.get("modals") or ()),
            plate=str(raw.get("plate") or ""),
            card=str(raw.get("card") or ""),
            down=bool(raw.get("down")),
        )

    async def step(
        self,
        focus: str,
        load: float,
        speed: float,
        slack: float,
        fill: tuple[str, ...],
        crystal: bool = True,
        near: tuple[str, ...] = (),
        boss: bool = False,
    ) -> Step:
        """`focus` vazio: o AUTO do jogo. `crystal` falso: sem cristal nas esperas. `near`: raras
        que só entram no intervalo quando estão a uma tela do herói. `boss`: a chave da Fornalha
        (o laço da página luta quando o banner aparece)."""
        arg = {"focus": focus, "load": load, "speed": speed, "slack": slack, "fill": list(fill),
               "crystal": crystal, "near": list(near), "boss": boss}  # fmt: skip
        raw = await self._page.evaluate(STEP_JS, arg)
        if not isinstance(raw, dict):
            return Step(False, "resposta_invalida")
        return Step(
            ok=bool(raw.get("ok")),
            why=str(raw.get("why") or ""),
            in_mine=raw.get("inMine") is not False,
            phase=str(raw.get("phase") or ""),
            card=str(raw.get("card") or ""),
            rares=_counts(raw.get("rares")),
            loads=int(raw.get("loads") or 0),
            bag=_counts(raw.get("bag")),
            log=tuple(str(x) for x in raw.get("log") or ()),
            games=_counts(raw.get("games")),
            fight=_fight(raw.get("fight")),
        )

    async def rise(self, swap: bool = True, wait_ms: int = 35_000) -> Result:
        return _result(await self._page.evaluate(RISE_JS, {"swap": swap, "waitMs": wait_ms}))

    async def enter(
        self,
        portal: str,
        gold: bool = False,
        buy: bool = False,
        commons: tuple[str, ...] = (),
        resume: bool = False,
        aside: bool = True,
    ) -> Result:
        """`portal`: "red" ou "blue". `gold`: com o bilhete dourado; `buy`: sem nenhum, compra 1
        (até `GOLD_PRICE_MAX` diamantes, com o saldo cobrindo). `commons`: os portais de chave
        ligada, cujo bilhete do dia sobrando segura o dourado. `detail`: [botão, quantos havia,
        diamantes gastos na compra].

        Com bilhete em uso no portal (a conexão caiu no meio dele), entra nele sem gastar outro:
        `why` = `RESUMED` e `detail` = [botão, o que o painel diz do bilhete, "0"]. `resume`: só
        isso (sem ele, `sem_bilhete_em_uso`). Bilhete em uso no outro portal: com `aside`, para em
        `HELD_ELSEWHERE` com [o que o painel diz, o portal]; sem, entra com bilhete novo aqui (o
        jogo guarda o outro até a meia-noite)."""
        arg = {"benign": BENIGN_MODALS, "portal": portal, "gold": gold, "buy": buy,
               "maxPrice": GOLD_PRICE_MAX, "commons": list(commons), "resume": resume,
               "aside": aside}  # fmt: skip
        return _result(await self._page.evaluate(ENTER_JS, arg))

    async def leave(self) -> Result:
        """Sai da mina e perde o resto do bilhete: só com a saída confirmada no painel."""
        return _result(await self._page.evaluate(LEAVE_MINE_JS))

    async def stance(self, war: bool) -> Result:
        return _result(await self._page.evaluate(STANCE_JS, {"war": war}))

    async def summary(self, wait_ms: int = 8000) -> Result:
        return _result(await self._page.evaluate(SUMMARY_JS, wait_ms))

    async def close_panel(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_PANEL_JS))

    async def discard(self, below: int, keep: int, margin: int = 30) -> Result:
        """No vermelho, com `below` casas livres ou menos, joga fora as pedrinhas que liberam casas
        para ficar com `keep` livres (mais `margin`, as que chegam durante a pergunta). `detail`:
        [quantas, bag antes, bag depois]."""
        arg = {"below": below, "keep": keep, "margin": margin}
        return _result(await self._page.evaluate(DISCARD_JS, arg))

    async def auto_on(self) -> Result:
        return _result(await self._page.evaluate(AUTO_ON_JS))


def _fight(raw: object) -> Fight:
    if not isinstance(raw, dict):
        return Fight()
    hp = raw.get("hp")
    ms = raw.get("killMs")
    return Fight(
        on=raw.get("on") is True,
        fight=raw.get("fight") is True,
        collecting=raw.get("collecting") is True,
        awake=raw.get("awake") is True,
        hp=float(hp) if isinstance(hp, (int, float)) and not isinstance(hp, bool) else 0.0,
        kill_ms=int(ms) if isinstance(ms, (int, float)) and not isinstance(ms, bool) else 0,
        stats=_counts(raw.get("stats")),
    )


_CLOCK = re.compile(r"(?<![\d:])(?:(\d+):)?(\d{1,2}):(\d{2})(?![\d:])")
_TIME_AT = re.compile(r"(?:Tempo|em uso:?)\s*", re.IGNORECASE)


def time_left(text: str) -> int | None:
    """Os segundos do 1º relógio depois de "Tempo" (a placa: "Tempo 22:28 | Bag 14/23") ou de "em
    uso" (o portal: "Bilhete em uso: 1:02:33 ..."); None sem relógio."""
    at = _TIME_AT.search(text)
    if at is None:
        return None
    clock = _CLOCK.match(text, at.end())
    if clock is None:
        return None
    hours, minutes, seconds = clock.groups()
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)


def _counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float))}
