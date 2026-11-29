"""Hook profiler tests - pure Python, no chess library needed."""

import random
import unittest

from hook_profiler import HookProfiler, Profile


def feed(hook, losses, times=None, top1=None):
    out = None
    for i, loss in enumerate(losses):
        out = hook.record(
            loss,
            None if times is None else times[i],
            None if top1 is None else top1[i],
            ply=i,
        )
    return out


class HookProfilerTests(unittest.TestCase):
    def test_unknown_until_enough_samples(self):
        hook = HookProfiler()
        self.assertEqual(feed(hook, [20, 30]).profile, Profile.UNKNOWN)

    def test_noob(self):
        hook = HookProfiler()
        rng = random.Random(1)
        res = feed(hook, [rng.randint(90, 300) for _ in range(8)], [rng.uniform(1, 12) for _ in range(8)])
        self.assertEqual(res.profile, Profile.NOOB)
        self.assertTrue(res.locked)
        self.assertGreater(res.confidence, 0.6)

    def test_human_gm(self):
        hook = HookProfiler()
        rng = random.Random(2)
        losses = [rng.randint(8, 45) for _ in range(10)]
        times = [rng.lognormvariate(1.5, 0.7) for _ in range(10)]
        res = feed(hook, losses, times)
        self.assertEqual(res.profile, Profile.HUMAN)
        self.assertTrue(10 <= res.acpl <= 45)
        self.assertGreaterEqual(res.time_cv, 0.35)

    def test_bot_flat_clock(self):
        hook = HookProfiler()
        rng = random.Random(3)
        res = feed(hook, [rng.uniform(0, 4) for _ in range(8)], [1.0 + rng.uniform(-0.02, 0.02) for _ in range(8)])
        self.assertEqual(res.profile, Profile.BOT)
        self.assertLess(res.time_cv, 0.2)

    def test_accurate_but_human_clock_is_not_bot(self):
        hook = HookProfiler()
        rng = random.Random(4)
        res = feed(hook, [rng.uniform(0, 6) for _ in range(8)], [rng.lognormvariate(1.5, 0.8) for _ in range(8)])
        self.assertEqual(res.profile, Profile.HUMAN)

    def test_bot_without_clock_uses_top1_rate(self):
        hook = HookProfiler()
        res = feed(hook, [0] * 8, None, [True] * 8)
        self.assertEqual(res.profile, Profile.BOT)

    def test_window_is_rolling(self):
        hook = HookProfiler()
        feed(hook, [200] * 10, [3.0] * 10)
        res = feed(hook, [15] * 10, [random.Random(5).uniform(1, 9) for _ in range(10)])
        self.assertEqual(res.samples, 10)
        self.assertLess(res.acpl, 20)

    def test_lock_survives_one_good_move_and_releases_after_sustained_change(self):
        hook = HookProfiler()
        rng = random.Random(6)
        feed(hook, [150] * 6, [rng.uniform(1, 9) for _ in range(6)])
        self.assertEqual(hook.classification.profile, Profile.NOOB)
        res = hook.record(5, 3.0)
        self.assertEqual(res.profile, Profile.NOOB)  # hysteresis holds the lock
        # a long run of accurate human moves eventually releases it
        for _ in range(14):
            res = hook.record(rng.uniform(12, 30), rng.uniform(1, 12))
        self.assertEqual(res.profile, Profile.HUMAN)

    def test_midgame_cheat_detection(self):
        hook = HookProfiler()
        rng = random.Random(7)
        feed(hook, [rng.randint(25, 60) for _ in range(10)], [rng.lognormvariate(1.5, 0.7) for _ in range(10)])
        self.assertEqual(hook.classification.profile, Profile.HUMAN)
        res = None
        for _ in range(7):
            res = hook.record(rng.uniform(0, 4), 2.0 + rng.uniform(-0.03, 0.03), True)
        self.assertEqual(res.profile, Profile.BOT)
        self.assertTrue(res.cheat_suspected)
        self.assertTrue(res.alerts)

    def test_engine_modes(self):
        self.assertEqual(Profile.BOT.engine_mode, "BOT")
        self.assertEqual(Profile.NOOB.engine_mode, "NOOB")
        self.assertEqual(Profile.HUMAN.engine_mode, "GM")
        self.assertEqual(Profile.UNKNOWN.engine_mode, "GM")


if __name__ == "__main__":
    unittest.main()
