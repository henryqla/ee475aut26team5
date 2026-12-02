"""
File:        test_train.py
Authors:     Henry (owner); first draft written with Claude
Date:        2026-12-01
Version:     0.2.0
Change:      0.2.0 (confusion-matrix-handoff.md): tests for the confusion
             matrix on every run: the one-session test split (stable, whole
             clips, at least 1 per class and 1 left to train on, apart from
             validation, empty for a 1-clip class or a fraction of 0, its own
             random stream), validation picks unchanged when nothing is set
             aside, the basis order, the CSV, the PNG with and without
             matplotlib, and the --test-fraction range checks. End-to-end
             runs for TRN-6 (one session), TRN-7 (two sessions, fraction 0, a
             1-clip class) and TRN-8 (no matplotlib).
             0.1.0 (training-live-inference-handoff.md, request E): new file.
Description: Unit tests for train.py: choosing sessions (newest by press time,
             one session, missing ones), the whole-clip validation split, the
             one-session test split, class weights, channel scaling, the
             synthetic clips (readable, the right classes per session,
             byte-identical every run), the confusion matrix's basis and
             files, and --test-fraction. With TensorFlow: the fixed model's
             size and ops, and short end-to-end runs on synthetic clips:
             model_data.h written; an export check failing (--fault bad-op,
             --fault mismatch) leaves the old file byte-identical; a class
             with no clips stops before training; no held-out NONE clips says
             false alarms per hour is missing; each run's confusion matrix is
             labeled by its basis ("test", "same-session estimate",
             "validation only, optimistic") and still written without
             matplotlib. The PNG test needs matplotlib (not in
             requirements.txt) and is skipped without it.
"""

# ============================================================================
# Imports
# ============================================================================

import argparse
import contextlib
import csv
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

import helpers  # noqa: F401  (sets sys.path; must come first)
import cnn_config as cfg
import evaluate as ev
import export as ex
import train as tr
import windows as wn
from clip_file import load_clip

try:
    import tensorflow  # noqa: F401
    HAVE_TF = True
except ImportError:
    HAVE_TF = False

try:
    import matplotlib  # noqa: F401
    HAVE_MPL = True
except ImportError:
    HAVE_MPL = False

# ============================================================================
# Functions
# ============================================================================


def sha(path: Path) -> str:
    """@return The file's SHA-256."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def small_opts(tmp: Path, **changes) -> tr.RunOptions:
    """@return RunOptions for a quick synthetic run inside tmp."""
    base = dict(synthetic=True, runs_dir=tmp / "runs", model_data_path=tmp / "model_data.h",
                max_epochs=2, synth_clips_per_class=3, synth_long_s=4.0, verbose=0)
    base.update(changes)
    return tr.RunOptions(**base)


def clip_windows(counts: dict, session: str = "s") -> tuple:
    """
    @param counts   {class name: clips}; each clip gives 5 windows, as an event clip does.
    @param session  Session name in the clip IDs.
    @return (clip_ids, y), one entry per window.
    """
    ids, y = [], []
    for k, c in enumerate(cfg.CLASSES):
        for j in range(counts.get(c, 0)):
            ids += ["%s/%s-%d.csv" % (session, c, j + 1)] * 5
            y += [k] * 5
    return np.array(ids), np.array(y, dtype=np.int64)


def per_class(clip_ids: set) -> dict:
    """@return {class name: clips among clip_ids} (IDs as clip_windows() makes them)."""
    return {c: sum(1 for v in clip_ids if "/%s-" % c in v) for c in cfg.CLASSES}


def read_matrix(path: Path) -> list:
    """@return confusion_matrix_<basis>.csv's rows, as dicts."""
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def config_of(run: tr.RunResult) -> dict:
    """@return The run's config.json."""
    return json.loads((run.run_dir / "config.json").read_text(encoding="utf-8"))


@contextlib.contextmanager
def no_matplotlib():
    """
    Inside the block matplotlib cannot be imported, as if it were not
    installed (TRN-8). Only matplotlib's own sys.modules entries are touched:
    mock.patch.dict(sys.modules) would also drop every module first imported
    inside the block, TensorFlow's among them, when it restores the dict.
    """
    def ours(name: str) -> bool:
        """@return True for matplotlib and its submodules."""
        return name == "matplotlib" or name.startswith("matplotlib.")

    saved = {n: m for n, m in sys.modules.items() if ours(n)}
    for n in saved:
        sys.modules[n] = None
    sys.modules["matplotlib"] = None
    try:
        yield
    finally:
        for n in [n for n in sys.modules if ours(n)]:
            del sys.modules[n]
        sys.modules.update(saved)

# ============================================================================
# Classes
# ============================================================================


class TestSessions(unittest.TestCase):
    """Which sessions train and which are held out."""

    def test_newest_by_press_time_not_name(self):
        avail = ["2026-11-30_bench", "2026-12-02_car"]
        press = {"2026-11-30_bench": 2000, "2026-12-02_car": 1000}
        self.assertEqual((["2026-12-02_car"], ["2026-11-30_bench"]),
                         tr.choose_sessions(avail, None, None, press))

    def test_one_session_trains_on_everything(self):
        self.assertEqual((["a"], []), tr.choose_sessions(["a", "b"], ["a"], None, {}))

    def test_explicit_test_session_is_added(self):
        self.assertEqual((["a"], ["c"]), tr.choose_sessions(["a", "b", "c"], ["a"], ["c"], {}))

    def test_missing_session_stops(self):
        with self.assertRaises(tr.TrainStop) as cm:
            tr.choose_sessions(["a"], ["a", "zzz"], None, {})
        self.assertIn("zzz", str(cm.exception))

    def test_everything_held_out_stops(self):
        with self.assertRaises(tr.TrainStop):
            tr.choose_sessions(["a", "b"], ["a"], ["a"], {})

    def test_press_time_from_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            helpers.write_clip(Path(tmp) / "s1", "NONE-1.csv", helpers.records(900))
            self.assertEqual(1_790_000_000_000, tr.session_press_ms(Path(tmp), "s1"))
            self.assertEqual(-1, tr.session_press_ms(Path(tmp), "nothing"))


class TestSplits(unittest.TestCase):
    """Validation split, class weights, scaling."""

    def setUp(self):
        ids, y = [], []
        for k, c in enumerate(cfg.CLASSES):
            for j in range(20):
                ids += ["s/%s-%d.csv" % (c, j)] * 5
                y += [k] * 5
        self.ids, self.y = np.array(ids), np.array(y)

    def test_whole_clips_per_class_and_stable(self):
        val = tr.validation_clips(self.ids, self.y, 0.15, 475, 3)
        self.assertEqual(val, tr.validation_clips(self.ids, self.y, 0.15, 475, 3))
        for c in cfg.CLASSES:
            self.assertEqual(3, sum(1 for v in val if "/%s-" % c in v))   # round(0.15 x 20)
        mask = np.isin(self.ids, sorted(val))
        for cid in set(self.ids.tolist()):
            self.assertEqual(1, len(set(mask[self.ids == cid].tolist())))  # never split

    def test_small_classes(self):
        ids = np.array(["s/P-1", "s/B-1", "s/B-2", "s/N-1", "s/N-2", "s/N-3"])
        y = np.array([0, 1, 1, 2, 2, 2])
        val = tr.validation_clips(ids, y, 0.15, 475, 3)
        self.assertEqual(0, sum(1 for v in val if v.startswith("s/P")))
        self.assertEqual(1, sum(1 for v in val if v.startswith("s/B")))
        self.assertEqual(1, sum(1 for v in val if v.startswith("s/N")))

    def test_class_weights(self):
        w = tr.class_weights(np.array([0] * 10 + [1] * 10 + [2] * 20), 3)
        self.assertAlmostEqual(4 / 3, w[0])
        self.assertAlmostEqual(2 / 3, w[2])
        with self.assertRaises(ValueError):
            tr.class_weights(np.array([0, 2]), 3)

    def test_channel_stats(self):
        x = np.zeros((4, 10, 3), dtype=np.float32)
        x[:, :, 0] = np.arange(10)
        mean, std = tr.channel_stats(x)
        self.assertAlmostEqual(4.5, float(mean[0]), places=5)
        self.assertEqual(1.0, float(std[1]))                  # Flat channel


class TestSameSessionSplit(unittest.TestCase):
    """The one-session test split (confusion-matrix-handoff.md, design 1)."""

    def setUp(self):
        self.ids, self.y = clip_windows({c: 20 for c in cfg.CLASSES})

    def test_stable_whole_clips_per_class(self):
        same = tr.same_session_test_clips(self.ids, self.y, 0.2, 475, 3)
        self.assertEqual(same, tr.same_session_test_clips(self.ids, self.y, 0.2, 475, 3))
        self.assertEqual({c: 4 for c in cfg.CLASSES}, per_class(same))   # round(0.2 x 20)
        mask = np.isin(self.ids, sorted(same))
        for cid in set(self.ids.tolist()):
            self.assertEqual(1, len(set(mask[self.ids == cid].tolist())))  # never split

    def test_at_least_one_and_one_left_to_train(self):
        ids, y = clip_windows({"POTHOLE": 2, "SPEED_BUMP": 3, "NONE": 2})
        self.assertEqual({"POTHOLE": 1, "SPEED_BUMP": 1, "NONE": 1},
                         per_class(tr.same_session_test_clips(ids, y, 0.2, 475, 3)))
        self.assertEqual({"POTHOLE": 1, "SPEED_BUMP": 2, "NONE": 1},
                         per_class(tr.same_session_test_clips(ids, y, 0.9, 475, 3)))

    def test_nothing_for_a_one_clip_class_or_a_fraction_of_0(self):
        ids, y = clip_windows({"POTHOLE": 1, "SPEED_BUMP": 20, "NONE": 20})
        self.assertEqual(set(), tr.same_session_test_clips(ids, y, 0.2, 475, 3))
        self.assertEqual(set(), tr.same_session_test_clips(self.ids, self.y, 0.0, 475, 3))

    def test_own_random_stream(self):
        # On the validation split's stream, the same 4 clips per class would come out.
        self.assertNotEqual(tr.validation_clips(self.ids, self.y, 0.2, 475, 3),
                            tr.same_session_test_clips(self.ids, self.y, 0.2, 475, 3))

    def test_fraction_out_of_range(self):
        for frac in (1.0, -0.1, float("nan")):
            with self.assertRaises(ValueError):
                tr.same_session_test_clips(self.ids, self.y, frac, 475, 3)


class TestSplitClips(unittest.TestCase):
    """Steps 3 and 4 together: the same-session test clips first, then validation."""

    def setUp(self):
        self.ids, self.y = clip_windows({c: 20 for c in cfg.CLASSES})
        self.no_test = np.zeros(len(self.y), dtype=bool)

    def test_apart_from_validation(self):
        same, val = tr.split_clips(self.ids, self.y, self.no_test, False, 0.2, 0.15, 475, 3)
        self.assertEqual({c: 4 for c in cfg.CLASSES}, per_class(same))
        self.assertTrue(val)
        self.assertFalse(same & val)
        # Validation is validation_clips() itself, drawn from the clips left.
        left = ~np.isin(self.ids, sorted(same))
        self.assertEqual(tr.validation_clips(self.ids[left], self.y[left], 0.15, 475, 3), val)

    def test_validation_picks_unchanged_when_nothing_is_set_aside(self):
        before = tr.validation_clips(self.ids, self.y, 0.15, 475, 3)   # train.py 0.2.0's call
        # A fraction of 0.
        self.assertEqual((set(), before),
                         tr.split_clips(self.ids, self.y, self.no_test, False, 0.0, 0.15, 475, 3))
        # A held-out session: nothing set aside, validation from the training session.
        held_ids, held_y = clip_windows({c: 4 for c in cfg.CLASSES}, session="t")
        ids = np.concatenate([self.ids, held_ids])
        y = np.concatenate([self.y, held_y])
        is_test = np.concatenate([self.no_test, np.ones(len(held_y), dtype=bool)])
        self.assertEqual((set(), before),
                         tr.split_clips(ids, y, is_test, True, 0.2, 0.15, 475, 3))
        # A class with 1 clip.
        ids, y = clip_windows({"POTHOLE": 1, "SPEED_BUMP": 6, "NONE": 6})
        self.assertEqual((set(), tr.validation_clips(ids, y, 0.15, 475, 3)),
                         tr.split_clips(ids, y, np.zeros(len(y), dtype=bool), False, 0.2, 0.15,
                                        475, 3))


class TestBasis(unittest.TestCase):
    """Which windows the confusion matrix uses, best first (design 2)."""

    def test_best_first(self):
        held = np.array([True, False, False, False])
        same = np.array([False, True, False, False])
        val = np.array([False, False, True, False])
        empty = np.zeros(4, dtype=bool)
        self.assertIs(tr.BASIS_TEST, tr.choose_basis(held, same, val)[1])
        self.assertIs(tr.BASIS_SAME_SESSION, tr.choose_basis(empty, same, val)[1])
        self.assertIs(tr.BASIS_VALIDATION, tr.choose_basis(empty, empty, val)[1])
        self.assertIsNone(tr.choose_basis(empty, empty, empty))
        self.assertTrue(np.array_equal(same, tr.choose_basis(empty, same, val)[0]))

    def test_labels_and_file_suffixes(self):
        self.assertEqual([("test", "test"), ("same-session estimate", "same_session"),
                          ("validation only, optimistic", "validation")],
                         [(b.label, b.suffix) for b in (tr.BASIS_TEST, tr.BASIS_SAME_SESSION,
                                                        tr.BASIS_VALIDATION)])


class TestMatrixFiles(unittest.TestCase):
    """confusion_matrix_<basis>.csv and .png."""

    def setUp(self):
        # POTHOLE: 5 right, 1 called SPEED_BUMP; SPEED_BUMP: 4 right; NONE: no windows.
        y = np.array([0] * 6 + [1] * 4)
        probs = np.eye(3)[[0, 0, 0, 0, 0, 1, 1, 1, 1, 1]]
        self.scores = ev.window_scores(y, probs, 3)
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_csv(self):
        path = self.tmp / "confusion_matrix_validation.csv"
        tr.write_matrix_csv(path, tr.BASIS_VALIDATION, self.scores, cfg.CLASSES)
        with open(path, encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(["basis", "true_class", "predicted_POTHOLE", "predicted_SPEED_BUMP",
                          "predicted_NONE", "windows", "recall_pct"], rows[0])
        label = "validation only, optimistic"        # One field, although it has a comma
        self.assertEqual([[label, "POTHOLE", "5", "1", "0", "6", "83.3"],
                          [label, "SPEED_BUMP", "0", "4", "0", "4", "100.0"],
                          [label, "NONE", "0", "0", "0", "0", ""]], rows[1:])

    def test_png_without_matplotlib(self):
        path = self.tmp / "confusion_matrix_test.png"
        with no_matplotlib():
            why = tr.write_matrix_png(path, tr.BASIS_TEST, self.scores, cfg.CLASSES, "Model x")
        self.assertEqual(tr.NO_MATPLOTLIB, why)
        self.assertFalse(path.exists())

    @unittest.skipUnless(HAVE_MPL, "needs matplotlib (not in requirements.txt)")
    def test_png_with_matplotlib(self):
        path = self.tmp / "confusion_matrix_same_session.png"
        self.assertIsNone(tr.write_matrix_png(path, tr.BASIS_SAME_SESSION, self.scores,
                                              cfg.CLASSES, "Model x, 10 set-aside windows"))
        self.assertEqual(b"\x89PNG\r\n\x1a\n", path.read_bytes()[:8])

    def test_cell_text_colour(self):
        self.assertEqual(tr._PNG_INK, tr._ink_for((1.0, 1.0, 1.0)))
        self.assertEqual(tr._PNG_INK, tr._ink_for(tr._hex_rgb(tr._PNG_BLUES[0])))
        self.assertEqual(tr._PNG_INK_ON_DARK, tr._ink_for(tr._hex_rgb(tr._PNG_BLUES[-1])))


class TestCommandLine(unittest.TestCase):
    """--test-fraction range checks."""

    def test_accepted(self):
        for text, value in (("0", 0.0), ("0.2", 0.2), ("0.99", 0.99)):
            self.assertEqual(value, tr._test_fraction(text))

    def test_rejected_before_training(self):
        for text in ("1", "1.0", "1.5", "-0.1", "nan", "inf", "abc"):
            with self.assertRaises(argparse.ArgumentTypeError):
                tr._test_fraction(text)
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
                tr.main(["--test-fraction", text])
            self.assertEqual(2, cm.exception.code, text)


class TestSynthetic(unittest.TestCase):
    """Synthetic clips."""

    def test_readable_classes_and_press_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = tr.make_synthetic(Path(tmp), clips_per_class=2, long_s=5.0)
            self.assertEqual(list(cfg.SYNTH_SESSIONS), sessions)
            for s in sessions:
                labels = sorted(load_clip(p).label for p in (Path(tmp) / s).glob("*.csv"))
                if s == cfg.SYNTH_NO_NONE_SESSION:
                    self.assertNotIn("NONE", labels)
                else:
                    self.assertEqual(3, labels.count("NONE"))           # 2 short + 1 long
            clip = load_clip(Path(tmp) / "syn_1" / "POTHOLE-1.csv")
            self.assertEqual(2496, clip.rows)
            self.assertTrue(clip.ok.all())
            self.assertEqual(int(5.0 * 416), load_clip(Path(tmp) / "syn_1" / "NONE-3.csv").rows)
            press = [tr.session_press_ms(Path(tmp), s) for s in cfg.SYNTH_DEFAULT_SESSIONS]
            self.assertLess(press[0], press[1])                         # syn_2 is newest
            ws = wn.build_windows(Path(tmp), list(cfg.SYNTH_DEFAULT_SESSIONS),
                                  wn.WindowOptions(decimate=1))
            self.assertEqual(832, ws.X.shape[1])
            self.assertTrue(all(np.any(ws.y == k) for k in range(3)))

    def test_byte_identical(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            tr.make_synthetic(Path(a), clips_per_class=2, long_s=3.0)
            tr.make_synthetic(Path(b), clips_per_class=2, long_s=3.0)
            files = sorted(p.relative_to(a) for p in Path(a).rglob("*.csv"))
            self.assertTrue(files)
            for f in files:
                self.assertEqual(sha(Path(a) / f), sha(Path(b) / f))


@unittest.skipUnless(HAVE_TF, "needs TensorFlow")
class TestModel(unittest.TestCase):
    """The fixed model."""

    def test_size_and_ops(self):
        # Real scaling constants: with mean 0 and std 1 the converter drops the
        # multiply and the subtract as no-ops.
        model = tr.build_model(np.array([0.001, 0.2, -0.1], np.float32),
                               np.array([0.2, 2.7, 10.0], np.float32))
        self.assertEqual(6147, model.count_params())
        f = ex.tflite_facts(ex.to_float_tflite(model))
        self.assertEqual(set(cfg.TFLM_ALLOWED_OPS), set(f.ops))
        self.assertEqual((1, 832, 3), f.input_shape)
        self.assertEqual((1, 3), f.output_shape)

    def test_bad_op_hook(self):
        model = tr.build_model(np.zeros(3, np.float32), np.ones(3, np.float32), "bad-op")
        self.assertIn("TANH", ex.tflite_facts(ex.to_float_tflite(model)).ops)


@unittest.skipUnless(HAVE_TF, "needs TensorFlow")
class TestRun(unittest.TestCase):
    """Short end-to-end runs on synthetic clips (2 epochs)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.old = b"// an older model_data.h\n"
        (self.tmp / "model_data.h").write_bytes(self.old)

    def tearDown(self):
        self._tmp.cleanup()

    def test_written(self):
        r = tr.run_training(small_opts(self.tmp))
        self.assertEqual(tr.EXIT_WRITTEN, r.exit_code)
        self.assertTrue(r.model_version.startswith(cfg.SYNTH_PREFIX))
        text = (self.tmp / "model_data.h").read_text(encoding="utf-8")
        self.assertIn('#define MODEL_VERSION        "%s"' % r.model_version, text)
        self.assertEqual(text, (r.run_dir / "model_data.h").read_text(encoding="utf-8"))
        for name in ("report.txt", "windows_report.csv", "model.keras", "model.tflite",
                     "config.json"):
            self.assertTrue((r.run_dir / name).is_file(), name)
        report = r.report_path.read_text(encoding="utf-8")
        for part in ("Confusion matrix", "cutoff", "false alarms/h", "Result: all checks passed"):
            self.assertIn(part, report)
        # TRN-7: two sessions, so the matrix is labeled "test" and nothing is set aside.
        self.assertIn("3. Window scores [test] (held-out windows, top class)", report)
        self.assertIn("4. Streaming test [test] (held-out clips, the board's rule)", report)
        self.assertIn(tr.BASIS_TEST.why, report)
        rows = read_matrix(r.run_dir / "confusion_matrix_test.csv")
        self.assertEqual({"test"}, {row["basis"] for row in rows})
        self.assertEqual(HAVE_MPL, (r.run_dir / "confusion_matrix_test.png").is_file())
        self.assertEqual([], config_of(r)["same_session_test_clips"])

    def test_one_session_same_session_estimate(self):
        """TRN-6: one session sets clips aside and labels the matrix "same-session estimate"."""
        r = tr.run_training(small_opts(self.tmp, sessions=["syn_1"]))
        self.assertEqual(tr.EXIT_WRITTEN, r.exit_code)
        report = r.report_path.read_text(encoding="utf-8")
        for part in ("3. Window scores [same-session estimate] (set-aside windows",
                     "4. Streaming test [same-session estimate] (set-aside clips",
                     tr.BASIS_SAME_SESSION.why, "The exported model was trained without them",
                     "Same-session test:", "Compared on the set-aside windows", "false alarms/h"):
            self.assertIn(part, report)
        conf = config_of(r)
        same, val = set(conf["same_session_test_clips"]), set(conf["validation_clips"])
        self.assertEqual(cfg.TEST_FRAC, conf["test_fraction"])
        self.assertFalse(same & val)                              # No clip in both
        self.assertTrue(all(n >= 1 for n in per_class(same).values()), same)
        rows = read_matrix(r.run_dir / "confusion_matrix_same_session.csv")
        self.assertEqual({"same-session estimate"}, {row["basis"] for row in rows})
        # The CSV's windows total = the windows of the set-aside clips, cut again here.
        ws = wn.build_windows(r.run_dir / "synthetic_data", ["syn_1"],
                              wn.WindowOptions(decimate=1))
        self.assertEqual(int(np.isin(ws.clip_ids, sorted(same)).sum()),
                         sum(int(row["windows"]) for row in rows))
        header = (r.run_dir / "model_data.h").read_text(encoding="utf-8")
        self.assertIn("// Same-session test, set aside and not trained on:", header)
        self.assertIn("set-aside window of syn_1/", header)         # Self-test windows

    def test_fraction_0_falls_back_to_validation(self):
        """TRN-7: --test-fraction 0 with one session labels the matrix "validation only"."""
        r = tr.run_training(small_opts(self.tmp, sessions=["syn_1"], test_fraction=0.0))
        self.assertEqual(tr.EXIT_WRITTEN, r.exit_code)
        report = r.report_path.read_text(encoding="utf-8")
        for part in ("3. Window scores [validation only, optimistic] (validation windows",
                     tr.BASIS_VALIDATION.why, "nothing was set aside for testing (the test "
                     "fraction is 0)", "Missing: no held-out or set-aside clips."):
            self.assertIn(part, report)
        self.assertTrue((r.run_dir / "confusion_matrix_validation.csv").is_file())
        conf = config_of(r)
        self.assertEqual([], conf["same_session_test_clips"])
        self.assertEqual(0.0, conf["test_fraction"])

    def test_one_clip_class_falls_back_to_validation(self):
        """TRN-7: a class with 1 clip sets nothing aside; the matrix is "validation only"."""
        r = tr.run_training(small_opts(self.tmp, sessions=["syn_1"], synth_clips_per_class=1))
        self.assertEqual(tr.EXIT_WRITTEN, r.exit_code)
        report = r.report_path.read_text(encoding="utf-8")
        self.assertIn("3. Window scores [validation only, optimistic]", report)
        self.assertIn("(fewer than 2 clips of POTHOLE, SPEED_BUMP)", report)
        self.assertEqual([], config_of(r)["same_session_test_clips"])
        rows = {row["true_class"]: row
                for row in read_matrix(r.run_dir / "confusion_matrix_validation.csv")}
        self.assertEqual(("0", ""), (rows["POTHOLE"]["windows"], rows["POTHOLE"]["recall_pct"]))
        self.assertGreater(int(rows["NONE"]["windows"]), 0)

    def test_no_matplotlib(self):
        """TRN-8: without matplotlib the CSV, console table and model_data.h are still written."""
        out = io.StringIO()
        with no_matplotlib(), contextlib.redirect_stdout(out):
            r = tr.run_training(small_opts(self.tmp, sessions=["syn_1"]))
        self.assertEqual(tr.EXIT_WRITTEN, r.exit_code)
        self.assertTrue((r.run_dir / "confusion_matrix_same_session.csv").is_file())
        self.assertFalse((r.run_dir / "confusion_matrix_same_session.png").exists())
        self.assertTrue((r.run_dir / "model_data.h").is_file())
        self.assertNotEqual(self.old, (self.tmp / "model_data.h").read_bytes())
        report = r.report_path.read_text(encoding="utf-8")
        self.assertIn("No confusion_matrix_same_session.png: %s." % tr.NO_MATPLOTLIB, report)
        console = out.getvalue()
        self.assertIn("Confusion matrix [same-session estimate]", console)
        self.assertIn("Confusion matrix (rows: true class, columns: top class):", console)
        self.assertIn("No confusion_matrix_same_session.png: %s." % tr.NO_MATPLOTLIB, console)

    def test_bad_op_leaves_old_file(self):
        r = tr.run_training(small_opts(self.tmp, fault="bad-op"))
        self.assertEqual(tr.EXIT_EXPORT_FAILED, r.exit_code)
        self.assertEqual(self.old, (self.tmp / "model_data.h").read_bytes())
        self.assertFalse((r.run_dir / "model_data.h").exists())
        self.assertIn("FAILED (allowed ops)", r.report_path.read_text(encoding="utf-8"))

    def test_mismatch_leaves_old_file(self):
        r = tr.run_training(small_opts(self.tmp, fault="mismatch"))
        self.assertEqual(tr.EXIT_EXPORT_FAILED, r.exit_code)
        self.assertEqual(self.old, (self.tmp / "model_data.h").read_bytes())
        self.assertIn("FAILED (TFLite matches Keras)", r.report_path.read_text(encoding="utf-8"))

    def test_empty_class_stops(self):
        r = tr.run_training(small_opts(self.tmp, sessions=[cfg.SYNTH_NO_NONE_SESSION]))
        self.assertEqual(tr.EXIT_STOPPED, r.exit_code)
        self.assertIn("no NONE windows", r.report_path.read_text(encoding="utf-8"))
        self.assertFalse((r.run_dir / "model.keras").exists())
        self.assertEqual(self.old, (self.tmp / "model_data.h").read_bytes())

    def test_no_held_out_none(self):
        r = tr.run_training(small_opts(self.tmp, sessions=["syn_1", cfg.SYNTH_NO_NONE_SESSION],
                                       test_sessions=[cfg.SYNTH_NO_NONE_SESSION]))
        report = r.report_path.read_text(encoding="utf-8")
        self.assertIn("No held-out NONE clips: false alarms per hour is missing.", report)
        self.assertIn("missing", report.split("false alarms/h")[-1])


if __name__ == "__main__":
    unittest.main()
