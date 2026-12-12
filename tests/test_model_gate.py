"""scripts/model_gate.py: compare() on synthetic model cards."""

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from model_gate import compare, format_result, load_thresholds  # noqa: E402

HW = {"machine": "x86_64", "processor": "cpu", "system": "Linux", "cpu_count": 2,
      "torch_version": "2.4", "num_threads": 1}
T = {"max_accuracy_drop": 0.01, "max_macro_f1_drop": 0.01, "max_class_recall_drop": 0.05,
     "max_latency_increase": 0.25, "max_size_increase": 0.5}


def card(version=1, acc=0.80, f1=0.79, recalls=(0.8, 0.8), p95=10.0, size=1000, hw=HW):
    return {
        "version": version,
        "test_metrics": {"test_accuracy": acc, "macro_f1": f1},
        "evaluation": {
            "per_class": {name: {"recall": r} for name, r in zip("ab", recalls, strict=True)}
        },
        "benchmark": {"batch_sizes": {"1": {"p95_ms": p95}}, "hardware": hw,
                      "model_size_bytes": size},
    }


def _status(result, name):
    return next(c.status for c in result.checks if c.name == name)


def test_identical_or_better_passes():
    old = card()
    better = card(version=2, acc=0.85, f1=0.84, recalls=(0.9, 0.85), p95=8.0)
    for new in (copy.deepcopy(old), better):
        r = compare(new, old, T)
        assert r.passed, r.failures
        assert r.baseline_version == 1
    assert "gate: PASSED" in format_result(r)


def test_accuracy_drop_fails():
    r = compare(card(acc=0.75), card(), T)
    assert not r.passed
    assert _status(r, "test_accuracy") == "FAIL"


def test_small_accuracy_drop_within_margin_passes():
    assert compare(card(acc=0.795), card(), T).passed


def test_single_class_recall_drop_fails():
    r = compare(card(recalls=(0.8, 0.7)), card(), T)
    assert not r.passed
    assert _status(r, "recall[b]") == "FAIL"
    assert _status(r, "recall[a]") == "PASS"


def test_latency_regression_on_same_hardware_fails():
    r = compare(card(p95=13.0), card(), T)
    assert not r.passed
    assert _status(r, "p95_ms[batch=1]") == "FAIL"


def test_latency_regression_on_other_hardware_only_warns():
    r = compare(card(p95=30.0, hw={**HW, "cpu_count": 16}), card(), T)
    assert r.passed
    assert _status(r, "p95_ms[batch=1]") == "WARN"
    assert any("different hardware" in w for w in r.warnings)


def test_model_size_growth_fails():
    r = compare(card(size=2000), card(), T)
    assert not r.passed
    assert _status(r, "model_size_bytes") == "FAIL"


def test_old_card_without_new_metrics_is_skipped_not_failed():
    # Cards exported before evaluation/benchmark existed.
    legacy = {"version": 1, "test_metrics": {"test_accuracy": 0.80},
              "files": {"model.pt": {"size_bytes": 1000}}}
    r = compare(card(), legacy, T)
    assert r.passed
    assert _status(r, "macro_f1") == "SKIP"
    assert _status(r, "p95_ms[batch=1]") == "SKIP"
    assert _status(r, "model_size_bytes") == "PASS"  # falls back to the pushed file size
    assert r.warnings


def test_thresholds_come_from_training_config():
    for name in ("cnn", "rnn"):
        t = load_thresholds(name)
        assert set(T) <= set(t)
