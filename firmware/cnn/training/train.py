"""
File:        train.py
Authors:     Henry (owner); first draft written with Claude
Date:        2026-12-01
Version:     0.3.0
Change:      0.3.0 (confusion-matrix-handoff.md; owner, 2026-12-01): every run
             that trains makes a labeled confusion matrix. With one session,
             TEST_FRAC of each class's clips is set aside as a same-session
             test before the validation split (--test-fraction F, 0 = off).
             The matrix uses the best windows there are (held-out sessions,
             then the same-session test clips, then the validation clips),
             says which in its label, and is printed, written in report.txt
             and saved as confusion_matrix_<basis>.csv (and .png when
             matplotlib imports; it is not in requirements.txt). The
             same-session clips are used like held-out clips for the
             streaming test, the export comparison and the self-test windows.
             0.2.0 (training-live-inference-handoff.md, request E): a new
             program. The request-3 train.py (retired 2026-11-23) is in git
             under the tag pre-manual-overhaul; none of it is reused.
Adapted from: set_determinism() and class_weights() in
             Python/codegen_task/toolkit.py of ml-on-device-playground,
             https://github.com/jake-g/ml-on-device-playground (branch
             codegen-classroom, commit 47092aa), MIT License, Copyright (c)
             2025 Anandghan; see LICENSE-ml-on-device-playground.txt in this
             folder. Kept: seeding Python, NumPy and TensorFlow and turning on
             TensorFlow's deterministic ops; balanced class weights (total /
             (classes x count)). Changed: tf.keras.utils.set_random_seed()
             seeds all three; no legacy-Adam swap; a class with no windows
             stops the run instead of getting the mean weight.
Description: One command from saved clips to model_data.h (request E):
             1. Picks the sessions: all (or --sessions), the newest held out
                for testing (or --test-sessions). "Newest" means its clips hold
                the latest press time (session names need not be dates).
             2. Cuts windows with windows.py (request C, unchanged), always at
                416 Hz (P1).
             3. With one session (none held out), sets aside TEST_FRAC (or
                --test-fraction) of each class's clips as a same-session test:
                whole clips, at least 1 per class, always leaving 1 to train
                on, nothing if any class has fewer than 2 clips (TRAIN_SEED,
                its own random stream). Stops before training if a class has
                no training windows.
             4. Holds out VAL_FRAC of the remaining training clips (whole
                clips, per class, TRAIN_SEED) for early stopping. Class
                weights from the window counts. Per-channel mean and standard
                deviation of the training windows, frozen into the model (P1).
             5. Trains the fixed model (E1, P5; settings in cnn_config),
                deterministically.
             6. Tests the way the board runs (evaluate.py). Confusion matrix
                on the best windows there are, labeled: "test" (held-out
                sessions), "same-session estimate" (the clips set aside in 3)
                or "validation only, optimistic" (the validation clips); none
                if there are none of these. Streaming detection, false alarms
                per hour and the cutoff table on the held-out or set-aside
                clips. Nothing is picked (P8).
             7. Converts to float32 TFLite and runs the export checks
                (export.py). Only if all pass is model_data.h written, to the
                run folder and to firmware-bench/model_data.h, swapped in whole.
                A failed check leaves the old file untouched.
             8. Writes report.txt, windows_report.csv, model.keras,
                model.tflite, config.json and confusion_matrix_<basis>.csv
                (and .png when matplotlib imports) to
                runs/<YYYYMMDD-HHMMSS>/ (git-ignored).
             Clip files are only read. --synthetic trains on synthetic clips
             written inside the run folder, never into data/, and its
             MODEL_VERSION starts with "synthetic-".

             Command line (from this folder; README.md has both shells):
               python train.py [--sessions S ...] [--test-sessions S ...]
                               [--test-fraction F] [--synthetic]
                               [--data-dir DIR]
             Exit code: 0 model_data.h written; 1 an export check failed;
             2 stopped before training (the report says why).
"""

# ============================================================================
# Imports
# ============================================================================

from __future__ import annotations

import argparse
import csv
import datetime
import json
import os
import platform
import subprocess
import sys
import textwrap
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import numpy as np

HERE = Path(__file__).resolve().parent
for _p in (HERE, HERE.parent, HERE.parent / "cnn_record_gui"):   # evaluate; cnn_config; clip_file
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cnn_config as cfg  # noqa: E402  (needs the path above)
import evaluate as ev  # noqa: E402
import export as ex  # noqa: E402
import windows as wn  # noqa: E402
from clip_file import ClipFacts, clip_header, load_clip  # noqa: E402
from take_store import TakeStore, read_header  # noqa: E402

# ============================================================================
# Constants
# ============================================================================

VERSION = "0.3.0"

NONE_LABEL = wn.NONE_LABEL
EVENT_LABELS = wn.EVENT_LABELS
MODEL_HOP = int(round(cfg.INFER_HOP_S * cfg.MODEL_RATE_HZ))   # 208

# Test hooks (TRN-4). bad-op puts a tanh layer (TFLite op TANH, not on the
# allowed list) into the model; mismatch adds MISMATCH_SHIFT to every TFLite
# probability before the Keras comparison.
FAULTS = ("bad-op", "mismatch")
MISMATCH_SHIFT = 1e-3

# Exit codes.
EXIT_WRITTEN = 0
EXIT_EXPORT_FAILED = 1
EXIT_STOPPED = 2

# cnn_config values copied into each run's config.json.
CONFIG_KEYS = ("CLASSES", "MODEL_RATE_HZ", "MODEL_WINDOW", "MODEL_CHANNELS", "MODEL_POOL_IN",
               "MODEL_CONV", "MODEL_DROPOUT", "TRAIN_LEARNING_RATE", "TRAIN_BATCH",
               "TRAIN_MAX_EPOCHS", "TRAIN_PATIENCE", "TRAIN_SEED", "VAL_FRAC", "TEST_FRAC",
               "INFER_HOP_S", "DET_LOCKOUT_S", "CUTOFFS", "TFLM_ALLOWED_OPS",
               "MAX_TFLITE_BYTES", "TFLITE_MATCH_TOL", "MODEL_TEST_N", "SYNTH_CLIPS_PER_CLASS",
               "SYNTH_LONG_NONE_S", "SYNTH_SEED")

# Third word of the same-session test split's seed, [TRAIN_SEED, class, this],
# so the split has its own random stream (the validation split uses
# [TRAIN_SEED, class]). Any nonzero value works. It must not be 0: NumPy's
# SeedSequence pads short seeds with zeros, so [seed, class, 0] could be the
# same generator as [seed, class].
TEST_SPLIT_STREAM = 0x7E57

# Why a run has no confusion_matrix_<suffix>.png.
NO_MATPLOTLIB = ("matplotlib is not installed (it is not in requirements.txt; installing it "
                 "needs owner approval, P4)")

# The PNG's look: one blue hue from light (0% of the row) to dark (all of it),
# 13 steps; dark text on light cells and white text on dark ones, whichever
# has more contrast; a gray cell for a row with no windows; a white gap
# around each cell (a share of the cell's width).
_PNG_BLUES = ("#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced",
              "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e")
_PNG_SURFACE = "#ffffff"
_PNG_INK = "#191919"
_PNG_INK_2 = "#666666"
_PNG_INK_ON_DARK = "#ffffff"
_PNG_EMPTY = "#efefef"
_PNG_GAP = 0.012

# Synthetic clips: shapes and noise like the simulated device's
# (cnn_record_gui/sim_source.py, SimDevice._shape() and _sample()).
_SYN_PRESS_MS = 1_795_000_000_000   # Fixed press-time base, so files are the same every run
_SYN_DAY_MS = 86_400_000            # Sessions one day apart: the last one is the newest
_SYN_EVENT_S = 0.6                  # Event length (sim_source _EVENT_S)
_SYN_NOSE_DOWN_SIGN = -1.0          # Bench mapping: nose down is a negative pitch rate
_SYN_NOISE = (0.02, 1.5, 1.5)       # Sensor noise: z_hp (g), roll, pitch (dps)
_SYN_DELAY_S = (0.3, 3.5)           # Event start after the press
_SYN_WOBBLES_PER_6S = 1.5           # Small symmetric road wobbles on every clip
_SYN_BOOT = ("BOOT,fw=synthetic,odr=416,acc_fs=16,gyr_fs=500,hpf_hz=0.50,settle_ms=2000,"
             "bias_max=10.0,vert=az,roll=gy,pitch=gx,l_dec=4,tx_buf=32768,out_q=256,"
             "perf_ms=10000,imu_retry_ms=500,imu_good_reads=3,seg_ms=1000,cfg_ms=5000,"
             "ble=RoadQuality")

# ============================================================================
# Classes
# ============================================================================


class TrainStop(Exception):
    """The run stops before training. The message says why (exit code 2)."""


@dataclass
class RunOptions:
    """One run's choices. The defaults are what `python train.py` does."""
    sessions: Optional[list] = None        # Sessions to use (None: all, or the synthetic default)
    test_sessions: Optional[list] = None   # Held out (None: the newest, if there are 2+)
    test_fraction: Optional[float] = None  # One-session test share (None: TEST_FRAC; 0: off)
    data_dir: Path = cfg.DATA_DIR
    synthetic: bool = False
    fault: Optional[str] = None            # One of FAULTS: test hooks only
    model_data_path: Path = cfg.MODEL_DATA_PATH
    runs_dir: Path = cfg.TRAIN_RUNS_DIR
    max_epochs: int = cfg.TRAIN_MAX_EPOCHS            # Tests shorten these three
    synth_clips_per_class: int = cfg.SYNTH_CLIPS_PER_CLASS
    synth_long_s: float = cfg.SYNTH_LONG_NONE_S
    verbose: int = 2                       # Keras: one line per epoch


@dataclass
class RunResult:
    """What a run produced."""
    run_id: str
    run_dir: Path
    exit_code: int                         # EXIT_WRITTEN, EXIT_EXPORT_FAILED or EXIT_STOPPED
    model_version: str
    report_path: Path


@dataclass
class FitInfo:
    """How training went."""
    epochs_run: int
    validated: bool                        # False: no validation clips, no early stopping
    best_epoch: Optional[int] = None       # 1-based
    best_val_loss: Optional[float] = None
    best_val_acc: Optional[float] = None
    stopped_early: bool = False


@dataclass(frozen=True)
class Basis:
    """Which windows a confusion matrix was built on, and how far to trust it."""
    label: str                             # Section titles, console, the CSV's basis column
    suffix: str                            # confusion_matrix_<suffix>.csv and .png
    kind: str                              # "<kind> windows" and "<kind> clips" in the report
    why: str                               # The sentence under the matrix


# The bases, best first (confusion-matrix-handoff.md, design 2).
BASIS_TEST = Basis(
    "test", "test", "held-out",
    "test: these windows come from the held-out session(s), used neither for training nor "
    "for early stopping.")
BASIS_SAME_SESSION = Basis(
    "same-session estimate", "same_session", "set-aside",
    "same-session estimate: these clips were set aside from the training session and never "
    "trained on, but they share its road, day and mount, so expect a new drive to score "
    "lower.")
BASIS_VALIDATION = Basis(
    "validation only, optimistic", "validation", "validation",
    "validation only, optimistic: these are the early-stopping clips, and training kept the "
    "epoch that scored best on them, so they overstate how well the model does.")


class Report:
    """report.txt's body, built a section at a time."""

    def __init__(self) -> None:
        self.lines = []

    def add(self, *lines: str) -> None:
        """@param lines  Lines to append."""
        self.lines.extend(lines)

    def section(self, title: str) -> None:
        """@param title  Starts a new titled section."""
        self.lines += ["", title, "=" * len(title)]

# ============================================================================
# Functions: run folder and facts
# ============================================================================


def new_run(runs_dir: Path) -> tuple:
    """
    @param runs_dir  Folder of run folders.
    @return (run ID YYYYMMDD-HHMMSS, its new folder). A second run in the same
            second gets -2, -3, ...
    """
    base = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_id, k = base, 2
    while (runs_dir / run_id).exists():
        run_id, k = "%s-%d" % (base, k), k + 1
    path = runs_dir / run_id
    path.mkdir(parents=True)
    return run_id, path


def git_commit() -> str:
    """@return The checkout's short commit, with a note if tracked files changed, or "unknown"."""
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=HERE,
                             capture_output=True, text=True, timeout=10)
        if sha.returncode != 0:
            return "unknown"
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                               cwd=HERE, capture_output=True, text=True, timeout=10)
        note = " (uncommitted changes)" if dirty.stdout.strip() else ""
        return sha.stdout.strip() + note
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _tf():
    """@return The tensorflow module, imported quietly (only training needs it)."""
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    import tensorflow as tf  # pylint: disable=import-outside-toplevel
    tf.get_logger().setLevel("ERROR")
    return tf

# ============================================================================
# Functions: synthetic clips
# ============================================================================


def _syn_event(rng: np.random.Generator, label: str, rate: float) -> np.ndarray:
    """
    One event's added movement, as sim_source's _shape(): a ringing bump with
    the bench mapping's signs (pothole: drop, nose down then up; speed bump:
    the reverse).
    @param rng    Random generator (amplitude).
    @param label  "POTHOLE" or "SPEED_BUMP".
    @param rate   Sample rate.
    @return (rows, 3) z_hp, roll, pitch to add.
    """
    sign = 1.0 if label == "POTHOLE" else -1.0
    amp = rng.uniform(1.2, 3.0)
    t = np.arange(int(round(_SYN_EVENT_S * rate))) / rate
    ring = np.exp(-t / 0.12)
    z = -sign * amp * ring * np.sin(2 * np.pi * 4 * t)
    pitch = _SYN_NOSE_DOWN_SIGN * sign * 120.0 * ring * np.sin(2 * np.pi * 3 * t)
    roll = 25.0 * ring * np.sin(2 * np.pi * 5 * t)
    return np.stack([z, roll, pitch], axis=1)


def _syn_road(rng: np.random.Generator, rows: int, rate: float) -> np.ndarray:
    """
    Sensor noise plus small symmetric road wobbles (a Gaussian envelope on a
    cosine, both signs, well below an event), on every clip so they are no
    class cue.
    @param rng   Random generator.
    @param rows  Rows.
    @param rate  Sample rate.
    @return (rows, 3) z_hp, roll, pitch.
    """
    out = rng.normal(0.0, 1.0, (rows, 3)) * np.array(_SYN_NOISE)
    t = np.arange(rows) / rate
    for _ in range(int(rng.poisson(_SYN_WOBBLES_PER_6S * rows / (6.0 * rate)))):
        d = t - rng.uniform(0.0, rows / rate)
        w = rng.uniform(0.05, 0.4) * np.exp(-0.5 * (d / 0.05) ** 2) * \
            np.cos(2 * np.pi * rng.uniform(6.0, 12.0) * d)
        out[:, 0] += w
        out[:, 2] += 30.0 * w
    return out


def _syn_write(path: Path, label: str, session: str, source: str, model: np.ndarray,
               first_n: int, press_row: Optional[int], press_ms: int, rate: float,
               pre_s: float, post_s: float) -> None:
    """
    Writes one synthetic clip_v1 file with the record GUI's own header code.
    Raw columns follow sim_source: az = 1 g + z_hp, gx = pitch + 0.4,
    gy = roll - 0.3 (gyro bias in), every row ok.
    @param path       File to write.
    @param label      Its class.
    @param session    Session name.
    @param source     cfg.SOURCE_MANUAL or cfg.SOURCE_LONG.
    @param model      (rows, 3) z_hp, roll, pitch.
    @param first_n    Sample count of the first row.
    @param press_row  Row of the press (manual clips), or None.
    @param press_ms   Press (or long-recording start) time, epoch ms.
    @param rate       Sample rate.
    @param pre_s      Seconds before the press.
    @param post_s     Seconds after it (a long recording: its length).
    """
    rows = model.shape[0]
    n = np.arange(first_n, first_n + rows, dtype=np.int64)
    facts = ClipFacts()
    for v in n.tolist():
        facts.add(v, True)
    long_rec = source == cfg.SOURCE_LONG
    head = clip_header(source, label, session, press_ms,
                       None if press_row is None else int(n[press_row]), press_row, pre_s,
                       post_s, rate, facts, _SYN_BOOT, "synthetic",
                       stop_epoch_ms=press_ms + int(round(post_s * 1000)) if long_rec else None)
    body = "".join("%d,%d,0.0010,-0.0020,%.4f,%.4f,%.4f,0.2000,%.4f,%.4f,%.4f,1\n"
                   % (nv, int(round(nv * 1e6 / rate)), 1.0 + z, p + 0.4, r - 0.3, z, r, p)
                   for nv, (z, r, p) in zip(n.tolist(), model.tolist()))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(head + body)


def make_synthetic(data_dir: Path, clips_per_class: int = cfg.SYNTH_CLIPS_PER_CLASS,
                   long_s: float = cfg.SYNTH_LONG_NONE_S, seed: int = cfg.SYNTH_SEED) -> list:
    """
    Writes the synthetic sessions (cfg.SYNTH_SESSIONS) into data_dir. Each has
    clips_per_class manual clips per class (1 s before, 5 s after the press,
    the event 0.3 to 3.5 s after it) and one long NONE recording of long_s;
    SYNTH_NO_NONE_SESSION has no NONE clips. Every clip has its own seeded
    generator, so the files are byte-identical every run.
    @param data_dir         Folder to create the session folders in.
    @param clips_per_class  Manual clips per class and session.
    @param long_s           Length of each long NONE recording, s (0: none).
    @param seed             Base seed.
    @return The session names.
    """
    rate = float(cfg.MODEL_RATE_HZ)
    pre = int(round(cfg.MANUAL_PRE_S * rate))
    rows = pre + int(round(cfg.MANUAL_POST_S * rate))
    press_row = pre - 1                       # The press sample is the last pre row
    for si, session in enumerate(cfg.SYNTH_SESSIONS):
        folder = Path(data_dir) / session
        folder.mkdir(parents=True, exist_ok=True)
        with_none = session != cfg.SYNTH_NO_NONE_SESSION
        for ci, label in enumerate(cfg.CLASSES):
            if label == NONE_LABEL and not with_none:
                continue
            for k in range(clips_per_class):
                rng = np.random.default_rng([seed, si, ci, k])
                model = _syn_road(rng, rows, rate)
                if label != NONE_LABEL:
                    shape = _syn_event(rng, label, rate)
                    start = press_row + int(round(rng.uniform(*_SYN_DELAY_S) * rate))
                    stop = min(rows, start + len(shape))
                    model[start:stop] += shape[:stop - start]
                _syn_write(folder / ("%s-%d.csv" % (label, k + 1)), label, session,
                           cfg.SOURCE_MANUAL, model, first_n=1_000_000 * (ci + 1) + 10_000 * k,
                           press_row=press_row,
                           press_ms=_SYN_PRESS_MS + si * _SYN_DAY_MS + (ci * 1000 + k) * 10_000,
                           rate=rate, pre_s=cfg.MANUAL_PRE_S, post_s=cfg.MANUAL_POST_S)
        if with_none and long_s > 0:
            rng = np.random.default_rng([seed, si, 99])
            model = _syn_road(rng, int(round(long_s * rate)), rate)
            _syn_write(folder / ("%s-%d.csv" % (NONE_LABEL, clips_per_class + 1)), NONE_LABEL,
                       session, cfg.SOURCE_LONG, model, first_n=50_000_000, press_row=None,
                       press_ms=_SYN_PRESS_MS + si * _SYN_DAY_MS + 50_000_000, rate=rate,
                       pre_s=0.0, post_s=long_s)
    return list(cfg.SYNTH_SESSIONS)

# ============================================================================
# Functions: sessions and splits
# ============================================================================


def session_press_ms(data_dir: Path, session: str) -> int:
    """
    @param data_dir  Data folder.
    @param session   Session name.
    @return The latest press_epoch_ms in the session's clip headers, or -1.
    """
    best = -1
    for path in sorted((Path(data_dir) / session).glob("*.csv")):
        try:
            value = read_header(path).get("press_epoch_ms", "")
        except OSError:
            continue
        if value.strip().isdigit():
            best = max(best, int(value))
    return best


def choose_sessions(available: list, sessions: Optional[list], test_sessions: Optional[list],
                    press_ms: dict) -> tuple:
    """
    @param available      Session folders that exist.
    @param sessions       Chosen sessions, or None for all.
    @param test_sessions  Sessions to hold out, or None for the newest (only
                          when two or more are chosen).
    @param press_ms       Session -> latest press time (session_press_ms()).
    @return (training sessions, held-out sessions), each sorted.
    @raise TrainStop if a session is missing or nothing is left to train on.
    """
    chosen = list(sessions) if sessions else list(available)
    named = chosen + list(test_sessions or [])
    missing = sorted(set(s for s in named if s not in available))
    if missing:
        raise TrainStop("session(s) not found: %s (found: %s)"
                        % (", ".join(missing), ", ".join(available) or "none"))
    if not chosen:
        raise TrainStop("no sessions to train on")
    if test_sessions:
        test = sorted(set(test_sessions))
        chosen = sorted(set(chosen) | set(test))
    elif len(chosen) >= 2:
        test = [max(chosen, key=lambda s: (press_ms.get(s, -1), s))]
    else:
        test = []
    train = sorted(s for s in chosen if s not in test)
    if not train:
        raise TrainStop("every chosen session is held out for testing: nothing left to "
                        "train on")
    return train, test


def validation_clips(clip_ids: np.ndarray, y: np.ndarray, frac: float, seed: int,
                     n_classes: int) -> set:
    """
    E2: whole clips for early stopping, per class, so each class with two or
    more clips gives at least one and keeps at least one for training.
    @param clip_ids   (windows,) clip of each training-session window.
    @param y          (windows,) class of each.
    @param frac       Share of each class's clips.
    @param seed       Seed (with the class index, so classes do not affect each other).
    @param n_classes  Number of classes.
    @return The validation clip IDs.
    """
    out = set()
    for k in range(n_classes):
        ids = sorted(set(clip_ids[y == k].tolist()))
        if len(ids) < 2:
            continue
        n_val = min(len(ids) - 1, max(1, int(round(frac * len(ids)))))
        pick = np.random.default_rng([seed, k]).permutation(len(ids))[:n_val]
        out.update(ids[i] for i in pick)
    return out


def same_session_test_clips(clip_ids: np.ndarray, y: np.ndarray, frac: float, seed: int,
                            n_classes: int) -> set:
    """
    The one-session test split (confusion-matrix-handoff.md, design 1): whole
    clips, never single windows (a clip's windows are near copies, so a split
    clip leaks into training). Per class, round(frac x clips), at least 1 and
    always leaving 1 to train on. Nothing at all if frac is 0 or any class has
    fewer than 2 clips. Each class draws from its own generator,
    [seed, class, TEST_SPLIT_STREAM], so this split never shares a random
    stream with validation_clips().
    @param clip_ids   (windows,) clip of each training-session window.
    @param y          (windows,) class of each.
    @param frac       Share of each class's clips, 0 <= frac < 1.
    @param seed       Seed (TRAIN_SEED).
    @param n_classes  Number of classes.
    @return The clip IDs set aside (empty if nothing could be).
    @raise ValueError if frac is outside 0 <= frac < 1.
    """
    if not 0.0 <= frac < 1.0:
        raise ValueError("test fraction must be at least 0 and below 1, not %r" % frac)
    groups = [sorted(set(clip_ids[y == k].tolist())) for k in range(n_classes)]
    if frac == 0.0 or any(len(ids) < 2 for ids in groups):
        return set()
    out = set()
    for k, ids in enumerate(groups):
        n_test = min(len(ids) - 1, max(1, int(round(frac * len(ids)))))
        pick = np.random.default_rng([seed, k, TEST_SPLIT_STREAM]).permutation(len(ids))[:n_test]
        out.update(ids[i] for i in pick)
    return out


def split_clips(clip_ids: np.ndarray, y: np.ndarray, is_test: np.ndarray,
                sessions_held_out: bool, test_frac: float, val_frac: float, seed: int,
                n_classes: int) -> tuple:
    """
    Steps 3 and 4: splits the training-session clips. With no session held
    out, the same-session test clips are set aside first
    (same_session_test_clips()); validation_clips() then draws from the clips
    left, unchanged, so whenever nothing is set aside its picks are exactly
    those of train.py 0.2.0.
    @param clip_ids           (windows,) clip ID of every window.
    @param y                  (windows,) class of each.
    @param is_test            (windows,) True for windows of held-out sessions.
    @param sessions_held_out  True if any session is held out (then nothing is
                              set aside, even if those sessions gave no windows).
    @param test_frac          Same-session test share (TEST_FRAC or --test-fraction).
    @param val_frac           Validation share (VAL_FRAC).
    @param seed               Seed (TRAIN_SEED).
    @param n_classes          Number of classes.
    @return (same-session test clip IDs, validation clip IDs): two sets with no
            clip in both.
    """
    in_sessions = ~is_test
    same = set() if sessions_held_out else same_session_test_clips(
        clip_ids[in_sessions], y[in_sessions], test_frac, seed, n_classes)
    in_train = in_sessions & ~np.isin(clip_ids, sorted(same))
    return same, validation_clips(clip_ids[in_train], y[in_train], val_frac, seed, n_classes)


def class_weights(y: np.ndarray, n_classes: int) -> dict:
    """
    Balanced class weights (Jake's toolkit.class_weights()): total windows /
    (classes x the class's windows).
    @param y          (windows,) class indexes; every class present.
    @param n_classes  Number of classes.
    @return {class index: weight}.
    @raise ValueError if a class has no windows.
    """
    counts = np.bincount(y, minlength=n_classes).astype(float)
    if np.any(counts == 0):
        raise ValueError("a class has no training windows")
    w = counts.sum() / (n_classes * counts)
    return {i: float(w[i]) for i in range(n_classes)}


def channel_stats(x: np.ndarray) -> tuple:
    """
    @param x  (windows, rows, channels) training windows.
    @return (mean, std) per channel, float32; a flat channel gets std 1.
    """
    flat = x.reshape(-1, x.shape[-1]).astype(np.float64)
    std = flat.std(axis=0)
    std = np.where(std > 1e-6, std, 1.0)
    return flat.mean(axis=0).astype(np.float32), std.astype(np.float32)


def clip_counts(clip_ids: np.ndarray, y: np.ndarray, mask: np.ndarray) -> dict:
    """
    @param clip_ids  (windows,) clip IDs ("<session>/<file>").
    @param y         (windows,) classes.
    @param mask      Windows to count.
    @return {class name: clips with at least one window under mask}.
    """
    out = {c: 0 for c in cfg.CLASSES}
    seen = set()
    for cid, k in zip(clip_ids[mask].tolist(), y[mask].tolist()):
        if cid not in seen:
            seen.add(cid)
            out[cfg.CLASSES[k]] += 1
    return out


def _counts_text(counts: dict, unit: str) -> str:
    """@return "POTHOLE 3, SPEED_BUMP 2, NONE 5 <unit>"."""
    return ", ".join("%s %d" % (c, counts.get(c, 0)) for c in cfg.CLASSES) + " " + unit

# ============================================================================
# Functions: model and training
# ============================================================================


def set_determinism(seed: int) -> None:
    """
    Seeds Python, NumPy and TensorFlow and turns on TensorFlow's deterministic
    ops (Jake's toolkit.set_determinism()), so the same clips give the same
    model.
    @param seed  The seed.
    """
    tf = _tf()
    tf.keras.utils.set_random_seed(seed)
    tf.config.experimental.enable_op_determinism()


def build_model(mean: np.ndarray, std: np.ndarray, fault: Optional[str] = None):
    """
    The fixed model (E1; settings in cnn_config, P5). Scaling and
    downsampling are inside it (P1): Normalization becomes TFLite SUB and MUL,
    AveragePooling1D becomes AVERAGE_POOL_2D.
    @param mean   (3,) per-channel mean of the training windows.
    @param std    (3,) per-channel standard deviation.
    @param fault  "bad-op" adds a tanh layer (TFLite TANH, not allowed): TRN-4 only.
    @return A compiled Keras model.
    """
    tf = _tf()
    lay = tf.keras.layers
    inp = lay.Input(shape=(cfg.MODEL_WINDOW, len(cfg.MODEL_CHANNELS)), name="window")
    x = lay.Normalization(axis=-1, mean=mean, variance=np.square(std), name="scale")(inp)
    x = lay.AveragePooling1D(cfg.MODEL_POOL_IN, name="downsample")(x)
    for i, (filters, kernel, pool) in enumerate(cfg.MODEL_CONV, start=1):
        x = lay.Conv1D(filters, kernel, padding="same", activation="relu", name="conv%d" % i)(x)
        if pool:
            x = lay.MaxPooling1D(2, name="pool%d" % i)(x)
    if fault == "bad-op":
        x = lay.Activation("tanh", name="fault_tanh")(x)
    x = lay.GlobalAveragePooling1D(name="average")(x)
    x = lay.Dropout(cfg.MODEL_DROPOUT, name="dropout")(x)
    out = lay.Dense(len(cfg.CLASSES), activation="softmax", name="probs")(x)
    model = tf.keras.Model(inp, out, name="road_cnn")
    model.compile(optimizer=tf.keras.optimizers.Adam(learning_rate=cfg.TRAIN_LEARNING_RATE),
                  loss="sparse_categorical_crossentropy", metrics=["accuracy"])
    return model


def fit(model, x_tr: np.ndarray, y_tr: np.ndarray, x_val: np.ndarray, y_val: np.ndarray,
        weights: dict, max_epochs: int, verbose: int) -> FitInfo:
    """
    Trains with early stopping on the validation loss and the best weights
    restored. Keras 2 restores them only when it stops early, so they are set
    again here after the last epoch too.
    @param model       Compiled model.
    @param x_tr        Training windows.
    @param y_tr        Their classes.
    @param x_val       Validation windows (may be empty: then no early stopping).
    @param y_val       Their classes.
    @param weights     Class weights.
    @param max_epochs  Epoch limit.
    @param verbose     Keras verbosity.
    @return How it went.
    """
    tf = _tf()
    has_val = len(y_val) > 0
    stopper = None
    callbacks = []
    if has_val:
        stopper = tf.keras.callbacks.EarlyStopping(monitor="val_loss",
                                                   patience=cfg.TRAIN_PATIENCE,
                                                   restore_best_weights=True)
        callbacks.append(stopper)
    hist = model.fit(x_tr, y_tr, validation_data=(x_val, y_val) if has_val else None,
                     epochs=max_epochs, batch_size=cfg.TRAIN_BATCH, class_weight=weights,
                     shuffle=True, callbacks=callbacks, verbose=verbose).history
    epochs_run = len(hist["loss"])
    if not has_val:
        return FitInfo(epochs_run=epochs_run, validated=False)
    best = int(np.argmin(hist["val_loss"]))
    if stopper.best_weights is not None:
        model.set_weights(stopper.best_weights)
    return FitInfo(epochs_run=epochs_run, validated=True, best_epoch=best + 1,
                   best_val_loss=float(hist["val_loss"][best]),
                   best_val_acc=float(hist["val_accuracy"][best]),
                   stopped_early=epochs_run < max_epochs)

# ============================================================================
# Functions: confusion matrix
# ============================================================================


def choose_basis(is_test: np.ndarray, is_same: np.ndarray,
                 is_val: np.ndarray) -> Optional[tuple]:
    """
    The confusion matrix's windows, best first (confusion-matrix-handoff.md,
    design 2): the held-out sessions, then the same-session test clips, then
    the validation clips. A set with no windows is skipped.
    @param is_test  (windows,) True for held-out session windows.
    @param is_same  (windows,) True for same-session test windows.
    @param is_val   (windows,) True for validation windows.
    @return (mask, Basis) of the first set with windows, or None if all are empty.
    """
    for mask, basis in ((is_test, BASIS_TEST), (is_same, BASIS_SAME_SESSION),
                        (is_val, BASIS_VALIDATION)):
        if np.any(mask):
            return mask, basis
    return None


def write_matrix_csv(path: Path, basis: Basis, scores: ev.WindowScores, classes: tuple) -> None:
    """
    confusion_matrix_<suffix>.csv: columns basis, true_class, one
    predicted_<class> per class (windows of the true class whose top class it
    was), windows (the row's total) and recall_pct (one decimal, empty for a
    class with no windows); one row per true class.
    @param path     File to write.
    @param basis    Which windows the matrix was built on (its label fills the
                    basis column).
    @param scores   The window scores.
    @param classes  Class names in output order.
    """
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["basis", "true_class"] + ["predicted_%s" % c for c in classes]
                   + ["windows", "recall_pct"])
        for k, c in enumerate(classes):
            r = scores.recall[k]
            w.writerow([basis.label, c] + [int(v) for v in scores.matrix[k]]
                       + [int(scores.matrix[k].sum()), "" if r is None else "%.1f" % (100.0 * r)])


def _hex_rgb(color: str) -> tuple:
    """@return "#rrggbb" as (r, g, b), each 0 to 1."""
    return tuple(int(color[i:i + 2], 16) / 255.0 for i in (1, 3, 5))


def _luminance(rgb: tuple) -> float:
    """
    Relative luminance as WCAG 2 defines it
    (https://www.w3.org/TR/WCAG21/#dfn-relative-luminance).
    @param rgb  (r, g, b[, a]), each 0 to 1, sRGB; alpha is ignored.
    @return 0 (black) to 1 (white).
    """
    lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb[:3]]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _ink_for(rgb: tuple) -> str:
    """
    @param rgb  A cell's fill, (r, g, b[, a]), each 0 to 1.
    @return _PNG_INK or _PNG_INK_ON_DARK, whichever has the higher WCAG 2
            contrast ratio, (lighter + 0.05) / (darker + 0.05), on the fill.
    """
    fill = _luminance(rgb)
    dark = _luminance(_hex_rgb(_PNG_INK))
    light = _luminance(_hex_rgb(_PNG_INK_ON_DARK))
    on_dark = (max(fill, dark) + 0.05) / (min(fill, dark) + 0.05)
    on_light = (max(fill, light) + 0.05) / (min(fill, light) + 0.05)
    return _PNG_INK if on_dark >= on_light else _PNG_INK_ON_DARK


def write_matrix_png(path: Path, basis: Basis, scores: ev.WindowScores, classes: tuple,
                     subtitle: str) -> Optional[str]:
    """
    confusion_matrix_<suffix>.png: each cell shows its window count and its
    share of the row (the true class), shaded by that share on one
    light-to-dark blue scale (0 to 100%, with a colour bar); a row with no
    windows is gray. The title carries the basis label and the footnote its
    sentence. Uses matplotlib's object interface only (the Agg renderer; no
    window opens). matplotlib is optional: it is not in requirements.txt and
    installing it needs owner approval (P4).
    @param path      File to write.
    @param basis     Which windows the matrix was built on.
    @param scores    The window scores.
    @param classes   Class names in output order.
    @param subtitle  The line under the title (model and window count).
    @return None if written; otherwise why not (NO_MATPLOTLIB, or the drawing
            error). The run carries on either way.
    """
    try:
        # pylint: disable=import-outside-toplevel
        from matplotlib.cm import ScalarMappable
        from matplotlib.colors import LinearSegmentedColormap, Normalize
        from matplotlib.figure import Figure
        from matplotlib.patches import Rectangle
    except ImportError:
        return NO_MATPLOTLIB
    except Exception as err:  # pylint: disable=broad-except
        # A broken install (not just a missing one) must not stop the run either.
        return "matplotlib did not import (%s: %s)" % (type(err).__name__, err)
    try:
        k = len(classes)
        counts = np.asarray(scores.matrix, dtype=np.int64)
        totals = counts.sum(axis=1)
        cmap = LinearSegmentedColormap.from_list("road_blues", _PNG_BLUES)
        norm = Normalize(vmin=0.0, vmax=1.0)
        fig = Figure(figsize=(1.6 * k + 2.8, 1.4 * k + 2.4), dpi=150, layout="constrained")
        fig.set_facecolor(_PNG_SURFACE)
        ax = fig.add_subplot()
        ax.set_facecolor(_PNG_SURFACE)
        for i in range(k):
            for j in range(k):
                if totals[i] > 0:
                    share = float(counts[i, j]) / float(totals[i])     # 0 to 1, as the bar
                    fill, share_text = cmap(share), "%.1f%%" % (100.0 * share)
                else:
                    fill, share_text = _hex_rgb(_PNG_EMPTY), "-"
                ax.add_patch(Rectangle((j + _PNG_GAP, i + _PNG_GAP), 1 - 2 * _PNG_GAP,
                                       1 - 2 * _PNG_GAP, facecolor=fill, edgecolor="none"))
                ink = _ink_for(fill)
                ax.text(j + 0.5, i + 0.43, "%d" % counts[i, j], ha="center", va="center",
                        fontsize=14, color=ink)
                ax.text(j + 0.5, i + 0.67, share_text, ha="center", va="center", fontsize=9,
                        color=ink)
        ax.set_xlim(0, k)
        ax.set_ylim(k, 0)                                   # First class at the top
        ax.set_aspect("equal")
        ax.set_xticks(np.arange(k) + 0.5)
        ax.set_xticklabels(list(classes))
        ax.set_yticks(np.arange(k) + 0.5)
        ax.set_yticklabels(["%s\n%d windows" % (c, t) for c, t in zip(classes, totals)])
        ax.tick_params(length=0, labelsize=9, colors=_PNG_INK)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.set_xlabel("Top class (the model's answer)", fontsize=9, color=_PNG_INK_2)
        ax.set_ylabel("True class", fontsize=9, color=_PNG_INK_2)
        ax.set_title("Confusion matrix [%s]" % basis.label, loc="left", fontsize=12,
                     color=_PNG_INK, pad=22)
        ax.annotate(subtitle, xy=(0, 1), xycoords="axes fraction", xytext=(0, 6),
                    textcoords="offset points", ha="left", va="bottom", fontsize=9,
                    color=_PNG_INK_2)
        bar = fig.colorbar(ScalarMappable(norm=norm, cmap=cmap), ax=ax, shrink=0.8, pad=0.04)
        bar.set_ticks([0.0, 0.25, 0.5, 0.75, 1.0])
        bar.set_ticklabels(["0%", "25%", "50%", "75%", "100%"])
        bar.set_label("Share of the true class's windows", fontsize=9, color=_PNG_INK_2)
        bar.ax.tick_params(length=0, labelsize=8, colors=_PNG_INK_2)
        bar.outline.set_visible(False)
        fig.supxlabel(textwrap.fill(basis.why, 95), x=0.02, ha="left", fontsize=8,
                      color=_PNG_INK_2)
        fig.savefig(path, facecolor=_PNG_SURFACE)
    except Exception as err:  # pylint: disable=broad-except
        # An optional picture must never stop a run before model_data.h is
        # written. A half-written file is removed; the report says why.
        Path(path).unlink(missing_ok=True)
        return "drawing it failed (%s: %s)" % (type(err).__name__, err)
    return None


def _matrix_section(body: Report, run_dir: Path, pick: Optional[tuple], ws: wn.WindowSet,
                    predict, model_version: str) -> None:
    """
    Section 3: the confusion matrix on the windows choose_basis() picked,
    labeled in the title, printed to the console, added to the report with the
    basis sentence, and saved as confusion_matrix_<suffix>.csv and .png (the
    PNG only if matplotlib imports; the report says why not).
    @param body           The report.
    @param run_dir        The run folder.
    @param pick           choose_basis() output: (mask, Basis), or None.
    @param ws             The WindowSet.
    @param predict        Function: (m, window, channels) -> (m, classes) probabilities.
    @param model_version  For the PNG's subtitle.
    """
    if pick is None:
        reason = ("no held-out, set-aside or validation windows (each class has at most 1 "
                  "training clip)")
        body.section("3. Window scores")
        body.add("Missing: %s, so there is no confusion matrix." % reason)
        print("No confusion matrix: %s." % reason)
        return
    mask, basis = pick
    n = int(mask.sum())
    body.section("3. Window scores [%s] (%s windows, top class)" % (basis.label, basis.kind))
    scores = ev.window_scores(ws.y[mask], predict(ws.X[mask]), len(cfg.CLASSES))
    csv_name = "confusion_matrix_%s.csv" % basis.suffix
    png_name = "confusion_matrix_%s.png" % basis.suffix
    write_matrix_csv(run_dir / csv_name, basis, scores, cfg.CLASSES)
    why_not = write_matrix_png(run_dir / png_name, basis, scores, cfg.CLASSES,
                               "Model %s, %d %s windows" % (model_version, n, basis.kind))
    if why_not is None:
        files = "Saved as %s and %s." % (csv_name, png_name)
    else:
        files = "Saved as %s. No %s: %s." % (csv_name, png_name, why_not)
    lines = ev.format_scores(scores, cfg.CLASSES) + [basis.why, files]
    body.add(*lines)
    print("Confusion matrix [%s] (%d %s windows):" % (basis.label, n, basis.kind))
    print("\n".join(lines))

# ============================================================================
# Functions: the run
# ============================================================================


def _stream_clips(data_dir: Path, ws: wn.WindowSet, wanted: set) -> list:
    """
    @param data_dir  Data folder.
    @param ws        The WindowSet (its report lists every file read).
    @param wanted    Clip IDs ("<session>/<file>") to scan: every file of the
                     held-out sessions, or the same-session test clips.
    @return evaluate.ClipData for every readable, labeled file among them.
    """
    out = []
    for rep in ws.report:
        if ("%s/%s" % (rep.session, rep.file) not in wanted or rep.label not in cfg.CLASSES
                or not rep.kind):
            continue
        try:
            clip = load_clip(Path(data_dir) / rep.session / rep.file)
        except (OSError, ValueError):
            continue
        out.append(ev.ClipData(clip_id="%s/%s" % (rep.session, rep.file), label=clip.label,
                               model=clip.model, n=clip.n, ok=clip.ok, rate_hz=clip.rate_hz))
    return out


def _self_test_windows(y: np.ndarray, sets: list) -> list:
    """
    MODEL_TEST_N windows for the board's boot self-test: per class, the first
    window of the first set that has one (held-out, then same-session test,
    then validation, then training).
    @param y     (windows,) classes.
    @param sets  [(mask, name)] in preference order.
    @return [(window index, set name)] in class order.
    """
    out = []
    for k in range(len(cfg.CLASSES)):
        for mask, name in sets:
            idx = np.flatnonzero(mask & (y == k))
            if len(idx):
                out.append((int(idx[0]), name))
                break
    return out


def _window_counts(ws: wn.WindowSet, mask: np.ndarray) -> dict:
    """@return {class name: windows under mask}."""
    return {c: int(np.sum(mask & (ws.y == k))) for k, c in enumerate(cfg.CLASSES)}


def _data_section(body: Report, data_dir_text: str, ws: wn.WindowSet, train: list,
                  test: list, is_tr: np.ndarray, is_val: np.ndarray,
                  is_test: np.ndarray, is_same: np.ndarray) -> None:
    """Adds section 1 (data) to the report (a same-session test line if clips were set aside)."""
    body.section("1. Data")
    body.add("Data folder: %s" % data_dir_text)
    for s in train + test:
        mask = ws.sessions == s
        body.add("  %-12s %-9s %s; %d windows" % (
            s, "held out" if s in test else "training",
            _counts_text(clip_counts(ws.clip_ids, ws.y, mask), "clips"), int(mask.sum())))
    for name, mask in (("Training", is_tr), ("Validation", is_val), ("Held-out test", is_test)):
        body.add("%-14s %s" % (name + ":", _counts_text(_window_counts(ws, mask), "windows")))
    if np.any(is_same):
        body.add("Same-session test: %s, from %s set aside (never trained on)" % (
            _counts_text(_window_counts(ws, is_same), "windows"),
            _counts_text(clip_counts(ws.clip_ids, ws.y, is_same), "clips")))
    skipped = sum(sum(r.skipped.values()) for r in ws.report)
    no_window = sum(1 for r in ws.report if r.windows_cut == 0)
    body.add("Windows skipped as damaged: %d. Files that gave no window: %d (see "
             "windows_report.csv)." % (skipped, no_window))
    body.add(*ws.warnings)


def _one_session_note(ws: wn.WindowSet, session: str, test_frac: float, same_ids: set,
                      pick: Optional[tuple]) -> str:
    """
    @param ws         The WindowSet (one session's windows).
    @param session    The session.
    @param test_frac  The same-session test share in effect.
    @param same_ids   The clips set aside.
    @param pick       choose_basis() output.
    @return The report's ONE SESSION note: how many clips were set aside and
            that the exported model was trained without them, or why nothing
            was set aside and what the scores use instead.
    """
    if same_ids:
        counts = clip_counts(ws.clip_ids, ws.y, np.isin(ws.clip_ids, sorted(same_ids)))
        return ("ONE SESSION: no session is held out, so %d clips were set aside from %s as a "
                "same-session test, before the validation split (%s; test fraction %g of each "
                "class). The exported model was trained without them: they were used neither "
                "for training nor for early stopping. Their scores (sections 3 and 4) are a "
                "same-session estimate." % (len(same_ids), session,
                                            _counts_text(counts, "clips"), test_frac))
    if test_frac == 0.0:
        why = "the test fraction is 0"
    else:
        counts = clip_counts(ws.clip_ids, ws.y, np.ones(len(ws.y), dtype=bool))
        why = "fewer than 2 clips of %s" % ", ".join(c for c in cfg.CLASSES if counts[c] < 2)
    uses = ("the confusion matrix uses the validation clips (optimistic)" if pick is not None
            else "there is no confusion matrix (no validation clips either)")
    return ("ONE SESSION: no session is held out and nothing was set aside for testing (%s), "
            "so %s and the streaming test is missing." % (why, uses))


def _write_config(run_dir: Path, run_id: str, model_version: str, commit: str,
                  opts: RunOptions, train: list, test: list, val_ids: set, same_ids: set,
                  test_frac: float, extra: dict) -> None:
    """
    Writes config.json: everything this run used. options.test_fraction is
    the option as given (null: TEST_FRAC); test_fraction is the share in
    effect, used only with one session; same_session_test_clips is what was
    set aside (empty with held-out sessions).
    """
    conf = {
        "run_id": run_id, "model_version": model_version, "commit": commit,
        "options": {"sessions": opts.sessions, "test_sessions": opts.test_sessions,
                    "test_fraction": opts.test_fraction,
                    "data_dir": str(opts.data_dir), "synthetic": opts.synthetic,
                    "fault": opts.fault, "model_data_path": str(opts.model_data_path),
                    "max_epochs": opts.max_epochs,
                    "synth_clips_per_class": opts.synth_clips_per_class,
                    "synth_long_s": opts.synth_long_s},
        "sessions": {"train": train, "test": test},
        "validation_clips": sorted(val_ids),
        "same_session_test_clips": sorted(same_ids),
        "test_fraction": test_frac,
        "window_options": asdict(wn.WindowOptions(decimate=1)),
        "cnn_config": {k: getattr(cfg, k) for k in CONFIG_KEYS},
    }
    conf.update(extra)
    with open(run_dir / "config.json", "w", encoding="utf-8", newline="\n") as fh:
        json.dump(conf, fh, indent=2, default=str)
        fh.write("\n")


def run_training(opts: RunOptions) -> RunResult:
    """
    One run, steps 1 to 8 of the file description.
    @param opts  The run's choices.
    @return What it produced. The exit code says whether model_data.h was written.
    @raise ValueError if opts.test_fraction is outside 0 <= F < 1 (before
           anything is written).
    """
    t0 = time.time()
    test_frac = cfg.TEST_FRAC if opts.test_fraction is None else float(opts.test_fraction)
    if not 0.0 <= test_frac < 1.0:
        raise ValueError("test fraction must be at least 0 and below 1, not %r" % test_frac)
    run_id, run_dir = new_run(Path(opts.runs_dir))
    model_version = (cfg.SYNTH_PREFIX if opts.synthetic else "") + run_id
    commit = git_commit()
    generated = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    notes, body = [], Report()
    exit_code, tf_version = EXIT_STOPPED, "not loaded"
    train, test, val_ids, same_ids, extra = [], [], set(), set(), {}
    try:
        # 1. Sessions.
        data_dir = Path(opts.data_dir)
        data_dir_text = str(data_dir)
        sessions = opts.sessions
        if opts.synthetic:
            data_dir = run_dir / "synthetic_data"
            data_dir_text = "synthetic_data/ in the run folder"
            print("Writing synthetic clips ...")
            make_synthetic(data_dir, opts.synth_clips_per_class, opts.synth_long_s)
            sessions = sessions or list(cfg.SYNTH_DEFAULT_SESSIONS)
            notes.append("SYNTHETIC: trained on synthetic clips (synthetic_data/ in the run "
                         "folder), not on recordings. MODEL_VERSION starts with %s."
                         % cfg.SYNTH_PREFIX)
        available = TakeStore(data_dir).sessions()
        press = {s: session_press_ms(data_dir, s) for s in available}
        train, test = choose_sessions(available, sessions, opts.test_sessions, press)
        if test and opts.test_fraction is not None:
            notes.append("--test-fraction is ignored: it applies only with one session, and "
                         "session(s) are held out for testing.")

        # 2. Windows, always at the model's rate (P1).
        print("Cutting windows from %s ..." % ", ".join(train + test))
        ws = wn.build_windows(data_dir, train + test, wn.WindowOptions(decimate=1))
        wn.write_report(run_dir / "windows_report.csv", ws.report)
        print(wn.summary(ws))
        if len(ws.y) == 0:
            raise TrainStop("the chosen sessions gave no windows (see windows_report.csv)")
        if ws.rate_hz != cfg.MODEL_RATE_HZ or ws.X.shape[1] != cfg.MODEL_WINDOW:
            raise TrainStop("windows are %d rows at %s Hz; the model needs %d rows at %d Hz"
                            % (ws.X.shape[1], ws.rate_hz, cfg.MODEL_WINDOW, cfg.MODEL_RATE_HZ))

        # 3 and 4. Splits: the same-session test clips (one session only), then
        # validation from the rest; every class must have training windows.
        is_test = np.isin(ws.sessions, test)
        same_ids, val_ids = split_clips(ws.clip_ids, ws.y, is_test, bool(test), test_frac,
                                        cfg.VAL_FRAC, cfg.TRAIN_SEED, len(cfg.CLASSES))
        is_same = np.isin(ws.clip_ids, sorted(same_ids))
        in_train = ~is_test & ~is_same
        is_val = in_train & np.isin(ws.clip_ids, sorted(val_ids))
        is_tr = in_train & ~is_val
        _data_section(body, data_dir_text, ws, train, test, is_tr, is_val, is_test, is_same)
        empty = [c for k, c in enumerate(cfg.CLASSES) if not np.any(in_train & (ws.y == k))]
        if empty:
            raise TrainStop("no %s windows in the training sessions (%s). Every class needs "
                            "clips before training: record or relabel some, or choose other "
                            "sessions." % (" or ".join(empty), ", ".join(train)))
        pick = choose_basis(is_test, is_same, is_val)
        if not test:
            notes.append(_one_session_note(ws, train[0], test_frac, same_ids, pick))
        if test and not np.any(is_test):
            notes.append("The held-out sessions gave no windows, so the window scores use the "
                         "validation clips (optimistic)." if pick is not None else
                         "The held-out sessions gave no windows and there are no validation "
                         "clips: the window scores are missing.")
        if test and not np.any(is_test & (ws.y == cfg.CLASSES.index(NONE_LABEL))):
            notes.append("No held-out NONE clips: false alarms per hour is missing.")

        # 5. Train.
        tf = _tf()
        tf_version = tf.__version__
        set_determinism(cfg.TRAIN_SEED)
        mean, std = channel_stats(ws.X[is_tr])
        weights = class_weights(ws.y[is_tr], len(cfg.CLASSES))
        model = build_model(mean, std, opts.fault)
        if opts.fault:
            notes.append("TEST HOOK --fault %s: this run is meant to fail its export checks."
                         % opts.fault)
        print("Training on %d windows, validating on %d (up to %d epochs) ..."
              % (int(is_tr.sum()), int(is_val.sum()), opts.max_epochs))
        info = fit(model, ws.X[is_tr], ws.y[is_tr], ws.X[is_val], ws.y[is_val], weights,
                   opts.max_epochs, opts.verbose)
        model.save(run_dir / "model.keras")
        extra = {"normalization": {"channels": list(cfg.MODEL_CHANNELS),
                                   "mean": [float(v) for v in mean],
                                   "std": [float(v) for v in std]},
                 "class_weights": {cfg.CLASSES[k]: w for k, w in weights.items()},
                 "versions": {"python": platform.python_version(), "numpy": np.__version__,
                              "tensorflow": tf_version}}

        def predict(x: np.ndarray) -> np.ndarray:
            return model.predict(x, batch_size=256, verbose=0)

        body.section("2. Training")
        body.add("Model: %d parameters. Scaling (SUB, MUL), AveragePooling1D(%d), %s, "
                 "GlobalAveragePooling1D, Dropout(%.2f), Dense(%d, softmax)."
                 % (model.count_params(), cfg.MODEL_POOL_IN,
                    ", ".join("Conv1D(%d, %d)%s" % (f, k, " + MaxPooling1D(2)" if p else "")
                              for f, k, p in cfg.MODEL_CONV),
                    cfg.MODEL_DROPOUT, len(cfg.CLASSES)))
        body.add("Scaling frozen into the model: " + "; ".join(
            "%s mean %.6g, std %.6g" % (c, m, s)
            for c, m, s in zip(cfg.MODEL_CHANNELS, mean, std)))
        body.add("Class weights: " + ", ".join("%s %.3f" % (cfg.CLASSES[k], w)
                                               for k, w in weights.items()))
        body.add("Adam %.4g, batch %d, seed %d." % (cfg.TRAIN_LEARNING_RATE, cfg.TRAIN_BATCH,
                                                   cfg.TRAIN_SEED))
        if info.validated:
            body.add("Epochs run: %d of %d%s. Best epoch %d: validation loss %.4f, accuracy "
                     "%.1f%% (its weights are the model's)."
                     % (info.epochs_run, opts.max_epochs,
                        " (stopped early, patience %d)" % cfg.TRAIN_PATIENCE
                        if info.stopped_early else "",
                        info.best_epoch, info.best_val_loss, 100 * info.best_val_acc))
        else:
            body.add("No validation clips (too few clips per class): trained all %d epochs, "
                     "no early stopping." % info.epochs_run)

        # 6. Test the way the board runs: the confusion matrix on the best
        # windows there are, then streaming on the held-out or set-aside clips.
        _matrix_section(body, run_dir, pick, ws, predict, model_version)
        if test:
            stream = BASIS_TEST
            wanted = {"%s/%s" % (r.session, r.file) for r in ws.report if r.session in test}
        elif same_ids:
            stream, wanted = BASIS_SAME_SESSION, same_ids
        else:
            stream, wanted = None, set()
        if stream is not None:
            body.section("4. Streaming test [%s] (%s clips, the board's rule)"
                         % (stream.label, stream.kind))
        else:
            body.section("4. Streaming test (the board's rule)")
        clips = _stream_clips(data_dir, ws, wanted)
        if clips:
            scanned = ev.scan_clips(clips, predict, cfg.MODEL_WINDOW, MODEL_HOP,
                                    len(cfg.CLASSES))
            rows = ev.cutoff_table(scanned, cfg.CLASSES, NONE_LABEL, cfg.CUTOFFS,
                                   cfg.DET_LOCKOUT_S)
            events = [c for c in scanned if c.label != NONE_LABEL]
            nones = [c for c in scanned if c.label == NONE_LABEL]
            body.add("Each %s clip is scanned as the board runs: a %.1f s window every "
                     "%.1f s (the first ends %.1f s into the clip), windows across lost "
                     "readings, a reset or ok=0 rows skipped. A detection: top class not NONE "
                     "with probability >= the cutoff; then none until %.1f s have passed."
                     % (stream.kind, cfg.WINDOW_S, cfg.INFER_HOP_S, cfg.WINDOW_S,
                        cfg.DET_LOCKOUT_S))
            body.add("Event clips: %d (%s); %d had no full window and are left out."
                     % (len(events), ", ".join("%s %d" % (c, sum(1 for e in events
                                                                   if e.label == c))
                                               for c in EVENT_LABELS),
                        sum(1 for e in events if len(e.ends) == 0)))
            body.add("NONE clips: %d, %.4f h in total; %d had no full window."
                     % (len(nones), sum(c.duration_s for c in nones if len(c.ends)) / 3600.0,
                        sum(1 for c in nones if len(c.ends) == 0)))
            body.add("once: exactly one detection of the clip's class. wrong class: any "
                     "detection of the other event class. double: two or more of the "
                     "clip's class. missed: none. false alarms/h: detections in NONE clips "
                     "per hour. The table only guides: set DET_CONF in config.h by hand (P8).",
                     "")
            if not events:
                body.add("Streaming detection rate: missing (no %s POTHOLE or "
                         "SPEED_BUMP clips)." % stream.kind)
            body.add(*ev.format_cutoff_table(rows, EVENT_LABELS))
        else:
            body.add("Missing: no %s clips."
                     % (stream.kind if stream is not None else "held-out or set-aside"))

        # 7. Export.
        body.section("5. Export checks")
        fb = ex.to_float_tflite(model)
        (run_dir / "model.tflite").write_bytes(fb)
        facts = ex.tflite_facts(fb)
        for mask, name in ((is_test, "held-out"), (is_same, "set-aside"), (is_val, "validation"),
                           (is_tr, "training")):
            if np.any(mask):
                cmp_mask, cmp_name = mask, name
                break
        x_cmp = ws.X[cmp_mask]
        tfl = ex.run_tflite(fb, x_cmp)
        if opts.fault == "mismatch":
            tfl = tfl + MISMATCH_SHIFT
        checks = ex.export_checks(facts, predict(x_cmp), tfl, cfg.MODEL_WINDOW,
                                  len(cfg.MODEL_CHANNELS), len(cfg.CLASSES),
                                  cfg.TFLM_ALLOWED_OPS, cfg.MAX_TFLITE_BYTES,
                                  cfg.TFLITE_MATCH_TOL)
        body.add("Compared on the %s windows. TFLite ran on TensorFlow's reference kernels."
                 % cmp_name)
        for c in checks:
            body.add("  %-22s %-5s %s" % (c.name, "pass" if c.ok else "FAIL", c.detail))
        body.add("Activation estimate: %d bytes for the largest op (x%.1f = %.1f KB, Jake's "
                 "nRF52840 ratio; request F prints the real arena use)."
                 % (facts.activation_bytes, ex.ARENA_OVERHEAD,
                    facts.activation_bytes * ex.ARENA_OVERHEAD / 1024.0))
        if ex.checks_passed(checks):
            picks = _self_test_windows(ws.y, [(is_test, "held-out"), (is_same, "set-aside"),
                                              (is_val, "validation"), (is_tr, "training")])
            idx = [i for i, _ in picks]
            test_x = ws.X[idx]
            info_h = ex.HeaderInfo(
                model_version=model_version, generated=generated, commit=commit,
                run_lines=_header_run_lines(ws, train, test, is_tr, is_val, is_test, is_same,
                                            opts),
                class_names=cfg.CLASSES, channels=cfg.MODEL_CHANNELS,
                window=cfg.MODEL_WINDOW, hop=MODEL_HOP, rate_hz=int(cfg.MODEL_RATE_HZ),
                ops=sorted(set(facts.ops)))
            text = ex.model_data_header(
                info_h, fb, test_x, predict(test_x),
                ["%s, %s window of %s" % (cfg.CLASSES[int(ws.y[i])], name, ws.clip_ids[i])
                 for i, name in picks])
            ex.write_atomic(run_dir / "model_data.h", text)
            ex.write_atomic(Path(opts.model_data_path), text)
            body.add("Result: all checks passed. model_data.h written to %s (and a copy in the "
                     "run folder)." % _display_path(opts.model_data_path))
            exit_code = EXIT_WRITTEN
        else:
            failed = ", ".join(c.name for c in checks if not c.ok)
            body.add("Result: FAILED (%s). No model_data.h was written; %s is unchanged."
                     % (failed, _display_path(opts.model_data_path)))
            exit_code = EXIT_EXPORT_FAILED
    except TrainStop as stop:
        body.add("", "STOPPED before training: %s" % stop)
        print("Stopped: %s" % stop)
        exit_code = EXIT_STOPPED

    # 8. Config, then the report (which lists every file).
    _write_config(run_dir, run_id, model_version, commit, opts, train, test, val_ids, same_ids,
                  test_frac, extra)
    body.section("6. Files (in the run folder)")
    body.add(", ".join(sorted([p.name for p in run_dir.iterdir()] + ["report.txt"])))
    head = ["Road CNN training report (train.py %s)" % VERSION, "",
            "Run:       %s" % run_id,
            "Date:      %s" % generated,
            "Duration:  %.0f s" % (time.time() - t0),
            "Model:     %s" % model_version,
            "Commit:    %s" % commit,
            "Versions:  Python %s, NumPy %s, TensorFlow %s"
            % (platform.python_version(), np.__version__, tf_version),
            "Sessions:  training %s; held out %s" % (", ".join(train) or "-",
                                                    ", ".join(test) or "none")]
    if notes:
        head += ["", "Notes:"] + ["- " + n for n in notes]
    report_path = run_dir / "report.txt"
    with open(report_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(head + body.lines) + "\n")
    print("Report: %s" % report_path)
    return RunResult(run_id=run_id, run_dir=run_dir, exit_code=exit_code,
                     model_version=model_version, report_path=report_path)


def _display_path(path: Path) -> str:
    """@return path relative to the repository's firmware folder when inside it."""
    path = Path(path).resolve()
    firmware = HERE.parent.parent
    try:
        return str(path.relative_to(firmware.parent)).replace("\\", "/")
    except ValueError:
        return str(path)


def _header_run_lines(ws: wn.WindowSet, train: list, test: list, is_tr: np.ndarray,
                      is_val: np.ndarray, is_test: np.ndarray, is_same: np.ndarray,
                      opts: RunOptions) -> list:
    """@return model_data.h's comment lines about sessions and clip counts."""
    lines = []
    for s in train:
        lines.append("Training session %s: %s" % (s, _counts_text(
            clip_counts(ws.clip_ids, ws.y, ws.sessions == s), "clips")))
    lines.append("Validation (early stopping): %s of those" % _counts_text(
        clip_counts(ws.clip_ids, ws.y, is_val), "clips"))
    if np.any(is_same):
        lines.append("Same-session test, set aside and not trained on: %s of those, %d windows"
                     % (_counts_text(clip_counts(ws.clip_ids, ws.y, is_same), "clips"),
                        int(is_same.sum())))
    for s in test:
        lines.append("Held-out session %s: %s" % (s, _counts_text(
            clip_counts(ws.clip_ids, ws.y, ws.sessions == s), "clips")))
    if not test:
        lines.append("Held-out sessions: none (one session)")
    if opts.synthetic:
        lines.append("SYNTHETIC clips, not recordings")
    lines.append("Windows: training %d, validation %d, held out %d"
                 % (int(is_tr.sum()), int(is_val.sum()), int(is_test.sum())))
    return lines

# ============================================================================
# Command line
# ============================================================================


def _test_fraction(text: str) -> float:
    """
    argparse type of --test-fraction.
    @param text  The option's value.
    @return It as a float, 0 <= F < 1 (0 = off).
    @raise argparse.ArgumentTypeError if it is not a number in that range
           (nan and inf included).
    """
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("not a number: %r" % text) from None
    if not 0.0 <= value < 1.0:
        raise argparse.ArgumentTypeError("must be at least 0 and below 1 (0 = off), not %s"
                                         % text)
    return value


def main(argv: Optional[list] = None) -> int:
    """
    @param argv  Arguments (default: sys.argv[1:]).
    @return Exit code: EXIT_WRITTEN, EXIT_EXPORT_FAILED or EXIT_STOPPED.
    """
    ap = argparse.ArgumentParser(
        description="Train the road CNN on saved clips, test it the way the board runs it, "
                    "and write model_data.h (clip files are never changed).")
    ap.add_argument("--sessions", nargs="+", default=None,
                    help="sessions to use (default: all; with --synthetic: %s)"
                         % " ".join(cfg.SYNTH_DEFAULT_SESSIONS))
    ap.add_argument("--test-sessions", nargs="+", default=None,
                    help="sessions held out for testing (default: the newest; none if only "
                         "one session)")
    ap.add_argument("--test-fraction", type=_test_fraction, default=None, metavar="F",
                    help="only with one session (none held out): the share of each class's "
                         "clips set aside as a same-session test, whole clips, 0 <= F < 1, "
                         "0 = off (default: %g)" % cfg.TEST_FRAC)
    ap.add_argument("--synthetic", action="store_true",
                    help="train on synthetic clips made in the run folder "
                         "(MODEL_VERSION starts with %s)" % cfg.SYNTH_PREFIX)
    ap.add_argument("--data-dir", type=Path, default=None,
                    help="folder with one folder per session (default: firmware/cnn/data)")
    ap.add_argument("--fault", choices=FAULTS, default=None,
                    help="test hook for TRN-4 only: bad-op adds an op outside the allowed "
                         "list; mismatch shifts the TFLite outputs by %g" % MISMATCH_SHIFT)
    ap.add_argument("--model-data", type=Path, default=cfg.MODEL_DATA_PATH,
                    help="for developers: where to write model_data.h "
                         "(default: firmware-bench/model_data.h)")
    ap.add_argument("--runs-dir", type=Path, default=cfg.TRAIN_RUNS_DIR,
                    help="for developers: folder for run folders (default: runs/)")
    args = ap.parse_args(argv)
    if args.synthetic and args.data_dir is not None:
        ap.error("--synthetic makes its own clips; leave out --data-dir")
    opts = RunOptions(sessions=args.sessions, test_sessions=args.test_sessions,
                      test_fraction=args.test_fraction,
                      data_dir=args.data_dir or cfg.DATA_DIR, synthetic=args.synthetic,
                      fault=args.fault, model_data_path=args.model_data,
                      runs_dir=args.runs_dir)
    result = run_training(opts)
    print({EXIT_WRITTEN: "Done: model_data.h written (%s)." % result.model_version,
           EXIT_EXPORT_FAILED: "Done, but an export check failed: model_data.h NOT written.",
           EXIT_STOPPED: "Stopped before training: see the report."}[result.exit_code])
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
