"""A/B/C benchmark over the Unity fixture suite."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eic import cli
from eic.adapters.unity.adapter import UnityAdapter
from eic.config import load_config
from eic.indexer import index_path, init_project
from eic.learn import bench
from eic.store.db import Store

SUITE = Path(__file__).parent / "bench" / "unity_min.jsonl"


def test_suite_size_and_tokens() -> None:
    tasks = bench.load_suite(SUITE)
    assert len(tasks) >= 20
    assert {t.category for t in tasks} >= {"locate", "debug", "impact", "search"}
    assert bench.approx_tokens("abcd") == 1 and bench.approx_tokens("日本") == 2


def test_bad_suite(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    p.write_text('{"id": "x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="s.jsonl:1"):
        bench.load_suite(p)
    task = '{"id": "a", "text": "x", "expected": []}\n'
    p.write_text(task + task, encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        bench.load_suite(p)


def test_a_b_and_skipped_c(unity_project: Path) -> None:
    init_project(unity_project, "unity")
    cfgp = unity_project / ".eic" / "config.json"
    cfg = json.loads(cfgp.read_text(encoding="utf-8"))
    cfg["embedding"].update({"url": "http://127.0.0.1:9", "timeout": 1})
    cfgp.write_text(json.dumps(cfg), encoding="utf-8")
    store = Store(index_path(unity_project))
    ids_before = store.conn.execute("SELECT MIN(id), MAX(id) FROM nodes").fetchone()
    try:
        res = bench.run_bench(
            store,
            UnityAdapter(unity_project),
            load_config(unity_project),
            bench.load_suite(SUITE),
        )
        # the project's own index is not rebuilt (ids unchanged, no vectors written)
        assert store.conn.execute("SELECT MIN(id), MAX(id) FROM nodes").fetchone() == ids_before
        assert store.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0] == 0
    finally:
        store.close()
    rows = {r.name: r.row() for r in res}
    a, b = rows["A"], rows["B"]
    assert a["tasks"] == b["tasks"] == 22
    assert b["success_rate"] >= a["success_rate"]
    assert b["tokens_total"] < a["tokens_total"] * 0.7  # requirement 11.2: 30% fewer tokens
    assert b["index_s"] > 0 and a["index_s"] == 0
    assert rows["C"]["status"].startswith("skipped")


def test_c_with_fake_embeddings(unity_project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["init", str(unity_project), "--engine", "unity"]) == 0
    cfgp = unity_project / ".eic" / "config.json"
    cfg = json.loads(cfgp.read_text(encoding="utf-8"))
    cfg["embedding"]["backend"] = "fake"
    cfgp.write_text(json.dumps(cfg), encoding="utf-8")
    capsys.readouterr()
    args = ["bench", "--suite", str(SUITE), "--config", "B,C", "--root", str(unity_project)]
    assert cli.main([*args, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [r["config"] for r in data["results"]] == ["B", "C"]
    assert data["results"][1]["status"] == "ok" and "approximate" in data["note"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "success_rate" in out and "B by category" in out
    assert (
        cli.main(["bench", "--config", "X", "--suite", str(SUITE), "--root", str(unity_project)])
        == 2
    )
    assert cli.main(["bench", "--root", str(unity_project)]) == 4  # no .eic/bench.jsonl
