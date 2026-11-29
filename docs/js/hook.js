// The Hook: rolling-window opponent profiler (port of hook_profiler.py).
export const Profile = { UNKNOWN: 'UNKNOWN', NOOB: 'NOOB', HUMAN: 'HUMAN', BOT: 'BOT' };
export const profileLabel = (p) => (p === Profile.HUMAN ? 'GM / HUMAN' : p);

export const DEFAULTS = {
  window: 10, minSamples: 3, cpLossCap: 500, noobAcpl: 80, humanAcplHigh: 40, botAcpl: 10,
  flatCv: 0.2, humanCv: 0.35, minTimeSamples: 4, minMoveSeconds: 0.05,
  lockAfter: 3, lockConfidence: 0.5, unlockAfter: 4,
  cheatRun: 6, cheatCpLoss: 8, cheatPriorAcpl: 22, cheatMinPrior: 6,
};

const mean = (a) => a.reduce((x, y) => x + y, 0) / a.length;
const pstdev = (a) => { const m = mean(a); return Math.sqrt(mean(a.map((x) => (x - m) ** 2))); };
const clip01 = (x) => Math.max(0, Math.min(1, x));

export class HookProfiler {
  constructor(cfg = {}) { this.cfg = { ...DEFAULTS, ...cfg }; this.reset(); }

  reset() {
    this.window = []; this.history = []; this.locked = null; this.candidate = Profile.UNKNOWN;
    this.streak = 0; this.contradict = 0; this.contradictProfile = Profile.UNKNOWN;
    this.cheat = false; this.alerts = [];
    this.current = { profile: Profile.UNKNOWN, rawProfile: Profile.UNKNOWN, confidence: 0, acpl: null, timeCv: null, top1Rate: null, samples: 0, locked: false, cheatSuspected: false, reason: 'waiting for opponent moves', alerts: [] };
  }

  record(cpLoss, seconds = null, top1 = null) {
    const c = this.cfg;
    const s = { cpLoss: Math.max(0, Math.min(cpLoss, c.cpLossCap)), seconds: seconds !== null && seconds >= c.minMoveSeconds ? seconds : null, top1 };
    this.window.push(s); if (this.window.length > c.window) this.window.shift();
    this.history.push(s);
    this.current = this.update();
    return this.current;
  }

  stats(samples) {
    const acpl = mean(samples.map((s) => s.cpLoss));
    const times = samples.filter((s) => s.seconds !== null).map((s) => s.seconds);
    let cv = null;
    if (times.length >= this.cfg.minTimeSamples) { const m = mean(times); cv = m > 0 ? pstdev(times) / m : null; }
    const tops = samples.filter((s) => s.top1 !== null).map((s) => (s.top1 ? 1 : 0));
    return [acpl, cv, tops.length ? mean(tops) : null];
  }

  raw(acpl, cv, top1, n) {
    const c = this.cfg;
    if (n < c.minSamples) return [Profile.UNKNOWN, 0, `need ${c.minSamples - n} more move(s)`];
    const trust = 0.5 + 0.5 * clip01(n / Math.max(1, Math.floor(c.window / 2)));
    const flat = cv !== null && cv < c.flatCv, varied = cv !== null && cv >= c.humanCv;
    if (acpl > c.noobAcpl) return [Profile.NOOB, (0.55 + 0.45 * clip01((acpl - c.noobAcpl) / 120)) * trust, `ACPL ${acpl.toFixed(0)} > ${c.noobAcpl}`];
    if (acpl < c.botAcpl) {
      const match = top1 !== null && n >= 6 && top1 >= 0.9 && acpl < 5;
      if (flat || match) {
        const base = 0.55 + (flat ? 0.25 : 0) + (match ? 0.15 : 0) + 0.05 * clip01((c.botAcpl - acpl) / c.botAcpl);
        return [Profile.BOT, clip01(base) * trust, `ACPL ${acpl.toFixed(1)} < ${c.botAcpl} + ${flat ? 'flat clock' : 'top-engine match'}`];
      }
      return [Profile.HUMAN, (0.45 + (varied ? 0.15 : 0)) * trust, `ACPL ${acpl.toFixed(1)} but human clock - strong player`];
    }
    if (acpl <= c.humanAcplHigh) {
      let conf = 0.6 + (varied ? 0.25 : 0) - (flat ? 0.1 : 0);
      if (Math.abs(acpl - 25) < 15) conf += 0.1 * (1 - Math.abs(acpl - 25) / 15);
      return [Profile.HUMAN, clip01(conf) * trust, `ACPL ${acpl.toFixed(0)} in human band`];
    }
    return [Profile.HUMAN, clip01(0.6 - 0.3 * (acpl - c.humanAcplHigh) / (c.noobAcpl - c.humanAcplHigh)) * trust, `ACPL ${acpl.toFixed(0)}: club-level human`];
  }

  detectCheat() {
    const c = this.cfg;
    if (this.history.length < c.cheatRun + c.cheatMinPrior) return null;
    const recent = this.history.slice(-c.cheatRun), prior = this.history.slice(0, -c.cheatRun);
    if (recent.some((s) => s.cpLoss > c.cheatCpLoss)) return null;
    const priorAcpl = mean(prior.slice(-c.window).map((s) => s.cpLoss));
    if (priorAcpl < c.cheatPriorAcpl) return null;
    const [, cv, top1] = this.stats(recent);
    if ((cv !== null && cv < c.flatCv) || (top1 !== null && top1 >= 0.8) || cv === null)
      return `engine assistance suspected: last ${c.cheatRun} moves within ${c.cheatCpLoss}cp of perfect after an ACPL of ${priorAcpl.toFixed(0)}`;
    return null;
  }

  update() {
    const c = this.cfg;
    const [acpl, cv, top1] = this.stats(this.window);
    let [raw, conf, reason] = this.raw(acpl, cv, top1, this.window.length);
    if (this.locked === null) {
      if (raw !== Profile.UNKNOWN && raw === this.candidate) this.streak++;
      else { this.candidate = raw; this.streak = raw !== Profile.UNKNOWN ? 1 : 0; }
      if (this.streak >= c.lockAfter && conf >= c.lockConfidence) { this.locked = raw; this.contradict = 0; }
    } else if (raw === this.locked || raw === Profile.UNKNOWN) this.contradict = 0;
    else {
      if (raw === this.contradictProfile) this.contradict++; else { this.contradictProfile = raw; this.contradict = 1; }
      if (this.contradict >= c.unlockAfter && conf >= c.lockConfidence) { this.locked = raw; this.contradict = 0; this.cheat = false; }
    }
    const msg = this.detectCheat();
    if (msg && !this.cheat) { this.cheat = true; this.locked = Profile.BOT; this.alerts.push(msg); reason = msg; conf = Math.max(conf, 0.85); raw = Profile.BOT; }
    else if (this.cheat && this.locked === Profile.BOT) { reason = 'engine assistance suspected (still locked on BOT)'; conf = Math.max(conf, 0.85); }
    const profile = this.locked !== null ? this.locked : raw;
    if (this.locked !== null && raw !== this.locked && !this.cheat) conf = Math.max(0.4, conf * 0.6);
    return { profile, rawProfile: raw, confidence: clip01(conf), acpl, timeCv: cv, top1Rate: top1, samples: this.window.length, locked: this.locked !== null, cheatSuspected: this.cheat, reason, alerts: [...this.alerts] };
  }
}
