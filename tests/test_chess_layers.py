"""Tests for the python-chess based layers (skipped if python-chess is missing)."""

import unittest
from pathlib import Path

try:
    import chess
except ImportError:  # pragma: no cover
    chess = None

DATA = Path(__file__).resolve().parent.parent / "data"


@unittest.skipUnless(chess, "python-chess not installed")
class TackleBoxTests(unittest.TestCase):
    def test_fischer_sample_indexes(self):
        from tackle_box import TackleBox

        box = TackleBox.from_pgn(DATA / "fischer_sample.pgn", "Bobby Fischer")
        self.assertEqual(box.style.games, 2)
        self.assertGreater(box.positions, 30)
        hits = box.lookup(chess.Board("rnbqkb1r/pppppppp/5n2/8/8/5N2/PPPPPPPP/RNBQKB1R w KQkq - 2 2"))
        self.assertEqual(hits, [])  # Fischer was Black there, so White-to-move has no Fischer moves
        start_after = chess.Board()
        start_after.push_san("Nf3")
        self.assertEqual(box.lookup(start_after)[0].san, "Nf6")

    def test_name_matching(self):
        from tackle_box import name_matches

        self.assertTrue(name_matches("Fischer, Robert James", "Bobby Fischer", fuzzy=True))
        self.assertFalse(name_matches("Fischer2", "fischer", fuzzy=False))
        self.assertTrue(name_matches("DrNykterstein", "drnykterstein", fuzzy=False))


@unittest.skipUnless(chess, "python-chess not installed")
class HumanModelTests(unittest.TestCase):
    def test_distribution_sums_to_one_and_prefers_recapture(self):
        from human_model import HeuristicHumanModel

        board = chess.Board("rnbqkbnr/ppp1pppp/8/3p4/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2")
        board.push_san("exd5")
        probs = HeuristicHumanModel().predict(board)
        self.assertAlmostEqual(sum(probs.values()), 1.0, places=6)
        self.assertIn(board.san(max(probs, key=probs.get)), {"Qxd5", "Nf6"})

    def test_policy_table_size(self):
        from human_model import _build_policy_moves

        self.assertEqual(len(_build_policy_moves()), 1858)


class FakeEngine:
    """Scripted engine: returns canned Lines so the EV logic is tested without a binary."""

    fischer_native = False

    def __init__(self, table):
        self.table, self.mode = table, "GM"

    def set_mode(self, mode, *a, **k):
        self.mode = mode

    def analyse(self, board, seconds, multipv=1, depth=None):
        return self.table(board, multipv)[:multipv]


@unittest.skipUnless(chess, "python-chess not installed")
class BaitTests(unittest.TestCase):
    def test_trap_beats_equal_move(self):
        from bait_selector import BaitSelector
        from engine_wrapper import Line
        from hook_profiler import Profile
        from human_model import HeuristicHumanModel

        board = chess.Board()
        e4, d4 = chess.Move.from_uci("e2e4"), chess.Move.from_uci("d2d4")

        def table(b, k):
            if b.fen() == chess.STARTING_FEN:
                return [Line(e4, 30, pv=[e4]), Line(d4, 28, pv=[d4])]
            replies = list(b.legal_moves)[:4]
            # opponent's cp: first reply is best for them (equal), others lose ~100cp
            return [Line(m, 0 if i == 0 else -100, pv=[m]) for i, m in enumerate(replies)]

        sel = BaitSelector(FakeEngine(table), HeuristicHumanModel())
        root = Line(e4, 30, pv=[e4])
        d = sel.choose(board, root, Profile.HUMAN, 0.8, 30.0)
        self.assertEqual(d.mode, "GM")
        self.assertTrue(d.candidates)
        self.assertIn(d.move, (e4, d4))

    def test_bot_mode_is_pure(self):
        from bait_selector import BaitSelector
        from engine_wrapper import Line
        from hook_profiler import Profile
        from human_model import HeuristicHumanModel

        board = chess.Board()
        e4 = chess.Move.from_uci("e2e4")
        sel = BaitSelector(FakeEngine(lambda b, k: []), HeuristicHumanModel())
        d = sel.choose(board, Line(e4, 30, pv=[e4]), Profile.BOT)
        self.assertEqual((d.mode, d.multipv, d.move), ("BOT", 1, e4))


if __name__ == "__main__":
    unittest.main()
