"""Simulated opponents for testing without a real game (``main.py --sim noob|gm|bot``).

Each simulated opponent uses the engine itself to pick a move with a
characteristic error pattern and returns a *synthetic* thinking time, so the
Hook sees realistic clocks without anyone having to wait.

    noob   mixes top-8 moves and outright random moves  -> ACPL well above 80
    gm     usually best, sometimes 2nd/3rd best         -> ACPL ~ 15-40, lognormal clock
    bot    always the best move, constant clock         -> ACPL ~ 0, flat clock
"""

from __future__ import annotations

import random
import time

import chess

from engine_wrapper import Engine
from hook_profiler import Profile


class SimOpponent:
    def __init__(self, engine: Engine, kind: Profile, seconds: float = 0.15, seed: int | None = None) -> None:
        if kind not in (Profile.NOOB, Profile.HUMAN, Profile.BOT):
            raise ValueError("kind must be NOOB, HUMAN or BOT")
        self.engine = engine
        self.kind = kind
        self.seconds = seconds
        self.rng = random.Random(seed)

    def move(self, board: chess.Board) -> tuple[chess.Move, float]:
        """Return (move, simulated seconds spent thinking)."""
        rng = self.rng
        self.engine.set_mode("BOT")
        legal = list(board.legal_moves)
        if len(legal) == 1:
            return legal[0], rng.uniform(0.4, 1.5)

        if self.kind is Profile.BOT:
            line = self.engine.analyse(board, self.seconds, multipv=1)[0]
            return line.move, 1.0 + rng.uniform(-0.02, 0.02)

        if self.kind is Profile.HUMAN:
            lines = self.engine.analyse(board, self.seconds, multipv=4)
            weights = [0.50, 0.25, 0.15, 0.10][: len(lines)]
            pick = rng.choices(lines, weights=weights)[0]
            return pick.move, rng.lognormvariate(1.4, 0.75)

        # NOOB
        if rng.random() < 0.45:
            return rng.choice(legal), rng.uniform(0.5, 4.0)
        lines = self.engine.analyse(board, self.seconds, multipv=8)
        return rng.choice(lines).move, rng.uniform(0.5, 6.0)


class StockfishOpponent:
    """A real engine as the opponent ("The Fischer Man vs Stockfish" mod).

    Strength is limited with UCI_LimitStrength/UCI_Elo (1320-3190); elo=None means
    full strength. With ``human_clock`` the reported think time is drawn from a
    lognormal distribution instead of the real (nearly constant) search time, so the
    Hook sees a human-looking clock.
    """

    def __init__(self, engine: Engine, elo: int | None = 1500, seconds: float = 0.3,
                 human_clock: bool = False, seed: int | None = None) -> None:
        self.engine = engine
        self.elo = elo
        self.seconds = seconds
        self.human_clock = human_clock
        self.rng = random.Random(seed)
        engine.set_mode("BOT")  # if it is the Fischer fork: pure Stockfish
        if elo:
            engine.configure({"UCI_LimitStrength": True, "UCI_Elo": max(1320, min(3190, elo))})
        else:
            engine.configure({"UCI_LimitStrength": False})

    def move(self, board: chess.Board) -> tuple[chess.Move, float]:
        t0 = time.monotonic()
        move = self.engine.play(board, self.seconds)
        spent = time.monotonic() - t0
        if self.human_clock:
            spent = self.rng.lognormvariate(1.4, 0.75)
        return move, spent
