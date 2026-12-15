"""Weight tuning and the regression gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eic import cli
from eic.config import load_config
from eic.indexer import index_path, init_project
from eic.learn import bench, tune
from eic.store.db import Store

SUITE = Path(__file__).parent / "bench" / "unity_min.jsonl"


@pytest.fixture
def store(unity_project: Path) -> Store:
    init_project(unity_project, "unity")
    return Store(index_path(unity_project))


def test_regression_rule() -> None:
    ok, lost, gained = tune.regression({"a": True, "b": False}, {"a": True, "b": True})
    assert ok and not lost and gained == ["b"]
    ok, lost, _ = tune.regression({"a": True, "b": False}, {"a": False, "b": True})
    assert not ok and lost == ["a"]


@pytest.mark.parametrize("method", ["grid", "logreg", "gbdt"])
def test_methods_do_not_regress(store: Store, unity_project: Path, method: str) -> None:
    try:
        res = tune.tune(
            store.conn,
            unity_project,
            load_config(unity_project),
            bench.load_suite(SUITE),
            method,
        )
    finally:
        store.close()
    assert set(res.weights) == {"locate", "inspect", "debug", "impact", "search", "prepare"}
    assert res.new_success >= res.base_success or not res.accepted
    if method != "grid":
        # D never fires without embeddings: its weight is kept, not zeroed
        assert (
            res.weights["search"]["semantic"]
            == load_config(unity_project)["weights"]["search"]["semantic"]
        )


def test_degrading_weights_are_rejected(store: Store, unity_project: Path) -> None:
    bad = {i: dict.fromkeys(("exact", "lexical", "semantic", "graph"), 0.0) for i in (
        "locate", "inspect", "debug", "impact", "search", "prepare")}  # fmt: skip
    for w in bad.values():
        w["history"] = 1.0
    try:
        res = tune.tune(
            store.conn,
            unity_project,
            load_config(unity_project),
            bench.load_suite(SUITE),
            candidate=bad,
        )
    finally:
        store.close()
    assert not res.accepted and res.lost
    assert res.new_success < res.base_success


def test_cli_apply_only_when_passing(
    unity_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["init", str(unity_project), "--engine", "unity"]) == 0
    cfgp = unity_project / ".eic" / "config.json"
    before = json.loads(cfgp.read_text(encoding="utf-8"))["weights"]
    capsys.readouterr()
    root = ["--root", str(unity_project), "--suite", str(SUITE)]
    assert cli.main(["tune", *root, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["regression"] == "pass" and data["applied"] is False
    assert json.loads(cfgp.read_text(encoding="utf-8"))["weights"] == before
    assert cli.main(["tune", *root, "--apply", "--method", "logreg"]) == 0
    assert "applied: yes" in capsys.readouterr().out
    after = json.loads(cfgp.read_text(encoding="utf-8"))
    assert after["weights"] != before and after["engine"] == "unity"
    assert cli.main(["tune", *root, "--method", "magic"]) == 2
    capsys.readouterr()
    # weights equal to the current ones are "unchanged", and the CLI writes only on a change
    # (refitting is not idempotent: graph seeds follow the weights, so the samples move)
    cfg = load_config(unity_project)
    st = Store(index_path(unity_project))
    try:
        tasks = bench.load_suite(SUITE)
        same = tune.tune(st.conn, unity_project, cfg, tasks, candidate=cfg["weights"])
    finally:
        st.close()
    assert same.changed is False and same.accepted


def test_cli_rejected_weights_not_written(unity_project: Path) -> None:
    init_project(unity_project, "unity")
    cfgp = unity_project / ".eic" / "config.json"
    before = cfgp.read_text(encoding="utf-8")
    store = Store(index_path(unity_project))
    try:
        res = tune.tune(
            store.conn,
            unity_project,
            load_config(unity_project),
            bench.load_suite(SUITE),
            candidate={"locate": {"exact": 0.0, "lexical": 0.0, "graph": 0.0}},
        )
    finally:
        store.close()
    if not res.accepted:
        assert cfgp.read_text(encoding="utf-8") == before
