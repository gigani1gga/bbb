// The Bait: profile-dependent move choice with expected-value traps for humans
// (port of bait_selector.py + the heuristic human model).
import { legalMoves, makeMove, inCheck, attacked, moveToSan, moveToUci, kingSquare, uciToMove, toFEN } from './chess.js';
import { clip } from './engine.js';
import { Profile } from './hook.js';

const VAL = { p: 100, n: 320, b: 330, r: 500, q: 900, k: 0 };
const other = (c) => (c === 'w' ? 'b' : 'w');
const centerDist = (s) => Math.abs((s & 7) - 3.5) + Math.abs((s >> 3) - 3.5);
const cheb = (a, b) => Math.max(Math.abs((a & 7) - (b & 7)), Math.abs((a >> 3) - (b >> 3)));

export const BAIT_DEFAULTS = {
  multipv: 4, windowCp: 40, replyK: 4, trapWeight: 0.55, errorCp: 30,
  noobMultipv: 5, noobWindowCp: 70, queenTradePenalty: 60, queenTradeAllowedAbove: 300,
};

function pawnAttacks(pos, sq, by) {
  const f = sq & 7, r = sq >> 3, pr = by === 'w' ? r - 1 : r + 1;
  if (pr < 0 || pr > 7) return false;
  return [-1, 1].some((d) => f + d >= 0 && f + d < 8 && pos.b[pr * 8 + f + d] === (by === 'w' ? 'P' : 'p'));
}

// Fischer-style sharpness (JS counterpart of Fischer::is_sharp in fischer.cpp).
export function isSharp(pos, m) {
  const us = pos.turn, p = pos.b[m.from], t = p.toLowerCase();
  if (m.flag === 'castle' || t === 'k') return false;
  const n = makeMove(pos, m);
  if (inCheck(n)) return true;
  const eK = kingSquare(pos, other(us));
  if (t === 'p') {
    const rel = us === 'w' ? m.to >> 3 : 7 - (m.to >> 3);
    return rel >= 4 && Math.abs((m.to & 7) - (eK & 7)) <= 2;
  }
  return cheb(m.to, eK) <= 2 && cheb(m.from, eK) > cheb(m.to, eK);
}

// ---- Heuristic human-likeness model ---------------------------------------
export function naturalness(pos, m, lastMove) {
  const us = pos.turn, them = other(us), p = pos.b[m.from], t = p.toLowerCase();
  let s = 0;
  const victim = pos.b[m.to];
  const capVal = victim ? VAL[victim.toLowerCase()] : m.flag === 'ep' ? 100 : 0;
  if (capVal) {
    s += 1 + Math.min(capVal, 900) / 450;
    if (lastMove && lastMove.to === m.to) s += 1.6;
  }
  const n = makeMove(pos, m);
  const check = inCheck(n);
  if (check) { s += 0.9; if (!legalMoves(n).length) s += 4; }
  if (m.promo) s += m.promo === 'q' ? 2.5 : -1.5;
  if (m.flag === 'castle') s += 1.3;
  const back = us === 'w' ? 0 : 7, file = m.from & 7;
  if (pos.full <= 12 && (t === 'n' || t === 'b') && m.from >> 3 === back) s += 0.8;
  if (pos.full <= 10 && t === 'p' && (file === 3 || file === 4)) s += 0.6;
  if (pos.full <= 8 && t === 'q' && !capVal) s -= 0.7;
  if (pos.full <= 15 && t === 'k' && m.flag !== 'castle') s -= 1;
  if (pos.full <= 10 && t === 'p' && (file === 0 || file === 7)) s -= 0.4;
  s += 0.25 * (centerDist(m.from) - centerDist(m.to));
  if (t !== 'p' && t !== 'k' && !capVal) {
    const fr = us === 'w' ? m.from >> 3 : 7 - (m.from >> 3), tr = us === 'w' ? m.to >> 3 : 7 - (m.to >> 3);
    if (tr < fr) s -= 0.6;
  }
  if (t !== 'k' && attacked(n, m.to, them)) {
    const defended = attacked(n, m.to, us);
    const hanging = !defended || (VAL[t] >= 500 && pawnAttacks(n, m.to, them));
    if (hanging) s -= capVal - VAL[t] < -150 ? 2.2 : 0.6;
  }
  if (t !== 'k' && attacked(pos, m.from, them)) s += 0.9;
  return s;
}

// engineCp: Map(uci -> cp from the mover's point of view); acpl: opponent's recent ACPL.
export function predictHuman(pos, { engineCp = new Map(), acpl = null, lastMove = null } = {}) {
  const moves = legalMoves(pos);
  const logits = new Map();
  for (const m of moves) logits.set(moveToUci(m), naturalness(pos, m, lastMove));
  if (engineCp.size) {
    const vals = [...engineCp.values()], best = Math.max(...vals), worst = best - Math.min(...vals);
    const tau = Math.max(25, Math.min(120, 25 + 1.2 * (acpl ?? 40)));
    for (const [u, l] of logits) {
      const loss = engineCp.has(u) ? best - engineCp.get(u) : worst + 120;
      logits.set(u, l - Math.min(loss, 600) / tau);
    }
  }
  const top = Math.max(...logits.values());
  let sum = 0;
  const probs = new Map();
  for (const [u, l] of logits) { const e = Math.exp(l - top); probs.set(u, e); sum += e; }
  for (const [u, e] of probs) probs.set(u, e / sum);
  return probs;
}

// ---- Selector ---------------------------------------------------------------
export class Bait {
  constructor(engine, cfg = {}) { this.engine = engine; this.cfg = { ...BAIT_DEFAULTS, ...cfg }; }

  // Pure analysis of the position; lines[0] feeds the Hook's ACPL.
  async analyseRoot(pos, ms, multipv = 5) {
    const { lines } = await this.engine.go(toFEN(pos), { movetime: ms, multipv });
    return lines.length ? { root: lines[0], lines } : null;
  }

  async verify(pos, m, ms) {
    const n = makeMove(pos, m);
    const moves = legalMoves(n);
    if (!moves.length) return { m, objective: inCheck(n) ? 3000 : 0, replies: [], terminal: true };
    const { lines } = await this.engine.go(toFEN(n), { movetime: ms, multipv: this.cfg.replyK });
    return { m, objective: lines.length ? clip(-lines[0].cp) : 0, replies: lines, terminal: false };
  }

  async choose(pos, analysis, profile, { confidence = 0.5, acpl = null, replyMs = 250, aggression = 35, lastMove = null } = {}) {
    const { root, lines } = analysis, cfg = this.cfg;
    const legal = legalMoves(pos);
    const rootMove = uciToMove(pos, root.move);
    const mk = (m, extra) => ({ uci: moveToUci(m), san: moveToSan(pos, m), ...extra });
    const pure = (why) => ({
      move: rootMove, san: moveToSan(pos, rootMove), mode: 'BOT', multipv: 1, profile, reason: why,
      candidates: [{ san: moveToSan(pos, rootMove), objective: clip(root.cp), trap: clip(root.cp), ev: clip(root.cp), pErr: 0, notes: [], replies: [] }],
      expectedCp: root.cp, expectedReply: root.pv[1] || null,
    });
    if (legal.length === 1) return pure('only legal move');
    if (root.mate !== null && root.mate > 0) return pure(`forced mate in ${root.mate} - truth beats traps`);
    if (profile === Profile.BOT) return pure('opponent is an engine: pure objective truth');
    if (profile === Profile.NOOB) return this.noob(pos, lines, replyMs, aggression);
    return this.human(pos, lines, profile, confidence, acpl, replyMs, aggression, lastMove);
  }

  styleBonus(pos, m, bestCp) {
    const t = pos.b[m.from].toLowerCase(), back = pos.turn === 'w' ? 0 : 7, f = m.from & 7;
    let bonus = 0; const notes = [];
    if (m.flag === 'castle') { bonus += 25; notes.push('castles'); }
    if (pos.full <= 12 && (t === 'n' || t === 'b') && m.from >> 3 === back) { bonus += 18; notes.push('develops'); }
    if (pos.full <= 10 && t === 'p' && (f === 3 || f === 4)) { bonus += 10; notes.push('centre pawn'); }
    if (inCheck(makeMove(pos, m))) { bonus += 8; notes.push('check'); }
    if (pos.full <= 6 && t === 'q' && !pos.b[m.to]) { bonus -= 15; notes.push('early queen'); }
    if (bestCp < this.cfg.queenTradeAllowedAbove && this.offersQueenTrade(pos, m)) { bonus -= this.cfg.queenTradePenalty; notes.push('queen trade'); }
    return [bonus, notes];
  }

  offersQueenTrade(pos, m) {
    if (pos.b[m.from].toLowerCase() !== 'q') return false;
    const n = makeMove(pos, m), them = other(pos.turn);
    const victimQ = pos.b[m.to] && pos.b[m.to].toLowerCase() === 'q';
    // can an enemy queen (or any recapture, if we took their queen) hit the destination?
    for (let s = 0; s < 64; s++) {
      const p = n.b[s];
      if (!p || (p === p.toUpperCase() ? 'w' : 'b') !== them) continue;
      if (!victimQ && p.toLowerCase() !== 'q') continue;
      const probe = { ...n, turn: them };
      if (legalMoves(probe).some((x) => x.from === s && x.to === m.to)) return true;
    }
    return false;
  }

  async noob(pos, lines, replyMs, aggression) {
    const cfg = this.cfg, best = lines[0].cp;
    const pool = lines.slice(0, cfg.noobMultipv).filter((l) => l.cp >= best - cfg.noobWindowCp);
    const cands = pool.map((l) => {
      const m = uciToMove(pos, l.move), [bonus, notes] = this.styleBonus(pos, m, best);
      const sharp = isSharp(pos, m) ? aggression * 0.1 : 0;
      return { m, san: moveToSan(pos, m), objective: clip(l.cp), trap: clip(l.cp) + bonus, ev: clip(l.cp) + bonus + sharp, pErr: 0, notes: sharp ? [...notes, 'sharp'] : notes, replies: [] };
    });
    cands.sort((a, b) => b.ev - a.ev);
    const pick = cands[0];
    const ver = await this.verify(pos, pick.m, replyMs);
    return {
      move: pick.m, san: pick.san, mode: 'NOOB', multipv: cfg.noobMultipv, profile: Profile.NOOB, candidates: cands,
      reason: `solid & aggressive: ${pick.san}${pick.notes.length ? ` (${pick.notes.join(', ')})` : ''}`,
      expectedCp: ver.objective, expectedReply: ver.replies[0]?.move || null,
    };
  }

  async human(pos, lines, profile, confidence, acpl, replyMs, aggression, lastMove) {
    const cfg = this.cfg;
    const moves = lines.slice(0, cfg.multipv).map((l) => uciToMove(pos, l.move));
    const verified = [];
    for (const m of moves) verified.push(await this.verify(pos, m, replyMs));
    const bestObj = Math.max(...verified.map((v) => v.objective));
    const kept = verified.filter((v) => v.objective >= bestObj - cfg.windowCp);
    const lam = cfg.trapWeight * (0.5 + 0.5 * Math.max(0, Math.min(1, confidence)));
    const cands = kept.map((v) => this.score(pos, v, lam, acpl, aggression));
    cands.sort((a, b) => b.ev - a.ev || b.objective - a.objective);
    const pick = cands[0], byEval = cands.reduce((a, b) => (b.objective > a.objective ? b : a));
    const reason = pick.m === byEval.m
      ? `${pick.san} is both objectively best and the best practical try (EV ${pick.ev.toFixed(0)})`
      : `${pick.san} (EV ${pick.ev.toFixed(0)}, ${(pick.pErr * 100).toFixed(0)}% chance the reply errs) over ${byEval.san} (eval ${byEval.objective.toFixed(0)}); gives up only ${(byEval.objective - pick.objective).toFixed(0)}cp`;
    const chosen = kept.find((v) => v.m === pick.m);
    return {
      move: pick.m, san: pick.san, mode: 'GM', multipv: cfg.multipv, profile, candidates: cands, reason,
      expectedCp: chosen.objective, expectedReply: chosen.replies[0]?.move || null,
    };
  }

  score(pos, v, lam, acpl, aggression) {
    const san = moveToSan(pos, v.m), cfg = this.cfg;
    const sharp = isSharp(pos, v.m) ? aggression * 0.15 : 0;   // stand-in for the native bias
    if (v.terminal || !v.replies.length) return { m: v.m, san, objective: v.objective, trap: v.objective, ev: v.objective + sharp, pErr: 0, notes: ['terminal'], replies: [] };
    const after = makeMove(pos, v.m);
    const engineCp = new Map(v.replies.map((l) => [l.move, clip(l.cp)]));
    const probs = predictHuman(after, { engineCp, acpl });
    const values = v.replies.map((l) => clip(-l.cp));
    const ps = v.replies.map((l) => probs.get(l.move) || 0);
    const tail = Math.max(0, 1 - ps.reduce((a, b) => a + b, 0));
    const trap = ps.reduce((a, p, i) => a + p * values[i], 0) + tail * values[values.length - 1];
    const objective = values[0];
    const ev = (1 - lam) * objective + lam * trap + sharp;
    const pErr = Math.min(1, ps.reduce((a, p, i) => a + (values[i] - objective >= cfg.errorCp ? p : 0), 0) + tail);
    const replies = v.replies.map((l, i) => ({ san: moveToSan(after, uciToMove(after, l.move)), value: values[i], p: ps[i] }));
    const notes = [];
    if (pErr >= 0.5 && trap - objective >= 25) notes.push('trap');
    if (sharp) notes.push('sharp');
    return { m: v.m, san, objective, trap, ev, pErr, bestReply: replies[0].san, pBest: ps[0], notes, replies };
  }
}
