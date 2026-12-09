"""The benchmark runs only on a copy made for it and reports nearest-rank percentiles."""

import pytest

from app import benchmark
from app.config import COLLECTOR_ROOT


def test_benchmark_refuses_a_root_without_its_marker(tmp_path):
    with pytest.raises(SystemExit, match="BENCHMARK_COPY"):
        benchmark.guarded(tmp_path)
    (tmp_path / benchmark.MARKER).write_text("copy", encoding="utf-8")
    assert benchmark.guarded(tmp_path) == tmp_path.resolve()


def test_benchmark_refuses_the_configured_corpus():
    with pytest.raises(SystemExit, match="configured or protected"):
        benchmark.guarded(COLLECTOR_ROOT)


def test_percentiles_are_nearest_rank():
    values = list(range(1, 101))
    assert [benchmark.percentile(values, share) for share in (.5, .95, .99)] == [50, 95, 99]
    assert benchmark.summary({"search": []})["search"]["p50"] is None
