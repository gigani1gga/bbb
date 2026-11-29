"""Central tunables for The Fischer Man.

Everything a user might reasonably want to tweak lives here as a dataclass so
the other modules stay free of magic numbers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
MODELS_DIR = ROOT / "models"
ENGINE_DIR = ROOT / "engine"

# Score used when a mate is found, so mate scores can live on the centipawn axis.
MATE_CP = 3000
# Centipawn values are clipped to this range before any averaging / differencing.
CP_CLIP = 1000


@dataclass(slots=True)
class SearchBudget:
    """Seconds of engine time per search; scale them all with `--think`."""

    pure: float = 0.5        # pure-Stockfish analysis of the current position (also feeds ACPL)
    biased: float = 0.7      # Fischer-biased candidate search (OpponentMode=GM / NOOB)
    reply: float = 0.25      # per-candidate analysis of the opponent's replies
    sim: float = 0.15        # simulated opponent (--sim)

    def scaled(self, factor: float) -> "SearchBudget":
        return SearchBudget(self.pure * factor, self.biased * factor, self.reply * factor, self.sim * factor)


@dataclass(slots=True)
class HookConfig:
    """Thresholds for the real-time opponent profiler (see hook_profiler.py)."""

    window: int = 10                 # rolling window of opponent moves
    min_samples: int = 3             # moves needed before leaving UNKNOWN
    cp_loss_cap: float = 500.0       # one blunder cannot dominate ACPL
    noob_acpl: float = 80.0          # ACPL above this        -> NOOB
    human_acpl_low: float = 10.0     # ACPL in [low, high]    -> GM / HUMAN
    human_acpl_high: float = 40.0
    bot_acpl: float = 10.0           # ACPL below this + flat clock -> BOT
    flat_cv: float = 0.20            # move-time coefficient of variation below this = "flat"
    human_cv: float = 0.35           # ... above this = human-like variance
    min_time_samples: int = 4        # clock readings needed to judge variance
    min_move_seconds: float = 0.05   # ignore pre-moves / zero readings
    lock_after: int = 3              # consecutive identical verdicts needed to lock
    lock_confidence: float = 0.50
    unlock_after: int = 4            # consecutive contradicting verdicts needed to unlock
    # mid-game cheat detection ------------------------------------------------
    cheat_run: int = 6               # last N moves ...
    cheat_cp_loss: float = 8.0       # ... all within this many cp of perfect ...
    cheat_prior_acpl: float = 22.0   # ... after previously playing at least this loosely
    cheat_min_prior: int = 6


@dataclass(slots=True)
class BaitConfig:
    """Parameters of the expected-value trap selector (see bait_selector.py)."""

    multipv: int = 4                 # candidate moves requested from the engine (GM mode)
    window_cp: int = 40              # candidates must be within this of the best move
    reply_k: int = 4                 # opponent replies analysed per candidate
    trap_weight: float = 0.55        # lambda: weight of the human-likeness EV vs objective eval
    error_threshold_cp: int = 30     # a reply "errs" if it costs the opponent this much
    noob_multipv: int = 5
    noob_window_cp: int = 70
    queen_trade_penalty_cp: int = 60
    queen_trade_allowed_above_cp: int = 300   # simplify freely when this far ahead
    book_min_hits: int = 2           # Tackle Box needs this many samples to influence the model
    book_max_weight: float = 0.6


@dataclass(slots=True)
class Settings:
    budget: SearchBudget = field(default_factory=SearchBudget)
    hook: HookConfig = field(default_factory=HookConfig)
    bait: BaitConfig = field(default_factory=BaitConfig)
    threads: int = 1
    hash_mb: int = 64
