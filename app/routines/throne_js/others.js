// As mecânicas dos chefes que ainda não chegaram (Tauron, Zefira e Voltrak) e as comuns que o Abyron
// não usa, pelas mesmas entradas do jogador: toque (press/drag/lift), teclado (key) e "ande até aqui"
// (walk). Não usa o modo de teste do jogo nem inventa resultado: quem diz se acertou é a mecânica.
function createPlayer(getEngine) {
  const hyp = Math.hypot, TAU = Math.PI * 2;
  const near = (list, o) => list.slice().sort((a, b) => hyp(a.x - o.x, a.y - o.y) - hyp(b.x - o.x, b.y - o.y))[0];
  const wrap = (a) => { a %= TAU; return a > Math.PI ? a - TAU : a < -Math.PI ? a + TAU : a; };
  // distância do ponto q ao segmento a-b
  const seg = (a, b, q) => {
    const dx = b.x - a.x, dy = b.y - a.y, l = dx * dx + dy * dy || 1;
    const u = Math.max(0, Math.min(1, ((q.x - a.x) * dx + (q.y - a.y) * dy) / l));
    return hyp(a.x + dx * u - q.x, a.y + dy * u - q.y);
  };
  const ARROWS = ['ArrowUp', 'ArrowRight', 'ArrowDown', 'ArrowLeft'];
  let run = null, mem = {}, drag = null, lastAt = 0, gap = 17;

  const ctx = (en) => {
    const mo = en.motor, me = mo.ME, E = me.m();
    const px = (x, y) => { const v = en.view(); return [(x - v.x) * v.z, (y - v.y) * v.z]; };
    return {
      E, t: me.tj(), s: E.j, lead: Math.max(20, Math.min(120, gap / 2)), // tela lenta: age no quadro mais perto da hora
      Z: me.J[E.c], hero: mo.eu, boss: mo.b, home: { x: mo.B.casa[0], y: mo.B.casa[1] },
      key: (k) => en.key(k),
      tap: (x, y) => { const ok = en.press(...px(x, y)); en.lift(); return ok; },
      down: (x, y) => en.press(...px(x, y)),
      drag: (x, y) => en.drag(...px(x, y)),
      up: () => en.lift(),
      go: (x, y) => {
        if (mem.go && hyp(mem.go.x - x, mem.go.y - y) < 3 && mem.goT > me.tj() - 250) return;
        mem.go = { x, y }; mem.goT = me.tj(); en.walk(...px(x, y));
      },
      every: (ms) => { if (me.tj() - (mem.u ?? -9e9) < ms) return false; mem.u = me.tj(); return true; },
    };
  };
  // passa longe de `bad` (raio r) no caminho até `to`
  const around = (c, to, bad, r) => {
    const h = c.hero, hit = bad.filter((b) => seg(h, to, b) < r && hyp(b.x - to.x, b.y - to.y) > 20);
    if (!hit.length) return c.go(to.x, to.y);
    const b = near(hit, h), dx = to.x - h.x, dy = to.y - h.y, d = hyp(dx, dy) || 1;
    const side = (b.x - h.x) * dy - (b.y - h.y) * dx > 0 ? 1 : -1;
    c.go(h.x + (dx / d) * 50 - (dy / d) * 90 * side, h.y + (dy / d) * 50 + (dx / d) * 90 * side);
  };

  const P = {
    tourada(c) { const { s, t, Z } = c; if (s.f === 'corre' && !s.ole && !s.levou && !s.cedo && t - s.t >= Z.chega(s) - c.lead && c.every(540)) c.key(' '); },
    tambor(c) { const n = c.s.n.find((e) => !e.r && c.t < e.t + 200); if (n && c.t >= n.t - c.lead && mem.n !== n) { mem.n = n; c.key(String(n.q + 1)); } },
    rosa(c) { const n = c.s.n.find((e) => !e.r); if (n && c.t >= n.t - c.lead && mem.n !== n) { mem.n = n; c.key(ARROWS[n.q]); } },
    defesa(c) { const g = c.s.g.find((e) => e.r === undefined && !e.f && c.t >= e.t); if (g && c.t >= g.t + g.d - c.lead && mem.n !== g) { mem.n = g; c.key(' '); } },
    corda(c) {
      const { s, hero, Z } = c; if (hero.voa || Math.abs(s.w) < 0.4) return;
      const at = Z.ang(hero.x, hero.y);
      for (const b of Z.bracos(s)) { let d = wrap(at - b) * Math.sign(s.w); if (d < 0) d += TAU; if (d / Math.abs(s.w) < 0.27) { c.key(' '); return; } }
    },
    correntes(c) { const n = c.Z.viva(c.s, c.t); if (n && c.t > n.t + 200 && c.every(150)) c.key(String(n.q + 1)); },
    miragem(c) { const { s, t } = c; if (!s.foi && t > s.t + 700 && c.every(300)) c.key(String(s.c + 1)); },
    ponto(c) { const { s, t } = c; if (!s.foi && t > s.t + 800 && c.every(300)) c.key(String(s.v.findIndex((e) => e.certo) + 1)); },
    ruptura(c) { const { s, t } = c; if (t > 900 && s.i < 4 && t - (s.bt || 0) > 600 && c.every(500)) c.key(String([3, 0, 1, 2].indexOf(s.s[s.i]) >= 0 ? beats(c) + 1 : 1)); },
    purificacao(c) {
      const n = c.s.a.filter((e) => e.ate && !e.ok).sort((a, b) => a.ate - b.ate)[0];
      if (n && c.t > 800 && c.every(550)) c.key(String(n.i + 1));
    },
    pares(c) {
      const { s, t } = c; if (t < 2600 || s.s.length > 1 || !c.every(330)) return;
      const a = s.s[0] || s.p.find((e) => !e.ok); if (!a) return;
      c.key(String((s.s.length ? s.p.find((e) => !e.ok && e !== a && e.s === a.s).i : a.i) + 1));
    },
    circuito(c) {
      const { s, t, Z } = c; if (s.fim || t < 600 || !c.every(330)) return;
      const n = s.g.filter((e) => e.l).find((e) => e.t !== 2 && Z.lados(e) !== e.l); if (!n) return;
      const p = Z.pos(s, n.x, n.y); c.tap(p.x, p.y);
    },
    encaixe(c) {
      const { s, t, Z } = c; if (t < 600) return;
      if (!drag) {
        const p = s.p.find((e) => !e.ok); if (!p || t < (mem.w || 0)) return;
        const m = Z.meio(p); c.down(m.x, m.y); drag = { p: s.g ? s.g.p : p, m, x: p.x, y: p.y, t };
        if (s.g) { drag.x = s.g.p.x; drag.y = s.g.p.y; } else drag = null;
        return;
      }
      const k = Math.min(1, (t - drag.t) / 650), e = k * k * (3 - 2 * k);
      c.drag(drag.m.x - drag.x * e, drag.m.y - drag.y * e);
      if (k >= 1) { c.up(); drag = null; mem.w = t + 200; }
    },
    investida(c) {
      const { s, boss } = c, n = s.p[s.s]; if (!n || (s.f !== 'mira' && s.f !== 'corre')) return;
      if (s.f === 'mira' || !mem.to) { const d = hyp(n.x - boss.x, n.y - boss.y) || 1; mem.to = { x: n.x + ((n.x - boss.x) / d) * 84, y: n.y + ((n.y - boss.y) / d) * 84 }; }
      if (s.f === 'mira') c.go(mem.to.x, mem.to.y);
    },
    rochas(c) {
      const { s, t, Z, hero, home } = c, n = s.o.find((e) => !e.f && t > e.t + 90); if (!n) return;
      const y = n.L.map((i) => home.y + Z.Y[i]).sort((a, b) => Math.abs(a - hero.y) - Math.abs(b - hero.y))[0];
      c.go(home.x, y);
    },
    aneis(c) { const n = c.s.r[c.s.i]; if (n) { const p = c.Z.onde(n, c.t + 60); c.go(p.x, p.y); } },
    balanca(c) {
      const { s, hero, home } = c, x = home.x + Math.max(-1, Math.min(1, -(s.w || 0) - s.v * 1.3)) * 300;
      if (Math.abs(x - hero.x) > 14) c.go(x, home.y + 170); else c.go(hero.x, hero.y);
    },
    polaridade(c) {
      const { s, t, Z, hero } = c; if (s.foi || t < s.t + 200) return;
      const i = Z.no(s, hero); if (i >= 0 && s.q[i] !== s.s) { c.go(s.p[i].x, s.p[i].y); return; }
      const p = near(s.p.filter((_, k) => s.q[k] !== s.s), hero); c.go(p.x, p.y);
    },
    penas(c) {
      const { s, hero } = c, bad = s.l.filter((e) => !e.f && e.n), good = s.l.filter((e) => !e.f && !e.n);
      const free = good.filter((g) => !bad.some((b) => seg(hero, g, b) < 62)); const g = near(free, hero);
      if (g) c.go(g.x, g.y); else if (good.length) around(c, near(good, hero), bad, 64);
      else { const b = near(bad, hero); if (b && hyp(b.x - hero.x, b.y - hero.y) < 110) c.go(hero.x + (hero.x - b.x), hero.y + (hero.y - b.y)); }
    },
    fogueiras(c) {
      const { s, t, hero, boss, home } = c, w = s.s && !s.s.f ? s.s : null;
      const spot = (f) => { const d = hyp(home.x - f.x, home.y - f.y) || 1; return { x: f.x + ((home.x - f.x) / d) * 48, y: f.y + ((home.y - f.y) / d) * 48 }; };
      const off = (p) => (p.x - boss.x) * w.y - (p.y - boss.y) * w.x;
      const f = near(s.f.filter((e) => (s.tocha ? !e.on : e.on)), hero);
      if (w) {
        if (mem.w !== w) { mem.w = w; mem.esc = null; }
        const o = off(hero);
        if (Math.abs(o) < 78) {
          if (!mem.esc || t - mem.escT > 420) {
            const sd = (mem.esc ? -mem.escS : o < 0 ? -1 : 1);
            mem.escS = sd; mem.escT = t; mem.esc = { x: hero.x + w.y * sd * 110, y: hero.y - w.x * sd * 110 };
          }
          c.go(mem.esc.x, mem.esc.y); return;
        }
        if (f) { const u = off(spot(f)); if (o * u < 0 || Math.abs(u) < 84) { c.go(hero.x, hero.y); return; } }
      }
      if (f) { const p = spot(f); c.go(p.x, p.y); }
    },
  };
  // a runa que vence a que apareceu: cada runa vence a seguinte (3>0>1>2>3)
  const beats = (c) => [3, 0, 1, 2][c.s.s[c.s.i]];

  return {
    kinds: Object.keys(P),
    get err() { return run?.err ?? ''; },
    tick() {
      const en = getEngine(); const me = en?.motor?.ME; const E = me?.m?.();
      if (!en?.live || !E) { if (run) { run = null; drag = null; } return; }
      if (run?.E !== E) { run = { E, kind: E.c, err: '' }; mem = {}; drag = null; }
      const now = performance.now(); if (lastAt && now - lastAt < 1000) gap = gap * 0.7 + (now - lastAt) * 0.3; lastAt = now;
      if (E.f !== 'joga' || !P[E.c] || run.err) return;
      try { P[E.c](ctx(en)); } catch (e) { run.err = String(e?.message || e); }
    },
  };
}
