"""The Hook - real-time opponent profiler.

Tracks a rolling window of the opponent's last moves and classifies them as

    NOOB    ACPL > 80
    HUMAN   ACPL 10-40 (we widen it to 10-80, with falling confidence) and a
            human-looking clock (move-time coefficient of variation >= 0.35)
    BOT     ACPL < 10 with a flat clock (CV < 0.20), or a near-perfect
            top-engine-move match rate when no clock is available

and *locks on* once the same verdict has been reached several times in a row.
A lock is only released by sustained contradicting evidence - or immediately by
the mid-game cheat detector, which flips a locked HUMAN to BOT when a loose
player suddenly starts playing like an engine.

This module has no third-party dependencies and never touches the board; it is
fed (centipawn loss, seconds spent, matched-engine-move) triples by main.py.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

from config import HookConfig


class Profile(str, Enum):
    UNKNOWN = "UNKNOWN"
    NOOB = "NOOB"
    HUMAN = "HUMAN"   # shown as "GM / HUMAN"
    BOT = "BOT"

    @property
    def label(self) -> str:
        return "GM / HUMAN" if self is Profile.HUMAN else self.value

    @property
    def engine_mode(self) -> str:
        """Value for the engine's OpponentMode option."""
        return {Profile.NOOB: "NOOB", Profile.BOT: "BOT"}.get(self, "GM")


@dataclass(slots=True)
class MoveSample:
    cp_loss: float
    seconds: float | None = None
    top1: bool | None = None      # did the opponent play our engine's first choice?
    ply: int | None = None


@dataclass(slots=True)
class Classification:
    profile: Profile = Profile.UNKNOWN
    raw_profile: Profile = Profile.UNKNOWN   # verdict of the latest window, before locking
    confidence: float = 0.0
    acpl: float | None = None
    time_cv: float | None = None
    top1_rate: float | None = None
    samples: int = 0
    locked: bool = False
    cheat_suspected: bool = False
    reason: str = "waiting for opponent moves"
    alerts: list[str] = field(default_factory=list)


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


class HookProfiler:
    """Rolling-window opponent classifier with hysteresis."""

    def __init__(self, cfg: HookConfig | None = None) -> None:
        self.cfg = cfg or HookConfig()
        self.reset()

    # ------------------------------------------------------------------ state
    def reset(self) -> None:
        self.window: deque[MoveSample] = deque(maxlen=self.cfg.window)
        self.history: list[MoveSample] = []
        self._locked: Profile | None = None
        self._candidate: Profile = Profile.UNKNOWN
        self._streak = 0
        self._contradict = 0
        self._contradict_profile: Profile = Profile.UNKNOWN
        self._cheat = False
        self.alerts: list[str] = []
        self.current = Classification()

    @property
    def classification(self) -> Classification:
        return self.current

    # --------------------------------------------------------------- feeding
    def record(
        self,
        cp_loss: float,
        seconds: float | None = None,
        top1: bool | None = None,
        ply: int | None = None,
    ) -> Classification:
        """Add one opponent move and return the updated classification."""
        sample = MoveSample(
            cp_loss=max(0.0, min(float(cp_loss), self.cfg.cp_loss_cap)),
            seconds=seconds if seconds is not None and seconds >= self.cfg.min_move_seconds else None,
            top1=top1,
            ply=ply,
        )
        self.window.append(sample)
        self.history.append(sample)
        self.current = self._update()
        return self.current

    # ------------------------------------------------------------- statistics
    def _stats(self, samples: list[MoveSample]) -> tuple[float, float | None, float | None]:
        acpl = statistics.fmean(s.cp_loss for s in samples)
        times = [s.seconds for s in samples if s.seconds is not None]
        cv: float | None = None
        if len(times) >= self.cfg.min_time_samples:
            mean = statistics.fmean(times)
            cv = statistics.pstdev(times) / mean if mean > 0 else None
        tops = [s.top1 for s in samples if s.top1 is not None]
        top1_rate = sum(tops) / len(tops) if tops else None
        return acpl, cv, top1_rate

    # ---------------------------------------------------------- classification
    def _raw(self, acpl: float, cv: float | None, top1: float | None, n: int) -> tuple[Profile, float, str]:
        c = self.cfg
        if n < c.min_samples:
            return Profile.UNKNOWN, 0.0, f"need {c.min_samples - n} more move(s)"

        # Fewer samples -> less trust, saturating at half a window.
        trust = 0.5 + 0.5 * _clip01(n / max(1, c.window // 2))
        flat = cv is not None and cv < c.flat_cv
        varied = cv is not None and cv >= c.human_cv
        n_top = n  # top-1 evidence is only meaningful with enough moves

        if acpl > c.noob_acpl:
            base = 0.55 + 0.45 * _clip01((acpl - c.noob_acpl) / 120.0)
            return Profile.NOOB, base * trust, f"ACPL {acpl:.0f} > {c.noob_acpl:.0f}"

        if acpl < c.bot_acpl:
            engine_clock = flat
            engine_match = top1 is not None and n_top >= 6 and top1 >= 0.9 and acpl < 5
            if engine_clock or engine_match:
                base = 0.55 + (0.25 if engine_clock else 0.0) + (0.15 if engine_match else 0.0)
                base += 0.05 * _clip01((c.bot_acpl - acpl) / c.bot_acpl)
                why = "flat clock" if engine_clock else "top-engine match"
                return Profile.BOT, _clip01(base) * trust, f"ACPL {acpl:.1f} < {c.bot_acpl:.0f} + {why}"
            conf = 0.45 + (0.15 if varied else 0.0)
            return Profile.HUMAN, conf * trust, f"ACPL {acpl:.1f} but human clock - strong player"

        if acpl <= c.human_acpl_high:
            conf = 0.60 + (0.25 if varied else 0.0) - (0.10 if flat else 0.0)
            conf += 0.10 * (1 - abs(acpl - 25.0) / 15.0 if abs(acpl - 25.0) < 15 else 0.0)
            return Profile.HUMAN, _clip01(conf) * trust, f"ACPL {acpl:.0f} in human band"

        # 40 < ACPL <= 80: a club player. Still human, but we are less sure.
        conf = 0.60 - 0.30 * (acpl - c.human_acpl_high) / (c.noob_acpl - c.human_acpl_high)
        return Profile.HUMAN, _clip01(conf) * trust, f"ACPL {acpl:.0f}: club-level human"

    def _detect_cheat(self) -> str | None:
        c = self.cfg
        if len(self.history) < c.cheat_run + c.cheat_min_prior:
            return None
        recent = self.history[-c.cheat_run:]
        prior = self.history[: -c.cheat_run]
        if any(s.cp_loss > c.cheat_cp_loss for s in recent):
            return None
        prior_acpl = statistics.fmean(s.cp_loss for s in prior[-self.cfg.window:])
        if prior_acpl < c.cheat_prior_acpl:
            return None
        _, cv, top1 = self._stats(recent)
        flat = cv is not None and cv < c.flat_cv
        matched = top1 is not None and top1 >= 0.8
        if flat or matched or cv is None:
            return (
                f"engine assistance suspected: last {c.cheat_run} moves within {c.cheat_cp_loss:.0f}cp "
                f"of perfect after an ACPL of {prior_acpl:.0f}"
            )
        return None

    def _update(self) -> Classification:
        c = self.cfg
        window = list(self.window)
        acpl, cv, top1 = self._stats(window)
        raw, conf, reason = self._raw(acpl, cv, top1, len(window))

        # ---- lock / unlock logic (hysteresis) --------------------------------
        if self._locked is None:
            if raw is not Profile.UNKNOWN and raw is self._candidate:
                self._streak += 1
            else:
                self._candidate, self._streak = raw, 1 if raw is not Profile.UNKNOWN else 0
            if self._streak >= c.lock_after and conf >= c.lock_confidence:
                self._locked = raw
                self._contradict = 0
        else:
            if raw is self._locked or raw is Profile.UNKNOWN:
                self._contradict = 0
            else:
                if raw is self._contradict_profile:
                    self._contradict += 1
                else:
                    self._contradict_profile, self._contradict = raw, 1
                if self._contradict >= c.unlock_after and conf >= c.lock_confidence:
                    self._locked = raw
                    self._contradict = 0
                    self._cheat = False

        # ---- mid-game cheat detection -----------------------------------------
        cheat_msg = self._detect_cheat()
        if cheat_msg and not self._cheat:
            self._cheat = True
            self._locked = Profile.BOT
            self.alerts.append(cheat_msg)
            reason = cheat_msg
            conf = max(conf, 0.85)
            raw = Profile.BOT
        elif self._cheat and self._locked is Profile.BOT:
            reason = "engine assistance suspected (still locked on BOT)"
            conf = max(conf, 0.85)

        profile = self._locked if self._locked is not None else raw
        if self._locked is None and conf < 0.35:
            profile = Profile.UNKNOWN if raw is Profile.UNKNOWN else raw
        if self._locked is not None and raw is not self._locked and not self._cheat:
            # show the lock's confidence, discounted by how much the window disagrees
            conf = max(0.4, conf * 0.6)
        return Classification(
            profile=profile,
            raw_profile=raw,
            confidence=_clip01(conf),
            acpl=acpl,
            time_cv=cv,
            top1_rate=top1,
            samples=len(window),
            locked=self._locked is not None,
            cheat_suspected=self._cheat,
            reason=reason,
            alerts=list(self.alerts),
        )
