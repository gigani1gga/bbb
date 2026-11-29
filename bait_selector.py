"""The Bait - expected-value trap selector.

Given the opponent profile locked by the Hook, choose our move:

BOT     OpponentMode=BOT, MultiPV=1: 100 % objective truth. Baiting an engine
        is pointless, so we just play the best move.

NOOB    OpponentMode=NOOB. Ask for the top few candidates, discard anything that
        gives away more than ``noob_window_cp``, and prefer solid, aggressive,
        developing moves; unnecessary queen trades are penalised.

HUMAN   OpponentMode=GM, MultiPV=4. Candidates within ``window_cp`` of the best
        move are re-examined with a *pure* Stockfish search of the opponent's
        replies, and ranked by expected value:

            objective(m) = value of m if the opponent finds the best reply
            trap(m)      = sum_r  P_human(r | m) * value(m, r)  (+ tail mass)
            EV(m)        = (1 - lambda) * objective(m) + lambda * trap(m)

        where ``P_human`` comes from a human-likeness predictor (Maia ONNX when
        available, otherwise a heuristic), optionally mixed with what the
        Tackle Box says this player actually plays. All values are centipawns
        from our point of view. Because every candidate is already within 40 cp
        of the best move, the trap term can only ever trade a sliver of
        objective truth for a much larger chance of the opponent going wrong.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import chess

from config import CP_CLIP, MATE_CP, BaitConfig, SearchBudget
from engine_wrapper import Engine, Line
from hook_profiler import Profile
from human_model import HumanModel, PredictContext
from tackle_box import TackleBox


def clip(cp: float) -> float:
    return max(-CP_CLIP, min(CP_CLIP, cp))


@dataclass(slots=True)
class ReplyInfo:
    move: chess.Move
    san: str
    value_cp: float      # value for us if the opponent plays this reply
    probability: float   # P(human plays it)


@dataclass(slots=True)
class Candidate:
    move: chess.Move
    san: str
    objective_cp: float          # value against best defence
    trap_cp: float               # probability-weighted value against a human
    ev: float                    # final ranking score
    p_error: float = 0.0         # probability the opponent's reply costs them >= threshold
    best_reply: str | None = None
    p_best_reply: float = 0.0
    book_hits: int = 0
    book_top: str | None = None
    bonus: float = 0.0
    notes: list[str] = field(default_factory=list)
    replies: list[ReplyInfo] = field(default_factory=list)


@dataclass(slots=True)
class Verified:
    """Pure-Stockfish verification of one candidate."""

    move: chess.Move
    objective: float
    replies: list[Line]
    terminal: bool = False


@dataclass(slots=True)
class BaitDecision:
    move: chess.Move
    san: str
    mode: str                              # OpponentMode actually requested
    multipv: int
    profile: Profile
    candidates: list[Candidate]
    reason: str
    expected_cp: float | None = None       # pure value for us after the move (feeds the Hook's ACPL)
    expected_reply: chess.Move | None = None
    elapsed: float = 0.0


class BaitSelector:
    def __init__(
        self,
        engine: Engine,
        human: HumanModel,
        tackle_box: TackleBox | None = None,
        cfg: BaitConfig | None = None,
        budget: SearchBudget | None = None,
        aggression: int = 35,
        contempt: int = 20,
    ) -> None:
        self.engine = engine
        self.human = human
        self.tackle = tackle_box
        self.cfg = cfg or BaitConfig()
        self.budget = budget or SearchBudget()
        self.aggression = aggression
        self.contempt = contempt

    # ------------------------------------------------------------------ pass 0
    def analyse_root(self, board: chess.Board) -> Line | None:
        """Pure-Stockfish (OpponentMode=BOT, MultiPV=1) look at the position.

        Its score is also what the Hook uses to measure the opponent's last move.
        """
        self.engine.set_mode("BOT")
        lines = self.engine.analyse(board, self.budget.pure, multipv=1)
        return lines[0] if lines else None

    # -------------------------------------------------------------- verification
    def _verify(self, board: chess.Board, move: chess.Move) -> Verified:
        board.push(move)
        try:
            if board.is_checkmate():
                return Verified(move, MATE_CP, [], terminal=True)
            if board.is_game_over():
                return Verified(move, 0.0, [], terminal=True)
            lines = self.engine.analyse(board, self.budget.reply, multipv=self.cfg.reply_k)
        finally:
            board.pop()
        objective = clip(-lines[0].cp) if lines else 0.0
        return Verified(move, objective, lines)

    # ------------------------------------------------------------------ choose
    def choose(
        self,
        board: chess.Board,
        root: Line,
        profile: Profile,
        confidence: float = 0.5,
        opp_acpl: float | None = None,
    ) -> BaitDecision:
        t0 = time.monotonic()
        legal = list(board.legal_moves)
        if not legal:
            raise ValueError("no legal moves")

        if len(legal) == 1:
            decision = self._pure(board, root, profile, "only legal move")
        elif root.mate is not None and root.mate > 0:
            decision = self._pure(board, root, profile, f"forced mate in {root.mate} - truth beats traps")
        elif profile is Profile.BOT:
            decision = self._pure(board, root, profile, "opponent is an engine: pure objective truth")
        elif profile is Profile.NOOB:
            decision = self._noob(board, root)
        else:
            decision = self._human(board, root, profile, confidence, opp_acpl)
        decision.elapsed = time.monotonic() - t0
        return decision

    # --------------------------------------------------------------------- BOT
    def _pure(self, board: chess.Board, root: Line, profile: Profile, why: str) -> BaitDecision:
        self.engine.set_mode("BOT")
        reply = root.pv[1] if len(root.pv) > 1 else None
        cand = Candidate(
            move=root.move,
            san=board.san(root.move),
            objective_cp=root.clipped,
            trap_cp=root.clipped,
            ev=root.clipped,
        )
        return BaitDecision(
            move=root.move,
            san=cand.san,
            mode="BOT",
            multipv=1,
            profile=profile,
            candidates=[cand],
            reason=why,
            expected_cp=float(root.cp),
            expected_reply=reply,
        )

    # -------------------------------------------------------------------- NOOB
    @staticmethod
    def offers_queen_trade(board: chess.Board, move: chess.Move) -> bool:
        piece = board.piece_at(move.from_square)
        if piece is None or piece.piece_type != chess.QUEEN:
            return False
        victim = board.piece_at(move.to_square)
        opp = not board.turn
        board.push(move)
        try:
            attackers = board.attackers(opp, move.to_square)
            if victim is not None and victim.piece_type == chess.QUEEN:
                return bool(attackers)  # we take the queen but they can recapture: a trade
            return any(board.piece_type_at(sq) == chess.QUEEN for sq in attackers)
        finally:
            board.pop()

    def _style_bonus(self, board: chess.Board, move: chess.Move, best_cp: float) -> tuple[float, list[str]]:
        cfg = self.cfg
        piece = board.piece_at(move.from_square)
        pt = piece.piece_type if piece else chess.PAWN
        full = board.fullmove_number
        back = 0 if board.turn == chess.WHITE else 7
        bonus, notes = 0.0, []
        if board.is_castling(move):
            bonus += 25
            notes.append("castles")
        if full <= 12 and pt in (chess.KNIGHT, chess.BISHOP) and chess.square_rank(move.from_square) == back:
            bonus += 18
            notes.append("develops")
        if full <= 10 and pt == chess.PAWN and chess.square_file(move.from_square) in (3, 4):
            bonus += 10
            notes.append("centre pawn")
        if board.gives_check(move):
            bonus += 8
            notes.append("check")
        if full <= 6 and pt == chess.QUEEN and not board.is_capture(move):
            bonus -= 15
            notes.append("early queen")
        if best_cp < cfg.queen_trade_allowed_above_cp and self.offers_queen_trade(board, move):
            bonus -= cfg.queen_trade_penalty_cp
            notes.append("queen trade")
        return bonus, notes

    def _noob(self, board: chess.Board, root: Line) -> BaitDecision:
        cfg = self.cfg
        self.engine.set_mode("NOOB", self.aggression, self.contempt)
        lines = self.engine.analyse(board, self.budget.biased, multipv=cfg.noob_multipv)
        if not lines:
            return self._pure(board, root, Profile.NOOB, "engine returned no candidates")
        best = lines[0].cp
        pool = [l for l in lines if l.cp >= best - cfg.noob_window_cp]
        cands: list[Candidate] = []
        for l in pool:
            bonus, notes = self._style_bonus(board, l.move, best)
            cands.append(
                Candidate(
                    move=l.move,
                    san=board.san(l.move),
                    objective_cp=l.clipped,
                    trap_cp=l.clipped + bonus,
                    ev=l.clipped + bonus,
                    bonus=bonus,
                    notes=notes,
                )
            )
        pick = max(cands, key=lambda c: (c.ev, c.objective_cp))
        self.engine.set_mode("BOT")  # pure search to measure what we expect the opponent to lose
        ver = self._verify(board, pick.move)
        why = f"solid & aggressive: {pick.san}" + (f" ({', '.join(pick.notes)})" if pick.notes else "")
        return BaitDecision(
            move=pick.move,
            san=pick.san,
            mode="NOOB",
            multipv=cfg.noob_multipv,
            profile=Profile.NOOB,
            candidates=sorted(cands, key=lambda c: -c.ev),
            reason=why,
            expected_cp=ver.objective,
            expected_reply=ver.replies[0].move if ver.replies else None,
        )

    # ------------------------------------------------------------------- HUMAN
    def _human(
        self, board: chess.Board, root: Line, profile: Profile, confidence: float, opp_acpl: float | None
    ) -> BaitDecision:
        cfg = self.cfg

        # 1. Fischer-biased candidate generation (MultiPV=4)
        self.engine.set_mode("GM", self.aggression, self.contempt)
        generated = self.engine.analyse(board, self.budget.biased, multipv=cfg.multipv)
        moves: list[chess.Move] = [l.move for l in generated]
        if root.move not in moves:
            moves.append(root.move)  # the objectively best move is always a candidate

        # 2. Pure verification of the opponent's replies to each candidate
        self.engine.set_mode("BOT")
        verified = [self._verify(board, m) for m in moves]
        best_obj = max(v.objective for v in verified)
        kept = [v for v in verified if v.objective >= best_obj - cfg.window_cp]

        # 3. Expected value of each safe candidate against a human-like opponent
        lam = cfg.trap_weight * (0.5 + 0.5 * max(0.0, min(1.0, confidence)))
        cands = [self._score(board, v, lam, opp_acpl) for v in kept]
        pick = max(cands, key=lambda c: (c.ev, c.objective_cp))
        by_eval = max(cands, key=lambda c: c.objective_cp)

        if pick.move == by_eval.move:
            why = f"{pick.san} is both objectively best and the best practical try (EV {pick.ev:+.0f})"
        else:
            why = (
                f"{pick.san} (EV {pick.ev:+.0f}, {pick.p_error:.0%} chance the reply errs) over "
                f"{by_eval.san} (eval {by_eval.objective_cp:+.0f}); gives up only "
                f"{by_eval.objective_cp - pick.objective_cp:.0f}cp"
            )
        chosen = next(v for v in kept if v.move == pick.move)
        return BaitDecision(
            move=pick.move,
            san=pick.san,
            mode="GM",
            multipv=cfg.multipv,
            profile=profile,
            candidates=sorted(cands, key=lambda c: -c.ev),
            reason=why,
            expected_cp=chosen.objective,
            expected_reply=chosen.replies[0].move if chosen.replies else None,
        )

    def _score(self, board: chess.Board, ver: Verified, lam: float, opp_acpl: float | None) -> Candidate:
        cfg = self.cfg
        san = board.san(ver.move)
        if ver.terminal or not ver.replies:
            return Candidate(ver.move, san, ver.objective, ver.objective, ver.objective, notes=["terminal"])

        board.push(ver.move)
        try:
            ctx = PredictContext(
                engine_cp={l.move: int(clip(l.cp)) for l in ver.replies},
                acpl=opp_acpl,
            )
            book_top = None
            if self.tackle is not None:
                prior, hits = self.tackle.reply_prior(board)
                ctx.book, ctx.book_hits = prior, hits
                if prior:
                    top = max(prior, key=prior.get)
                    book_top = f"{board.san(top)} {prior[top]:.0%}"
            probs = self.human.predict(board, ctx)
            reply_sans = [board.san(l.move) for l in ver.replies]
        finally:
            board.pop()

        values = [clip(-l.cp) for l in ver.replies]          # our value if they play reply i
        ps = [probs.get(l.move, 0.0) for l in ver.replies]
        tail = max(0.0, 1.0 - sum(ps))                       # mass on replies outside the engine's top-K
        trap = sum(p * v for p, v in zip(ps, values)) + tail * values[-1]
        objective = values[0]
        ev = (1.0 - lam) * objective + lam * trap
        p_err = sum(p for p, v in zip(ps, values) if v - objective >= cfg.error_threshold_cp) + tail
        replies = [ReplyInfo(l.move, s, v, p) for l, s, v, p in zip(ver.replies, reply_sans, values, ps)]
        notes = []
        if p_err >= 0.5 and trap - objective >= 25:
            notes.append("trap")
        return Candidate(
            move=ver.move,
            san=san,
            objective_cp=objective,
            trap_cp=trap,
            ev=ev,
            p_error=min(1.0, p_err),
            best_reply=reply_sans[0],
            p_best_reply=ps[0],
            book_hits=ctx.book_hits,
            book_top=book_top,
            notes=notes,
            replies=replies,
        )
