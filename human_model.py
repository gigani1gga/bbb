"""Human-likeness predictors: "what would a human play here?"

Two interchangeable models implement ``HumanModel.predict(board, ctx)`` and
return a probability for every legal move:

* ``HeuristicHumanModel`` - always available. Scores each legal move with a
  "naturalness" prior (captures, recaptures, checks, development, castling,
  centralisation, not hanging pieces, ... and a dislike of quiet retreats and
  sacrifices that humans tend to overlook), then blends in how good the move
  actually is according to the engine, using a temperature that shrinks as the
  opponent's measured ACPL shrinks (strong players find the best move more often).
* ``MaiaOnnxModel`` - optional. Runs a Maia Chess network exported to ONNX
  (``models/maia-*.onnx``). Needs ``onnxruntime`` and ``numpy``. The model is
  sanity-checked on load and silently replaced by the heuristic if anything about
  its input/output layout does not look like an lc0 policy network.

``load_human_model()`` picks the best available model and returns a status string
that the dashboard displays.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import chess

from config import MODELS_DIR

PIECE_VALUE = {
    chess.PAWN: 100,
    chess.KNIGHT: 320,
    chess.BISHOP: 330,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 0,
}


@dataclass(slots=True)
class PredictContext:
    """Side information a model may use (all optional)."""

    # Engine centipawn score of known replies, from the *mover's* point of view.
    engine_cp: dict[chess.Move, int] = field(default_factory=dict)
    # Opponent's recent ACPL; lower = stronger = sharper distribution.
    acpl: float | None = None
    # Tackle Box prior: move -> probability, plus how many games backed it.
    book: dict[chess.Move, float] = field(default_factory=dict)
    book_hits: int = 0


class HumanModel(Protocol):
    name: str

    def predict(self, board: chess.Board, ctx: PredictContext | None = None) -> dict[chess.Move, float]: ...


def _softmax(logits: dict[chess.Move, float]) -> dict[chess.Move, float]:
    if not logits:
        return {}
    top = max(logits.values())
    exps = {m: math.exp(v - top) for m, v in logits.items()}
    total = sum(exps.values())
    return {m: e / total for m, e in exps.items()}


def blend_book(
    probs: dict[chess.Move, float], ctx: PredictContext | None, min_hits: int, max_weight: float
) -> dict[chess.Move, float]:
    """Mix the Tackle Box's move frequencies into a model distribution."""
    if ctx is None or ctx.book_hits < min_hits or not ctx.book:
        return probs
    w = min(max_weight, ctx.book_hits / (ctx.book_hits + 10.0))
    out = {m: (1 - w) * p + w * ctx.book.get(m, 0.0) for m, p in probs.items()}
    total = sum(out.values())
    return {m: p / total for m, p in out.items()} if total > 0 else probs


# ============================================================================
# Heuristic model
# ============================================================================
class HeuristicHumanModel:
    name = "heuristic"

    def __init__(self, book_min_hits: int = 2, book_max_weight: float = 0.6) -> None:
        self.book_min_hits = book_min_hits
        self.book_max_weight = book_max_weight

    # ---- features ---------------------------------------------------------
    @staticmethod
    def _center_distance(sq: chess.Square) -> float:
        f, r = chess.square_file(sq), chess.square_rank(sq)
        return abs(f - 3.5) + abs(r - 3.5)

    def naturalness(self, board: chess.Board, move: chess.Move) -> float:
        """Higher = a human is more likely to consider / play it (log-odds scale)."""
        us = board.turn
        piece = board.piece_at(move.from_square)
        if piece is None:
            return -5.0
        pt = piece.piece_type
        score = 0.0
        fullmove = board.fullmove_number

        captured_value = 0
        if board.is_capture(move):
            victim = board.piece_at(move.to_square)
            captured_value = PIECE_VALUE[victim.piece_type] if victim else PIECE_VALUE[chess.PAWN]
            score += 1.0 + min(captured_value, 900) / 450.0
            last = board.peek() if board.move_stack else None
            if last is not None and last.to_square == move.to_square:
                score += 1.6  # recaptures are played almost reflexively

        gives_check = board.gives_check(move)
        if gives_check:
            score += 0.9
        if move.promotion:
            score += 2.5 if move.promotion == chess.QUEEN else -1.5
        castling = board.is_castling(move)
        if castling:
            score += 1.3

        # opening principles
        back_rank = 0 if us == chess.WHITE else 7
        if fullmove <= 12 and pt in (chess.KNIGHT, chess.BISHOP) and chess.square_rank(move.from_square) == back_rank:
            score += 0.8
        if fullmove <= 10 and pt == chess.PAWN and chess.square_file(move.from_square) in (3, 4):
            score += 0.6
        if fullmove <= 8 and pt == chess.QUEEN and not captured_value:
            score -= 0.7
        if fullmove <= 15 and pt == chess.KING and not castling:
            score -= 1.0
        if fullmove <= 10 and pt == chess.PAWN and chess.square_file(move.from_square) in (0, 7):
            score -= 0.4

        # centralisation; quiet retreats are underrated by humans
        score += 0.25 * (self._center_distance(move.from_square) - self._center_distance(move.to_square))
        if pt not in (chess.PAWN, chess.KING) and not captured_value:
            fr = chess.square_rank(move.from_square) if us == chess.WHITE else 7 - chess.square_rank(move.from_square)
            tr = chess.square_rank(move.to_square) if us == chess.WHITE else 7 - chess.square_rank(move.to_square)
            if tr < fr:
                score -= 0.6

        # does the moved piece survive? (humans rarely hang pieces)
        opp = not us
        from_attacked = board.is_attacked_by(opp, move.from_square) and pt != chess.KING
        board.push(move)
        try:
            to_attacked = board.is_attacked_by(opp, move.to_square) if not board.is_checkmate() else False
            defended = board.is_attacked_by(us, move.to_square)
            if board.is_checkmate():
                score += 4.0
            elif to_attacked and pt != chess.KING:
                smallest = min(
                    (PIECE_VALUE[board.piece_type_at(sq)] for sq in board.attackers(opp, move.to_square)),
                    default=0,
                )
                hanging = not defended or smallest + 60 < PIECE_VALUE[pt]
                if hanging:
                    net = captured_value - PIECE_VALUE[pt]
                    score -= 2.2 if net < -150 else 0.6
        finally:
            board.pop()
        if from_attacked:
            score += 0.9  # moving an attacked piece away is a natural reaction
        return score

    # ---- API --------------------------------------------------------------
    def predict(self, board: chess.Board, ctx: PredictContext | None = None) -> dict[chess.Move, float]:
        moves = list(board.legal_moves)
        if not moves:
            return {}
        logits = {m: self.naturalness(board, m) for m in moves}

        if ctx is not None and ctx.engine_cp:
            best = max(ctx.engine_cp.values())
            worst_known_loss = max(best - v for v in ctx.engine_cp.values())
            acpl = ctx.acpl if ctx.acpl is not None else 40.0
            tau = max(25.0, min(120.0, 25.0 + 1.2 * acpl))  # centipawns per e-fold
            for m in moves:
                loss = best - ctx.engine_cp[m] if m in ctx.engine_cp else worst_known_loss + 120.0
                logits[m] -= min(loss, 600.0) / tau

        return blend_book(_softmax(logits), ctx, self.book_min_hits, self.book_max_weight)


# ============================================================================
# Maia (ONNX) model
# ============================================================================
def _build_policy_moves() -> list[str]:
    """The 1858 lc0 policy outputs: every queen-like and knight move from every
    square plus the 66 under-promotions, as UCI strings in alphabetical order."""
    moves: set[str] = set()
    dirs_queen = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    dirs_knight = [(1, 2), (2, 1), (-1, 2), (-2, 1), (1, -2), (2, -1), (-1, -2), (-2, -1)]
    for sq in range(64):
        f, r = chess.square_file(sq), chess.square_rank(sq)
        src = chess.square_name(sq)
        for df, dr in dirs_queen:
            nf, nr = f + df, r + dr
            while 0 <= nf < 8 and 0 <= nr < 8:
                moves.add(src + chess.square_name(chess.square(nf, nr)))
                nf, nr = nf + df, nr + dr
        for df, dr in dirs_knight:
            nf, nr = f + df, r + dr
            if 0 <= nf < 8 and 0 <= nr < 8:
                moves.add(src + chess.square_name(chess.square(nf, nr)))
        if r == 6:  # 7th rank: pawn moves to the 8th rank with under-promotion
            for df in (-1, 0, 1):
                nf = f + df
                if 0 <= nf < 8:
                    dst = chess.square_name(chess.square(nf, 7))
                    for promo in "nbr":
                        moves.add(src + dst + promo)
    return sorted(moves)


class MaiaOnnxModel:
    """Maia / lc0-style policy network exported to ONNX."""

    def __init__(self, path: Path, book_min_hits: int = 2, book_max_weight: float = 0.6) -> None:
        import numpy as np  # noqa: PLC0415 - optional dependency
        import onnxruntime as ort  # noqa: PLC0415

        self._np = np
        self.name = f"maia ({path.name})"
        self.book_min_hits = book_min_hits
        self.book_max_weight = book_max_weight
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self._session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name
        self._moves = _build_policy_moves()
        self._index = {m: i for i, m in enumerate(self._moves)}
        if len(self._moves) != 1858:
            raise RuntimeError(f"policy table has {len(self._moves)} entries, expected 1858")

    # ---- encoding ---------------------------------------------------------
    def _encode(self, board: chess.Board):
        np = self._np
        flip = board.turn == chess.BLACK
        # up to 8 positions of history, most recent first
        history: list[chess.Board] = []
        tmp = board.copy(stack=True)
        for _ in range(8):
            history.append(tmp.copy(stack=False))
            if not tmp.move_stack:
                break
            tmp.pop()
        if len(history) == 1 and board.fen() != chess.STARTING_FEN:
            history = history * 8  # position set from a FEN: lc0 repeats it

        planes = np.zeros((112, 8, 8), dtype=np.float32)
        for t, b in enumerate(history[:8]):
            nb = b.mirror() if flip else b  # mirror() flips ranks AND swaps colours
            for i, pt in enumerate((chess.PAWN, chess.KNIGHT, chess.BISHOP, chess.ROOK, chess.QUEEN, chess.KING)):
                for sq in nb.pieces(pt, chess.WHITE):
                    planes[13 * t + i, chess.square_rank(sq), chess.square_file(sq)] = 1.0
                for sq in nb.pieces(pt, chess.BLACK):
                    planes[13 * t + 6 + i, chess.square_rank(sq), chess.square_file(sq)] = 1.0
        nb = board.mirror() if flip else board
        planes[104].fill(1.0 if nb.has_queenside_castling_rights(chess.WHITE) else 0.0)
        planes[105].fill(1.0 if nb.has_kingside_castling_rights(chess.WHITE) else 0.0)
        planes[106].fill(1.0 if nb.has_queenside_castling_rights(chess.BLACK) else 0.0)
        planes[107].fill(1.0 if nb.has_kingside_castling_rights(chess.BLACK) else 0.0)
        planes[108].fill(1.0 if flip else 0.0)
        planes[109].fill(float(board.halfmove_clock))
        planes[111].fill(1.0)
        return planes[None, ...]

    def _policy_index(self, board: chess.Board, move: chess.Move) -> int | None:
        frm, to = move.from_square, move.to_square
        if board.turn == chess.BLACK:
            frm, to = chess.square_mirror(frm), chess.square_mirror(to)
        uci = chess.square_name(frm) + chess.square_name(to)
        if move.promotion and move.promotion != chess.QUEEN:
            uci += chess.piece_symbol(move.promotion)
        return self._index.get(uci)

    def _raw_policy(self, board: chess.Board):
        np = self._np
        outputs = self._session.run(None, {self._input: self._encode(board)})
        for out in outputs:
            arr = np.asarray(out)
            if arr.size == len(self._moves):
                return arr.reshape(-1).astype(np.float64)
        raise RuntimeError("no 1858-wide policy output found in the ONNX model")

    # ---- API --------------------------------------------------------------
    def predict(self, board: chess.Board, ctx: PredictContext | None = None) -> dict[chess.Move, float]:
        moves = list(board.legal_moves)
        if not moves:
            return {}
        logits = self._raw_policy(board)
        legal: dict[chess.Move, float] = {}
        for m in moves:
            idx = self._policy_index(board, m)
            legal[m] = float(logits[idx]) if idx is not None else -20.0
        probs = _softmax(legal)
        return blend_book(probs, ctx, self.book_min_hits, self.book_max_weight)

    def self_check(self) -> None:
        """Raise if the network does not behave like a policy net on the start position."""
        board = chess.Board()
        logits = self._raw_policy(board)
        np = self._np
        shifted = np.exp(logits - logits.max())
        full = shifted / shifted.sum()
        legal_mass = sum(float(full[self._policy_index(board, m)]) for m in board.legal_moves)
        if legal_mass < 0.85:
            raise RuntimeError(f"only {legal_mass:.0%} of the policy mass is on legal moves")
        probs = self.predict(board)
        top = max(probs, key=probs.get)
        if board.san(top) not in {"e4", "d4", "Nf3", "c4", "g3", "e3", "b3", "Nc3", "b4", "f4", "a3", "h3"}:
            raise RuntimeError(f"implausible first move {board.san(top)}")


# ============================================================================
def load_human_model(maia_path: str | Path | None, book_min_hits: int = 2, book_max_weight: float = 0.6):
    """Return (model, status text). Never raises: falls back to the heuristic."""
    heuristic = HeuristicHumanModel(book_min_hits, book_max_weight)
    path = Path(maia_path).expanduser() if maia_path else None
    if path is None:
        found = sorted(MODELS_DIR.glob("maia*.onnx"))
        path = found[0] if found else None
        if path is None:
            return heuristic, (
                "heuristic human model (no Maia weights: drop a maia-*.onnx into models/ or pass --maia; see README)"
            )
    if not path.exists():
        return heuristic, f"heuristic human model (Maia file not found: {path})"
    try:
        model = MaiaOnnxModel(path, book_min_hits, book_max_weight)
        model.self_check()
        return model, f"Maia ONNX model ({path.name})"
    except ImportError as exc:
        return heuristic, f"heuristic human model (pip install onnxruntime numpy to use Maia: {exc.name})"
    except Exception as exc:  # noqa: BLE001 - any model problem must degrade, not crash
        return heuristic, f"heuristic human model (Maia model rejected: {exc})"
