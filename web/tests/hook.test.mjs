import test from 'node:test';
import assert from 'node:assert/strict';
import { HookProfiler, Profile } from '../js/hook.js';
import { predictHuman } from '../js/bait.js';
import { parseFEN, START_FEN, legalMoves } from '../js/chess.js';

let seed = 7; const rnd = () => ((seed = (seed * 1664525 + 1013904223) % 4294967296) / 4294967296);
const feed = (h, losses, times, top1) => { let r; losses.forEach((l, i) => { r = h.record(l, times?.[i] ?? null, top1?.[i] ?? null); }); return r; };

test('noob', () => assert.equal(feed(new HookProfiler(), Array.from({ length: 8 }, () => 90 + rnd() * 200), Array.from({ length: 8 }, () => 1 + rnd() * 10)).profile, Profile.NOOB));
test('human', () => assert.equal(feed(new HookProfiler(), Array.from({ length: 10 }, () => 10 + rnd() * 30), Array.from({ length: 10 }, () => Math.exp(1.5 + 0.8 * (rnd() - 0.5) * 3))).profile, Profile.HUMAN));
test('bot flat clock', () => assert.equal(feed(new HookProfiler(), Array.from({ length: 8 }, () => rnd() * 4), Array.from({ length: 8 }, () => 1 + (rnd() - 0.5) * 0.04)).profile, Profile.BOT));
test('midgame cheat flips to BOT', () => {
  const h = new HookProfiler();
  feed(h, Array.from({ length: 10 }, () => 25 + rnd() * 35), Array.from({ length: 10 }, () => Math.exp(1.5 + 0.8 * (rnd() - 0.5) * 3)));
  let r; for (let i = 0; i < 7; i++) r = h.record(rnd() * 4, 2 + (rnd() - 0.5) * 0.05, true);
  assert.equal(r.profile, Profile.BOT); assert.ok(r.cheatSuspected);
});
test('human model is a distribution', () => {
  const pos = parseFEN(START_FEN), p = predictHuman(pos);
  assert.equal(p.size, legalMoves(pos).length);
  assert.ok(Math.abs([...p.values()].reduce((a, b) => a + b, 0) - 1) < 1e-9);
});
