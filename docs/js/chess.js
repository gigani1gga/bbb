// Minimal, dependency-free chess rules for The Fischer Man (browser + Node).
// Board: array of 64, index = rank*8 + file, a1 = 0, h8 = 63; null = empty,
// 'P' 'N' 'B' 'R' 'Q' 'K' = white, lowercase = black.

export const START_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';
const FILES = 'abcdefgh';

export const sqName = (s) => FILES[s & 7] + ((s >> 3) + 1);
export const sqFromName = (n) => n.charCodeAt(0) - 97 + 8 * (n.charCodeAt(1) - 49);
export const colorOf = (p) => (p === p.toUpperCase() ? 'w' : 'b');
const other = (c) => (c === 'w' ? 'b' : 'w');
const piece = (t, c) => (c === 'w' ? t.toUpperCase() : t);

const KNIGHT = [[1, 2], [2, 1], [-1, 2], [-2, 1], [1, -2], [2, -1], [-1, -2], [-2, -1]];
const KING = [[1, 0], [-1, 0], [0, 1], [0, -1], [1, 1], [1, -1], [-1, 1], [-1, -1]];
const DIAG = [[1, 1], [1, -1], [-1, 1], [-1, -1]];
const ORTH = [[1, 0], [-1, 0], [0, 1], [0, -1]];

export function parseFEN(fen) {
  const [placement, turn = 'w', castle = '-', ep = '-', half = '0', full = '1'] = fen.trim().split(/\s+/);
  const b = new Array(64).fill(null);
  placement.split('/').forEach((row, i) => {
    let f = 0;
    for (const ch of row) {
      if (/\d/.test(ch)) f += +ch;
      else b[(7 - i) * 8 + f++] = ch;
    }
  });
  return { b, turn, castle: castle === '-' ? '' : castle, ep: ep === '-' ? -1 : sqFromName(ep), half: +half, full: +full };
}

export function toFEN(pos) {
  let out = [];
  for (let r = 7; r >= 0; r--) {
    let row = '', empty = 0;
    for (let f = 0; f < 8; f++) {
      const p = pos.b[r * 8 + f];
      if (!p) empty++;
      else { if (empty) row += empty; empty = 0; row += p; }
    }
    if (empty) row += empty;
    out.push(row);
  }
  return `${out.join('/')} ${pos.turn} ${pos.castle || '-'} ${pos.ep < 0 ? '-' : sqName(pos.ep)} ${pos.half} ${pos.full}`;
}

export const posKey = (pos) => toFEN(pos).split(' ').slice(0, 4).join(' ');

export function attacked(pos, sq, by) {
  const b = pos.b, f = sq & 7, r = sq >> 3;
  const pr = by === 'w' ? r - 1 : r + 1;
  if (pr >= 0 && pr < 8) {
    for (const df of [-1, 1]) {
      const pf = f + df;
      if (pf >= 0 && pf < 8 && b[pr * 8 + pf] === piece('p', by)) return true;
    }
  }
  for (const [df, dr] of KNIGHT) {
    const nf = f + df, nr = r + dr;
    if (nf >= 0 && nf < 8 && nr >= 0 && nr < 8 && b[nr * 8 + nf] === piece('n', by)) return true;
  }
  for (const [df, dr] of KING) {
    const nf = f + df, nr = r + dr;
    if (nf >= 0 && nf < 8 && nr >= 0 && nr < 8 && b[nr * 8 + nf] === piece('k', by)) return true;
  }
  for (const [dirs, kinds] of [[DIAG, 'bq'], [ORTH, 'rq']]) {
    for (const [df, dr] of dirs) {
      let nf = f + df, nr = r + dr;
      while (nf >= 0 && nf < 8 && nr >= 0 && nr < 8) {
        const p = b[nr * 8 + nf];
        if (p) {
          if (colorOf(p) === by && kinds.includes(p.toLowerCase())) return true;
          break;
        }
        nf += df; nr += dr;
      }
    }
  }
  return false;
}

export const kingSquare = (pos, c) => pos.b.indexOf(piece('k', c));
export const inCheck = (pos) => attacked(pos, kingSquare(pos, pos.turn), other(pos.turn));

function pseudoMoves(pos) {
  const { b, turn: us } = pos, them = other(us), out = [];
  const add = (from, to, promo, flag) => out.push({ from, to, promo: promo || null, flag: flag || null });
  for (let s = 0; s < 64; s++) {
    const p = b[s];
    if (!p || colorOf(p) !== us) continue;
    const t = p.toLowerCase(), f = s & 7, r = s >> 3;
    if (t === 'p') {
      const dir = us === 'w' ? 1 : -1, startRank = us === 'w' ? 1 : 6, lastRank = us === 'w' ? 7 : 0;
      const push = (to, flag) => {
        if (to >> 3 === lastRank) for (const pr of 'qrbn') add(s, to, pr, flag);
        else add(s, to, null, flag);
      };
      const one = s + 8 * dir;
      if (!b[one]) {
        push(one);
        if (r === startRank && !b[one + 8 * dir]) add(s, one + 8 * dir, null, 'dp');
      }
      for (const df of [-1, 1]) {
        const nf = f + df;
        if (nf < 0 || nf > 7) continue;
        const to = (r + dir) * 8 + nf;
        if (b[to] && colorOf(b[to]) === them) push(to);
        else if (to === pos.ep) add(s, to, null, 'ep');
      }
    } else if (t === 'n' || t === 'k') {
      for (const [df, dr] of t === 'n' ? KNIGHT : KING) {
        const nf = f + df, nr = r + dr;
        if (nf < 0 || nf > 7 || nr < 0 || nr > 7) continue;
        const to = nr * 8 + nf;
        if (!b[to] || colorOf(b[to]) === them) add(s, to);
      }
      if (t === 'k') {
        const base = us === 'w' ? 0 : 56;
        if (s === base + 4 && !attacked(pos, s, them)) {
          const K = us === 'w' ? 'K' : 'k', Q = us === 'w' ? 'Q' : 'q', R = piece('r', us);
          if (pos.castle.includes(K) && !b[base + 5] && !b[base + 6] && b[base + 7] === R
              && !attacked(pos, base + 5, them) && !attacked(pos, base + 6, them)) add(s, base + 6, null, 'castle');
          if (pos.castle.includes(Q) && !b[base + 3] && !b[base + 2] && !b[base + 1] && b[base] === R
              && !attacked(pos, base + 3, them) && !attacked(pos, base + 2, them)) add(s, base + 2, null, 'castle');
        }
      }
    } else {
      const dirs = t === 'b' ? DIAG : t === 'r' ? ORTH : DIAG.concat(ORTH);
      for (const [df, dr] of dirs) {
        let nf = f + df, nr = r + dr;
        while (nf >= 0 && nf < 8 && nr >= 0 && nr < 8) {
          const to = nr * 8 + nf;
          if (!b[to]) add(s, to);
          else { if (colorOf(b[to]) === them) add(s, to); break; }
          nf += df; nr += dr;
        }
      }
    }
  }
  return out;
}

export function makeMove(pos, m) {
  const b = pos.b.slice(), us = pos.turn;
  const p = b[m.from], t = p.toLowerCase();
  const capture = b[m.to] || m.flag === 'ep';
  let castle = pos.castle;
  b[m.to] = m.promo ? piece(m.promo, us) : p;
  b[m.from] = null;
  if (m.flag === 'ep') b[m.to + (us === 'w' ? -8 : 8)] = null;
  if (m.flag === 'castle') {
    const base = us === 'w' ? 0 : 56;
    if (m.to === base + 6) { b[base + 5] = b[base + 7]; b[base + 7] = null; }
    else { b[base + 3] = b[base]; b[base] = null; }
  }
  if (t === 'k') castle = castle.replace(us === 'w' ? /[KQ]/g : /[kq]/g, '');
  for (const [sq, flag] of [[0, 'Q'], [7, 'K'], [56, 'q'], [63, 'k']]) {
    if (m.from === sq || m.to === sq) castle = castle.replace(flag, '');
  }
  return {
    b, turn: other(us), castle,
    ep: m.flag === 'dp' ? (m.from + m.to) >> 1 : -1,
    half: t === 'p' || capture ? 0 : pos.half + 1,
    full: pos.full + (us === 'b' ? 1 : 0),
  };
}

export function legalMoves(pos) {
  const us = pos.turn;
  return pseudoMoves(pos).filter((m) => {
    const n = makeMove(pos, m);
    return !attacked(n, kingSquare(n, us), other(us));
  });
}

export const moveToUci = (m) => sqName(m.from) + sqName(m.to) + (m.promo || '');

export function uciToMove(pos, uci) {
  return legalMoves(pos).find((m) => moveToUci(m) === uci) || null;
}

export function moveToSan(pos, m) {
  const p = pos.b[m.from], t = p.toLowerCase();
  let san;
  if (m.flag === 'castle') san = m.to > m.from ? 'O-O' : 'O-O-O';
  else {
    const cap = pos.b[m.to] || m.flag === 'ep';
    const dest = sqName(m.to);
    if (t === 'p') san = (cap ? FILES[m.from & 7] + 'x' : '') + dest + (m.promo ? '=' + m.promo.toUpperCase() : '');
    else {
      const rivals = legalMoves(pos).filter((o) => o.to === m.to && o.from !== m.from && pos.b[o.from] === p);
      let dis = '';
      if (rivals.length) {
        if (!rivals.some((o) => (o.from & 7) === (m.from & 7))) dis = FILES[m.from & 7];
        else if (!rivals.some((o) => o.from >> 3 === m.from >> 3)) dis = String((m.from >> 3) + 1);
        else dis = sqName(m.from);
      }
      san = t.toUpperCase() + dis + (cap ? 'x' : '') + dest;
    }
  }
  const n = makeMove(pos, m);
  if (inCheck(n)) san += legalMoves(n).length ? '+' : '#';
  return san;
}

function insufficient(pos) {
  const rest = pos.b.filter((p) => p && p.toLowerCase() !== 'k').map((p) => p.toLowerCase());
  if (rest.length === 0) return true;
  if (rest.length === 1 && 'bn'.includes(rest[0])) return true;
  return false;
}

// `counts` is a Map(posKey -> occurrences) maintained by the caller.
export function gameStatus(pos, counts) {
  const moves = legalMoves(pos);
  if (!moves.length) {
    return inCheck(pos)
      ? { over: true, result: pos.turn === 'w' ? '0-1' : '1-0', reason: 'checkmate' }
      : { over: true, result: '1/2-1/2', reason: 'stalemate' };
  }
  if (insufficient(pos)) return { over: true, result: '1/2-1/2', reason: 'insufficient material' };
  if (pos.half >= 100) return { over: true, result: '1/2-1/2', reason: 'fifty-move rule' };
  if (counts && (counts.get(posKey(pos)) || 0) >= 3) return { over: true, result: '1/2-1/2', reason: 'threefold repetition' };
  return { over: false };
}

export function perft(pos, depth) {
  if (depth === 0) return 1;
  const moves = legalMoves(pos);
  if (depth === 1) return moves.length;
  let n = 0;
  for (const m of moves) n += perft(makeMove(pos, m), depth - 1);
  return n;
}
