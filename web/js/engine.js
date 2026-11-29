// UCI wrapper around the Stockfish.js worker. Scores are for the side to move.
export const MATE_CP = 3000;
export const clip = (cp, lim = 1000) => Math.max(-lim, Math.min(lim, cp));

export class UCIEngine {
  constructor(url, label = 'engine') {
    this.url = url;
    this.label = label;
    this.options = new Map();
    this.listeners = new Set();
    this.name = label;
  }

  async init({ threads = 1, hash = 32 } = {}) {
    this.worker = new Worker(this.url);
    this.worker.onerror = (e) => this.listeners.forEach((l) => l({ error: e.message || 'worker error' }));
    this.worker.onmessage = (e) => {
      const line = typeof e.data === 'string' ? e.data : null;
      if (line !== null) this.listeners.forEach((l) => l(line));
    };
    this.send('uci');
    await this.until((l) => {
      let m;
      if ((m = /^id name (.+)/.exec(l))) this.name = m[1];
      if ((m = /^option name (.+?) type (\w+)/.exec(l))) this.options.set(m[1], m[2]);
      return l === 'uciok';
    }, 60000);
    if (this.options.has('Threads')) this.send(`setoption name Threads value ${threads}`);
    if (this.options.has('Hash')) this.send(`setoption name Hash value ${hash}`);
    await this.ready();
    return this;
  }

  send(cmd) { this.worker.postMessage(cmd); }

  until(pred, timeout = 120000) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.listeners.delete(fn); reject(new Error(`${this.label}: timeout`)); }, timeout);
      const fn = (l) => {
        if (typeof l === 'object') { clearTimeout(timer); this.listeners.delete(fn); reject(new Error(l.error)); return; }
        if (pred(l)) { clearTimeout(timer); this.listeners.delete(fn); resolve(l); }
      };
      this.listeners.add(fn);
    });
  }

  async ready() { this.send('isready'); await this.until((l) => l === 'readyok', 60000); }
  has(opt) { return this.options.has(opt); }
  setOption(name, value) { if (this.has(name)) this.send(`setoption name ${name} value ${value}`); }

  // Limit strength (Stockfish opponent). elo = null -> full strength.
  setStrength(elo) {
    if (!elo) { this.setOption('UCI_LimitStrength', 'false'); this.setOption('Skill Level', 20); return; }
    this.setOption('UCI_LimitStrength', 'true');
    this.setOption('UCI_Elo', Math.max(1320, Math.min(3190, elo)));
  }

  // Search `fen` for `movetime` ms. Returns { best, lines:[{move,cp,mate,depth,pv}] } best-first.
  async go(fen, { movetime = 300, multipv = 1 } = {}) {
    const infos = new Map();
    const off = (l) => {
      if (typeof l !== 'string' || !l.startsWith('info') || !l.includes(' pv ')) return;
      const mpv = +((/ multipv (\d+)/.exec(l) || [])[1] || 1);
      const depth = +((/ depth (\d+)/.exec(l) || [])[1] || 0);
      const sc = / score (cp|mate) (-?\d+)/.exec(l);
      if (!sc) return;
      const pv = l.split(' pv ')[1].trim().split(/\s+/);
      let cp = +sc[2], mate = null;
      if (sc[1] === 'mate') { mate = cp; cp = (MATE_CP - Math.abs(mate)) * (mate > 0 ? 1 : -1); }
      infos.set(mpv, { move: pv[0], cp, mate, depth, pv });
    };
    this.listeners.add(off);
    this.setOption('MultiPV', Math.max(1, multipv));
    this.send(`position fen ${fen}`);
    this.send(`go movetime ${Math.max(20, Math.round(movetime))}`);
    const done = await this.until((l) => typeof l === 'string' && l.startsWith('bestmove'), movetime + 60000);
    this.listeners.delete(off);
    const lines = [...infos.entries()].sort((a, b) => a[0] - b[0]).map(([, v]) => v);
    return { best: done.split(/\s+/)[1], lines };
  }

  quit() { try { this.send('quit'); } catch { /* ignore */ } this.worker?.terminate(); }
}
