import { START_FEN, parseFEN, toFEN, legalMoves, makeMove, moveToSan, moveToUci, uciToMove, gameStatus, posKey, sqName } from './chess.js';
import { UCIEngine, clip } from './engine.js';
import { HookProfiler, Profile, profileLabel } from './hook.js';
import { Bait } from './bait.js';

const $ = (id) => document.getElementById(id);
const ENGINE_URL = './engine/stockfish-19-lite.js';
const GLYPH = { K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙', k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟' };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const gauss = () => Math.sqrt(-2 * Math.log(1 - Math.random())) * Math.cos(2 * Math.PI * Math.random());
const params = new URLSearchParams(location.search);

const S = {
  fm: null, sf: null, bait: null, hook: new HookProfiler(), token: 0,
  pos: null, counts: new Map(), sans: [], lastMove: null, decision: null, losses: [],
  fmColor: 'w', awaiting: null, selected: null, score: { fm: 0, opp: 0, draw: 0 }, gameNo: 0, status: '',
};

// ---------------------------------------------------------------- engines
async function ensureEngines(needSf) {
  if (!S.fm) {
    setStatus('Loading Fischer Man engine (WASM)...');
    S.fm = await new UCIEngine(ENGINE_URL, 'Fischer Man').init();
    S.bait = new Bait(S.fm);
  }
  if (needSf && !S.sf) {
    setStatus('Loading Stockfish opponent...');
    S.sf = await new UCIEngine(ENGINE_URL, 'Stockfish').init();
  }
  $('engine-info').textContent = `${S.fm.name} - isolated: ${self.crossOriginIsolated ? 'yes' : 'NO (reload page)'} - native Fischer options: ${S.fm.has('OpponentMode') ? 'yes' : 'no (browser port uses the JS bias)'}`;
}

// ---------------------------------------------------------------- UI
function buildBoard() {
  const el = $('board');
  el.innerHTML = '';
  for (let i = 0; i < 64; i++) {
    const d = document.createElement('div');
    d.className = 'sq';
    d.addEventListener('click', () => onSquare(+d.dataset.sq));
    el.appendChild(d);
  }
}

function renderBoard() {
  const flip = S.fmColor === 'b' && $('mode').value === 'human-vs-fm' ? false : S.fmColor === 'b';
  const squares = $('board').children;
  const legalTargets = new Set();
  if (S.awaiting && S.selected !== null) legalMoves(S.pos).filter((m) => m.from === S.selected).forEach((m) => legalTargets.add(m.to));
  for (let i = 0; i < 64; i++) {
    const rank = flip ? i >> 3 : 7 - (i >> 3), file = flip ? 7 - (i & 7) : i & 7, sq = rank * 8 + file;
    const d = squares[i], p = S.pos.b[sq];
    d.dataset.sq = sq;
    d.className = 'sq ' + ((rank + file) % 2 === 0 ? 'dark' : 'light')
      + (S.lastMove && (S.lastMove.from === sq || S.lastMove.to === sq) ? ' last' : '')
      + (S.selected === sq ? ' sel' : '') + (legalTargets.has(sq) ? ' target' : '');
    d.textContent = p ? GLYPH[p] : '';
    d.classList.toggle('wp', !!p && p === p.toUpperCase());
    d.dataset.label = (i >> 3 === 7 ? 'abcdefgh'[file] : '') + ((i & 7) === 0 ? rank + 1 : '');
  }
}

const bar = (v, n = 20) => '█'.repeat(Math.round(v * n)) + '░'.repeat(n - Math.round(v * n));
const spark = (a) => a.map((v) => '▁▂▃▄▅▆▇█'[Math.min(7, Math.round(Math.min(v, 200) / 200 * 7))]).join('') || '-';

function renderPanels() {
  const h = S.hook.current;
  $('hook').innerHTML = `
    <div class="prof ${h.profile}">${profileLabel(h.profile)}</div>
    <span class="dim">${h.locked ? 'LOCKED' : 'tracking...'}</span>
    <div class="mono">${bar(h.confidence)} ${(h.confidence * 100).toFixed(0)}%</div>
    <div class="mono">ACPL ${h.acpl === null ? '-' : h.acpl.toFixed(1)} &nbsp; clock CV ${h.timeCv === null ? '-' : h.timeCv.toFixed(2)} &nbsp; top-1 ${h.top1Rate === null ? '-' : (h.top1Rate * 100).toFixed(0) + '%'}</div>
    <div class="mono cyan">${spark(S.losses)} ${S.losses.map((v) => v.toFixed(0)).join(' ')}</div>
    <div class="dim">${h.reason}</div>
    ${h.alerts.map((a) => `<div class="alert">!! ${a}</div>`).join('')}`;
  const d = S.decision;
  if (!d) $('bait').innerHTML = '<span class="dim">Waiting for The Fischer Man to move...</span>';
  else {
    $('bait').innerHTML = `<div class="dim">OpponentMode=${d.mode} MultiPV=${d.multipv}</div>
      <table><tr><th></th><th>Move</th><th>Eval</th><th>Trap</th><th>EV</th><th>P(err)</th><th>Notes</th></tr>
      ${d.candidates.map((c) => `<tr class="${c.san === d.san ? 'pick' : ''}"><td>${c.san === d.san ? '▶' : ''}</td><td>${c.san}</td><td>${c.objective.toFixed(0)}</td><td>${c.trap.toFixed(0)}</td><td>${c.ev.toFixed(0)}</td><td>${c.replies.length ? (c.pErr * 100).toFixed(0) + '%' : '-'}</td><td class="dim">${c.bestReply ? 'best reply ' + c.bestReply + ' ' + (c.pBest * 100).toFixed(0) + '% ' : ''}${c.notes.join(', ')}</td></tr>`).join('')}
      </table><div class="good">→ ${d.san}: ${d.reason}</div>`;
  }
  let moves = '';
  S.sans.forEach((s, i) => { moves += (i % 2 === 0 ? `${i / 2 + 1}. ` : '') + s + ' '; });
  $('moves').textContent = moves || '(no moves yet)';
  const sc = S.score;
  $('score').textContent = `Fischer Man ${sc.fm} - ${sc.opp} ${$('mode').value === 'fm-vs-sf' ? 'Stockfish' : 'Human'}  (draws ${sc.draw})`;
  $('status').textContent = S.status;
  renderBoard();
}

function setStatus(t) { S.status = t; $('status').textContent = t; }

// ---------------------------------------------------------------- game flow
function applyMove(m) {
  S.sans.push(moveToSan(S.pos, m));
  S.pos = makeMove(S.pos, m);
  S.lastMove = m;
  const k = posKey(S.pos);
  S.counts.set(k, (S.counts.get(k) || 0) + 1);
  renderPanels();
}

function onSquare(sq) {
  if (!S.awaiting) return;
  const p = S.pos.b[sq], mine = p && (p === p.toUpperCase() ? 'w' : 'b') === S.pos.turn;
  if (S.selected !== null) {
    const m = legalMoves(S.pos).find((x) => x.from === S.selected && x.to === sq && (!x.promo || x.promo === 'q'));
    if (m) { const done = S.awaiting; S.awaiting = null; S.selected = null; done(m); return; }
  }
  S.selected = mine ? sq : null;
  renderBoard();
}

async function fmTurn(opp) {
  setStatus('The Fischer Man is thinking...');
  const t = +$('think').value, analysis = await S.bait.analyseRoot(S.pos, t, 5);
  if (!analysis) throw new Error('engine returned nothing');
  if (opp.expectedCp !== null && opp.uci) {
    const loss = Math.max(0, clip(analysis.root.cp) - clip(opp.expectedCp));
    S.hook.record(loss, opp.seconds, opp.uci === opp.expectedReply);
    S.losses = S.hook.window.map((s) => s.cpLoss);
  }
  const forced = $('force').value;
  const profile = forced === 'auto' ? S.hook.current.profile : Profile[forced];
  const h = S.hook.current;
  const d = await S.bait.choose(S.pos, analysis, profile, {
    confidence: h.confidence, acpl: h.acpl, replyMs: Math.max(80, t * 0.5), aggression: +$('aggr').value,
  });
  S.decision = d;
  applyMove(d.move);
  opp.expectedCp = d.expectedCp; opp.expectedReply = d.expectedReply; opp.uci = null;
}

async function sfTurn(opp) {
  setStatus('Stockfish is thinking...');
  const t0 = performance.now(), ms = +$('sfms').value;
  S.sf.setStrength(+$('elo').value || null);
  const r = await S.sf.go(toFEN(S.pos), { movetime: ms, multipv: 1 });
  let seconds = (performance.now() - t0) / 1000;
  if ($('fakeclock').checked) seconds = Math.exp(1.4 + 0.75 * gauss());   // pretend to be a human on the clock
  const m = uciToMove(S.pos, r.best);
  if (!m) throw new Error(`Stockfish returned unusable move ${r.best}`);
  opp.uci = r.best; opp.seconds = seconds;
  applyMove(m);
}

function humanTurn(opp) {
  setStatus('Your move - click a piece, then a square.');
  const t0 = performance.now();
  renderBoard();
  return new Promise((resolve) => { S.awaiting = resolve; }).then((m) => {
    opp.uci = moveToUci(m); opp.seconds = (performance.now() - t0) / 1000;
    applyMove(m);
  });
}

async function playGame() {
  const token = ++S.token;
  const mode = $('mode').value, colorPref = $('color').value;
  S.gameNo++;
  S.fmColor = colorPref === 'alt' ? (S.gameNo % 2 ? 'w' : 'b') : colorPref;
  try {
    await ensureEngines(mode === 'fm-vs-sf');
  } catch (e) { setStatus(`Engine failed to start: ${e.message}. Is the page cross-origin isolated? Try a reload.`); return; }
  Object.assign(S, { pos: parseFEN(START_FEN), counts: new Map([[posKey(parseFEN(START_FEN)), 1]]), sans: [], lastMove: null, decision: null, losses: [], awaiting: null, selected: null });
  S.hook.reset();
  S.fm.send('ucinewgame'); S.sf?.send('ucinewgame');
  const opp = { expectedCp: null, expectedReply: null, uci: null, seconds: null };
  const maxPlies = +$('maxplies').value;
  renderPanels();
  let st;
  try {
    while (token === S.token) {
      st = gameStatus(S.pos, S.counts);
      if (st.over) break;
      if (S.sans.length >= maxPlies) { st = { over: true, result: '1/2-1/2', reason: 'move limit' }; break; }
      if (S.pos.turn === S.fmColor) await fmTurn(opp);
      else if (mode === 'fm-vs-sf') await sfTurn(opp);
      else await humanTurn(opp);
      await sleep(30);
    }
  } catch (e) { setStatus(`Error: ${e.message}`); console.error(e); return; }
  if (token !== S.token || !st) return;
  const fmWon = (st.result === '1-0' && S.fmColor === 'w') || (st.result === '0-1' && S.fmColor === 'b');
  const oppWon = st.result !== '1/2-1/2' && !fmWon;
  S.score[fmWon ? 'fm' : oppWon ? 'opp' : 'draw']++;
  setStatus(`Game over: ${st.result} (${st.reason}). Final read: ${profileLabel(S.hook.current.profile)}.`);
  renderPanels();
  window.__fischerResult = { result: st.result, reason: st.reason, plies: S.sans.length, sans: S.sans, hook: S.hook.current, decisions: S.decision?.mode };
  if ($('auto').checked) { await sleep(1500); if (token === S.token) playGame(); }
}

function stop() { S.token++; S.awaiting = null; setStatus('Stopped.'); }

// ---------------------------------------------------------------- init
function syncControls() {
  const vs = $('mode').value === 'fm-vs-sf';
  document.querySelectorAll('.sf-only').forEach((e) => { e.style.display = vs ? '' : 'none'; });
  $('elo-val').textContent = +$('elo').value ? $('elo').value : 'full';
  $('think-val').textContent = `${$('think').value} ms`;
  $('sfms-val').textContent = `${$('sfms').value} ms`;
  $('aggr-val').textContent = $('aggr').value;
}

function init() {
  buildBoard();
  S.pos = parseFEN(START_FEN);
  renderPanels();
  document.querySelectorAll('input,select').forEach((e) => e.addEventListener('input', syncControls));
  $('start').addEventListener('click', () => { stop(); playGame(); });
  $('stop').addEventListener('click', stop);
  for (const [k, id] of [['think', 'think'], ['sf', 'elo'], ['sfms', 'sfms'], ['plies', 'maxplies'], ['mode', 'mode'], ['color', 'color']]) {
    if (!params.has(k)) continue;
    const el = $(id), v = params.get(k);
    if (el.tagName === 'SELECT' && ![...el.options].some((o) => (o.value || o.text) === v)) el.add(new Option(v, v));
    el.value = v;
  }
  if (params.get('fake') === '1') $('fakeclock').checked = true;
  syncControls();
  if (!self.crossOriginIsolated) setStatus('Note: engine needs cross-origin isolation. If nothing loads, reload once (the service worker enables it).');
  if (params.get('auto') === '1') playGame();
}

window.__fischer = S;
init();
