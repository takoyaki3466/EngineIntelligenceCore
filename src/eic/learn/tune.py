"""Offline weight tuning (requirements 8.2): grid search, logistic regression or a small GBDT,
then a regression check against the current weights before anything is written.

Signals are computed once per task (graph seeds use the current weights), and new weights
only re-rank them. Success = an expected node in the top ``k`` candidates. Logged sessions
take part through the H signal (useful labels), since query texts are never logged.
"""

from __future__ import annotations

import itertools
import json
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.config import SIGNALS, eic_dir
from eic.learn.bench import Task, config_weights, expected_ids
from eic.search import embed
from eic.search.router import route
from eic.search.score import run_query

METHODS = ("grid", "logreg", "gbdt")
GRID = (0.0, 0.25, 0.5, 1.0)
MIN_TASKS = 20


class TuneError(RuntimeError):
    """Tuning cannot run (e.g. scikit-learn missing)."""


@dataclass
class Sample:
    """Features (E, L, D, G, H) and labels of one task's candidates."""

    task_id: str
    intent: str
    feats: list[list[float]]
    labels: list[int]


@dataclass
class TuneResult:
    """What a tuning run found."""

    method: str
    weights: dict[str, dict[str, float]]
    base_success: float
    new_success: float
    lost: list[str] = field(default_factory=list)
    gained: list[str] = field(default_factory=list)
    accepted: bool = False
    applied: bool = False
    changed: bool = False
    notes: list[str] = field(default_factory=list)


def collect(
    conn: sqlite3.Connection,
    root: Path,
    cfg: dict[str, Any],
    tasks: list[Task],
    backend: embed.Backend | None = None,
) -> list[Sample]:
    """Run each task once and keep the per-candidate signals."""
    out: list[Sample] = []
    for t in tasks:
        res = run_query(conn, root, cfg, t.text, t.intent, backend)
        want = expected_ids(conn, t)
        out.append(
            Sample(
                t.id,
                res.route.intent,
                [c.features() for c in res.candidates],
                [1 if c.nid in want else 0 for c in res.candidates],
            )
        )
    return out


def _vec(w: dict[str, float]) -> list[float]:
    return [w[k] for k in SIGNALS]


def hits(s: Sample, w: dict[str, float], k: int) -> tuple[bool, float]:
    """(expected node in top k, reciprocal rank)."""
    wv = _vec(w)
    order = sorted(
        range(len(s.feats)),
        key=lambda i: (-sum(a * b for a, b in zip(wv, s.feats[i], strict=True)), i),
    )
    for rank, i in enumerate(order, 1):
        if s.labels[i]:
            return rank <= k, 1.0 / rank
    return False, 0.0


def evaluate(
    samples: list[Sample], weights: dict[str, dict[str, float]], k: int
) -> dict[str, bool]:
    """Success per task id."""
    return {s.task_id: hits(s, weights[s.intent], k)[0] for s in samples}


def _objective(
    samples: list[Sample], w: dict[str, float], k: int, base: dict[str, float]
) -> tuple[int, float, float]:
    ok = rr = 0.0
    for s in samples:
        h, r = hits(s, w, k)
        ok += h
        rr += r
    dist = sum(abs(w[key] - base[key]) for key in SIGNALS)
    return int(ok), rr, -dist


def grid(
    samples: list[Sample], base: dict[str, dict[str, float]], k: int
) -> dict[str, dict[str, float]]:
    """Best weights per intent over GRID^5 (ties: higher MRR, then closer to the current)."""
    out = {i: dict(w) for i, w in base.items()}
    for intent in base:
        group = [s for s in samples if s.intent == intent and any(s.labels)]
        if not group:
            continue
        best = (_objective(group, base[intent], k, base[intent]), base[intent])
        for combo in itertools.product(GRID, repeat=len(SIGNALS)):
            if not any(combo):
                continue
            w = dict(zip(SIGNALS, combo, strict=True))
            score = _objective(group, w, k, base[intent])
            if score > best[0]:
                best = (score, w)
        out[intent] = best[1]
    return out


def _scaled(coefs: list[float], fallback: dict[str, float]) -> dict[str, float]:
    pos = [max(0.0, float(c)) for c in coefs]
    top = max(pos)
    if top <= 0:
        return dict(fallback)
    return {k: round(v / top, 3) for k, v in zip(SIGNALS, pos, strict=True)}


def learned(
    samples: list[Sample], base: dict[str, dict[str, float]], method: str
) -> dict[str, dict[str, float]]:
    """Weights from a logistic regression (coefficients) or a GBDT (feature importances),
    fitted per intent when it has both labels, else on all samples."""
    try:
        from sklearn.ensemble import GradientBoostingClassifier
        from sklearn.linear_model import LogisticRegression
    except ImportError as e:
        raise TuneError(
            "scikit-learn is not installed: pip install 'engine-intelligence-core[learn]' "
            "or use --method grid"
        ) from e

    def fit(group: list[Sample], fallback: dict[str, float]) -> dict[str, float]:
        x = [f for s in group for f in s.feats]
        y = [lab for s in group for lab in s.labels]
        if len(set(y)) < 2:
            return dict(fallback)
        if method == "logreg":
            m = LogisticRegression(max_iter=1000, class_weight="balanced")
            m.fit(x, y)
            w = _scaled(list(m.coef_[0]), fallback)
        else:
            g = GradientBoostingClassifier(n_estimators=60, max_depth=2, random_state=0)
            g.fit(x, y)
            w = _scaled(list(g.feature_importances_), fallback)
        # a signal that never fired here (e.g. D without embeddings) keeps its weight
        for j, key in enumerate(SIGNALS):
            if not any(row[j] for row in x):
                w[key] = fallback[key]
        return w

    out: dict[str, dict[str, float]] = {}
    for intent, w in base.items():
        group = [s for s in samples if s.intent == intent]
        ys = {lab for s in group for lab in s.labels}
        out[intent] = fit(group if len(ys) == 2 else samples, w)
    return out


def regression(base: dict[str, bool], new: dict[str, bool]) -> tuple[bool, list[str], list[str]]:
    """Pass when no task that succeeded fails now and the success count does not drop."""
    lost = sorted(t for t, ok in base.items() if ok and not new.get(t, False))
    gained = sorted(t for t, ok in new.items() if ok and not base.get(t, False))
    ok = not lost and sum(new.values()) >= sum(base.values())
    return ok, lost, gained


def verify(
    conn: sqlite3.Connection,
    root: Path,
    cfg: dict[str, Any],
    tasks: list[Task],
    weights: dict[str, dict[str, float]],
    k: int,
    backend: embed.Backend | None = None,
) -> dict[str, bool]:
    """Success per task with the real pipeline (graph seeds follow the weights)."""
    out: dict[str, bool] = {}
    for t in tasks:
        intent = route(t.text, t.intent).intent
        res = run_query(conn, root, cfg, t.text, t.intent, backend, weights[intent])
        want = expected_ids(conn, t)
        out[t.id] = any(c.nid in want for c in res.candidates[:k])
    return out


def tune(
    conn: sqlite3.Connection,
    root: Path,
    cfg: dict[str, Any],
    tasks: list[Task],
    method: str = "grid",
    k: int = 5,
    backend: embed.Backend | None = None,
    candidate: dict[str, dict[str, float]] | None = None,
) -> TuneResult:
    """Fit new weights (or check ``candidate``) on re-ranked signals, then gate them with the
    real pipeline: no task that succeeds with the current weights may fail."""
    if method not in METHODS:
        raise TuneError(f"unknown method {method!r} (grid, logreg or gbdt)")
    base = config_weights(cfg)
    samples = collect(conn, root, cfg, tasks, backend)
    if candidate is not None:
        new_w = {i: {**base[i], **candidate.get(i, {})} for i in base}
    elif method == "grid":
        new_w = grid(samples, base, k)
    else:
        new_w = learned(samples, base, method)
    before = verify(conn, root, cfg, tasks, base, k, backend)
    after = verify(conn, root, cfg, tasks, new_w, k, backend)
    ok, lost, gained = regression(before, after)
    n = len(tasks) or 1
    res = TuneResult(
        method if candidate is None else "given",
        new_w,
        round(sum(before.values()) / n, 3),
        round(sum(after.values()) / n, 3),
        lost,
        gained,
        ok,
    )
    res.changed = new_w != base
    if len(tasks) < MIN_TASKS:
        res.notes.append(
            f"only {len(tasks)} tasks: the weights are fitted and checked on the same suite "
            f"and may overfit (use {MIN_TASKS}+ tasks)"
        )
    return res


def apply_weights(root: Path, weights: dict[str, dict[str, float]]) -> None:
    """Write ``weights`` into ``.eic/config.json`` (other keys are kept)."""
    path = eic_dir(root) / "config.json"
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    data["weights"] = weights
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
