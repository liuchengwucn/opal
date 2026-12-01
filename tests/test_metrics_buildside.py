"""perf CSV parsing and availability check (perf itself is tested by hand)."""
import pytest

from opal.metrics.buildside import parse_perf_csv, perf_available
from opal.metrics.runner import StepError


def test_parse_ok():
    text = ("# started on Mon Jul 14\n\n"
            "123456789,,instructions:u,5000000,100.00,,\n")
    assert parse_perf_csv(text, "instructions:u") == 123456789


def test_parse_not_counted():
    with pytest.raises(StepError):
        parse_perf_csv("<not counted>,,instructions:u,0,0\n", "instructions:u")


def test_parse_event_missing():
    with pytest.raises(StepError):
        parse_perf_csv("1,,cycles,1,1\n", "instructions:u")


def test_measure_requires_linux_perf(tmp_path, monkeypatch):
    import opal.metrics.buildside as bs
    monkeypatch.setattr(bs, "perf_available", lambda: False)
    from opal.metrics.config import MetricsConfig
    from opal.contract.config import ProjectConfig
    cfg = MetricsConfig(project=ProjectConfig(
        name="p", root_modules=["P"], blueprint_src="b"))
    with pytest.raises(StepError):
        bs.measure_instructions(tmp_path, cfg)
