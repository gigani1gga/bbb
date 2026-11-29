"""UCI engine driver for The Fischer Man.

Finds a usable engine, wraps python-chess's UCI protocol layer and exposes a
tiny API (`analyse`, `set_mode`) that always returns centipawn scores from the
point of view of the side to move.

Engine discovery order
----------------------
1. ``--engine PATH`` (a native binary, or a stockfish.js ``.js`` file run with node)
2. ``$FISCHER_ENGINE``
3. ``engine/bin/fischer-man`` - the patched fork (build it with ``engine/build.sh``)
4. ``stockfish`` on ``$PATH`` - plain Stockfish, Fischer options are skipped
5. ``engine/fallback/stockfish-19-lite.js`` run under node - plain Stockfish.js (WASM)

Only (3) understands FischerAggression / AntiHumanContempt / OpponentMode; the
Python layers detect that through the engine's advertised options and degrade
gracefully (the profiling and EV logic keep working, only the native sharpness
bias is missing).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import chess
import chess.engine

from config import CP_CLIP, ENGINE_DIR, MATE_CP

FISCHER_OPTIONS = ("FischerAggression", "AntiHumanContempt", "OpponentMode")


class EngineNotFound(RuntimeError):
    """Raised with a multi-line, actionable message when no engine can be started."""


@dataclass(slots=True)
class EngineSpec:
    command: list[str]
    kind: str            # "fischer" | "stockfish" | "wasm" | "custom"
    label: str


@dataclass(slots=True)
class Line:
    """One principal variation, scored for the side to move of the analysed position."""

    move: chess.Move
    cp: int                      # mate scores are mapped onto +-(MATE_CP - plies)
    mate: int | None = None
    depth: int = 0
    pv: list[chess.Move] = field(default_factory=list)

    @property
    def clipped(self) -> int:
        return max(-CP_CLIP, min(CP_CLIP, self.cp))


def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def _node_command(js: Path) -> list[str] | None:
    node = shutil.which("node") or shutil.which("nodejs")
    return [node, str(js)] if node else None


def discover_engine(explicit: str | None = None) -> EngineSpec:
    """Locate an engine or raise EngineNotFound with setup instructions."""
    tried: list[str] = []

    def from_path(path: str, source: str) -> EngineSpec | None:
        p = Path(path).expanduser()
        if not p.exists():
            tried.append(f"{source}: {p} (does not exist)")
            return None
        if p.suffix == ".js":
            cmd = _node_command(p)
            if cmd is None:
                tried.append(f"{source}: {p} needs Node.js, which is not installed")
                return None
            return EngineSpec(cmd, "wasm", f"Stockfish.js via node ({p.name})")
        kind = "fischer" if "fischer" in p.name.lower() else "custom"
        return EngineSpec([str(p)], kind, p.name)

    if explicit:
        spec = from_path(explicit, "--engine")
        if spec:
            return spec
        raise EngineNotFound("Engine given with --engine could not be used:\n  " + "\n  ".join(tried))

    env = os.environ.get("FISCHER_ENGINE")
    if env:
        spec = from_path(env, "$FISCHER_ENGINE")
        if spec:
            return spec

    spec = from_path(str(ENGINE_DIR / "bin" / _exe("fischer-man")), "patched fork")
    if spec:
        return spec

    for candidate in (shutil.which("stockfish"), "/usr/games/stockfish", "/usr/local/bin/stockfish"):
        if candidate and Path(candidate).exists():
            return EngineSpec([candidate], "stockfish", f"Stockfish ({candidate})")

    spec = from_path(str(ENGINE_DIR / "fallback" / "stockfish-19-lite.js"), "bundled WASM")
    if spec:
        return spec

    raise EngineNotFound(
        "No chess engine found. Pick one:\n"
        "  1. Build the patched fork:      make engine        (or: engine/build.sh)\n"
        "  2. Install plain Stockfish:     sudo apt install stockfish   |   brew install stockfish\n"
        "  3. Install Node.js (>=18) to use the bundled WASM engine in engine/fallback/\n"
        "  4. Point at any UCI engine:     python main.py --engine /path/to/engine\n"
        "Looked at:\n  " + "\n  ".join(tried or ["(nothing was present)"])
    )


class Engine:
    """Thin, option-aware wrapper around ``chess.engine.SimpleEngine``."""

    def __init__(self, spec: EngineSpec, threads: int = 1, hash_mb: int = 64) -> None:
        self.spec = spec
        self._threads = threads
        self._hash = hash_mb
        self._eng: chess.engine.SimpleEngine | None = None
        self._applied: dict[str, object] = {}
        self.mode = "GM"

    # ------------------------------------------------------------- lifecycle
    def start(self) -> "Engine":
        try:
            self._eng = chess.engine.SimpleEngine.popen_uci(self.spec.command, timeout=60)
        except (OSError, chess.engine.EngineError, chess.engine.EngineTerminatedError) as exc:
            raise EngineNotFound(f"Could not start {' '.join(self.spec.command)}: {exc}") from exc
        base = {"Threads": self._threads, "Hash": self._hash}
        self.configure({k: v for k, v in base.items() if self.has(k)})
        return self

    def close(self) -> None:
        if self._eng is not None:
            try:
                self._eng.quit()
            except (chess.engine.EngineError, chess.engine.EngineTerminatedError, OSError):
                pass
            self._eng = None

    def __enter__(self) -> "Engine":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --------------------------------------------------------------- options
    @property
    def engine(self) -> chess.engine.SimpleEngine:
        if self._eng is None:
            raise RuntimeError("engine not started")
        return self._eng

    @property
    def name(self) -> str:
        return str(self.engine.id.get("name", self.spec.label))

    def has(self, option: str) -> bool:
        return option in self.engine.options

    @property
    def fischer_native(self) -> bool:
        """True if the engine is the patched fork (all three custom options present)."""
        return all(self.has(o) for o in FISCHER_OPTIONS)

    def configure(self, options: dict[str, object]) -> None:
        """Send only options that changed and that the engine actually has."""
        todo = {k: v for k, v in options.items() if self.has(k) and self._applied.get(k) != v}
        if todo:
            self.engine.configure(todo)
            self._applied.update(todo)

    def set_mode(self, mode: str, aggression: int | None = None, contempt: int | None = None) -> None:
        """Select OpponentMode (BOT = pure Stockfish). No-op on engines without the option."""
        self.mode = mode
        opts: dict[str, object] = {"OpponentMode": mode}
        if aggression is not None:
            opts["FischerAggression"] = aggression
        if contempt is not None:
            opts["AntiHumanContempt"] = contempt
        self.configure(opts)

    # -------------------------------------------------------------- analysis
    def analyse(
        self,
        board: chess.Board,
        seconds: float,
        multipv: int = 1,
        depth: int | None = None,
    ) -> list[Line]:
        """Analyse `board`; lines are sorted best-first and scored for the side to move.

        MultiPV is passed through python-chess's ``multipv`` argument, which
        sends ``setoption name MultiPV`` for us (the option is "managed", so it
        cannot be set through ``configure``).
        """
        limit = chess.engine.Limit(time=max(0.02, seconds), depth=depth)
        infos = self.engine.analyse(board, limit, multipv=max(1, multipv))
        if isinstance(infos, dict):
            infos = [infos]
        lines: list[Line] = []
        for info in infos:
            pv = info.get("pv")
            score = info.get("score")
            if not pv or score is None:
                continue
            rel = score.relative
            mate = rel.mate() if rel.is_mate() else None
            if mate is not None:
                cp = (MATE_CP - abs(mate)) * (1 if mate > 0 else -1)
            else:
                cp = int(rel.score())
            lines.append(Line(move=pv[0], cp=cp, mate=mate, depth=int(info.get("depth", 0)), pv=list(pv)))
        lines.sort(key=lambda l: l.cp, reverse=True)
        return lines

    def play(self, board: chess.Board, seconds: float) -> chess.Move:
        """Let the engine *play* (honours UCI_LimitStrength / UCI_Elo, unlike analyse)."""
        result = self.engine.play(board, chess.engine.Limit(time=max(0.02, seconds)))
        if result.move is None:
            raise RuntimeError("engine returned no move")
        return result.move
