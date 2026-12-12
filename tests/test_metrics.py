"""training/metrics.py against hand-computed values."""

import pytest
import torch

from training.metrics import (
    confusion_matrix,
    expected_calibration_error,
    format_report,
    per_class_prf,
    summarize,
    top_k_accuracy,
)

NAMES = ["a", "b", "c"]


def test_confusion_matrix_rows_are_true_cols_are_pred():
    labels = torch.tensor([0, 0, 1, 1, 2])
    preds = torch.tensor([0, 1, 1, 1, 0])
    cm = confusion_matrix(preds, labels, 3)
    assert cm.tolist() == [[1, 1, 0], [0, 2, 0], [1, 0, 0]]


def test_per_class_prf_including_never_predicted_class():
    cm = torch.tensor([[1, 1, 0], [0, 2, 0], [1, 0, 0]])
    prf = per_class_prf(cm, NAMES)
    assert prf["a"]["precision"] == pytest.approx(0.5)
    assert prf["a"]["recall"] == pytest.approx(0.5)
    assert prf["b"]["precision"] == pytest.approx(2 / 3)
    assert prf["b"]["recall"] == pytest.approx(1.0)
    assert prf["b"]["f1"] == pytest.approx(0.8)
    # "c" is never predicted and never right: 0/0 -> 0, not NaN.
    assert prf["c"] == {"precision": 0.0, "recall": 0.0, "f1": 0.0, "support": 1}


def test_top_k_accuracy():
    logits = torch.tensor([[3.0, 2.0, 1.0], [1.0, 3.0, 2.0], [3.0, 2.0, 1.0]])
    labels = torch.tensor([1, 2, 2])
    assert top_k_accuracy(logits, labels, 1) == pytest.approx(0.0)
    assert top_k_accuracy(logits, labels, 2) == pytest.approx(2 / 3)
    assert top_k_accuracy(logits, labels, 10) == pytest.approx(1.0)  # k clamped to C


def test_ece_zero_when_confidence_matches_accuracy():
    # Confidence 0.75 everywhere, 3 of 4 correct -> perfectly calibrated.
    probs = torch.tensor([[0.75, 0.25]] * 4)
    labels = torch.tensor([0, 0, 0, 1])
    assert expected_calibration_error(probs, labels, 10) == pytest.approx(0.0)


def test_ece_overconfident():
    probs = torch.tensor([[0.9, 0.1]] * 2)
    labels = torch.tensor([0, 1])  # 50% accurate at 90% confidence
    assert expected_calibration_error(probs, labels, 10) == pytest.approx(0.4)


def test_summarize_shapes_and_flat_scalars():
    torch.manual_seed(0)
    logits = torch.randn(50, 3)
    labels = torch.randint(0, 3, (50,))
    scalars, detail = summarize(logits, labels, NAMES, {"top_k": 2, "ece_bins": 5})
    assert set(scalars) == {"test_accuracy", "macro_f1", "top2_accuracy", "ece"}
    assert all(isinstance(v, float) for v in scalars.values())  # frontend renders numbers
    assert detail["class_order"] == NAMES
    assert sum(map(sum, detail["confusion_matrix"])) == 50
    assert sum(c["support"] for c in detail["per_class"].values()) == 50
    assert "confusion matrix" in format_report(scalars, detail)
