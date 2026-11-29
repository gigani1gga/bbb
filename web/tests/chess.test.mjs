import test from 'node:test';
import assert from 'node:assert/strict';
import { parseFEN, toFEN, perft, START_FEN, legalMoves, uciToMove, makeMove, moveToSan, gameStatus } from '../js/chess.js';

const KIWI = 'r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1';
const POS3 = '8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1';
const POS4 = 'r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1';

test('fen roundtrip', () => assert.equal(toFEN(parseFEN(START_FEN)), START_FEN));
test('perft start', () => { assert.equal(perft(parseFEN(START_FEN), 3), 8902); assert.equal(perft(parseFEN(START_FEN), 4), 197281); });
test('perft kiwipete', () => assert.equal(perft(parseFEN(KIWI), 3), 97862));
test('perft pos3 (ep, pins)', () => assert.equal(perft(parseFEN(POS3), 4), 43238));
test('perft pos4 (promotions)', () => assert.equal(perft(parseFEN(POS4), 3), 9467));
test('san + mate', () => {
  let pos = parseFEN(START_FEN);
  const sans = [];
  for (const u of ['f2f3', 'e7e5', 'g2g4', 'd8h4']) {
    const m = uciToMove(pos, u); sans.push(moveToSan(pos, m)); pos = makeMove(pos, m);
  }
  assert.deepEqual(sans, ['f3', 'e5', 'g4', 'Qh4#']);
  assert.deepEqual(gameStatus(pos, new Map()), { over: true, result: '0-1', reason: 'checkmate' });
});
test('stalemate', () => assert.equal(gameStatus(parseFEN('7k/5Q2/6K1/8/8/8/8/8 b - - 0 1'), new Map()).reason, 'stalemate'));
