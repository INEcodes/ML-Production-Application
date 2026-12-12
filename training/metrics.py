"""Classification metrics over a full test set's logits.

Pure functions (no dataset or model code) so they're cheap to unit-test. evaluate.py
collects logits + labels and calls summarize(); export.py writes the result into
metrics.json: flat scalars under "test_metrics" (the frontend renders those as numbers)
and the per-class detail under "evaluation".
"""

import torch


def confusion_matrix(preds: torch.Tensor, labels: torch.Tensor, num_classes: int) -> torch.Tensor:
    """cm[true, pred] = count."""
    idx = labels.long() * num_classes + preds.long()
    return torch.bincount(idx, minlength=num_classes * num_classes).reshape(
        num_classes, num_classes
    )


def per_class_prf(cm: torch.Tensor, class_names: list[str]) -> dict:
    """Precision/recall/F1/support per class; 0/0 is reported as 0."""
    cm = cm.double()
    tp = cm.diag()
    predicted = cm.sum(dim=0)
    actual = cm.sum(dim=1)
    precision = torch.where(predicted > 0, tp / predicted.clamp(min=1), torch.zeros_like(tp))
    recall = torch.where(actual > 0, tp / actual.clamp(min=1), torch.zeros_like(tp))
    denom = precision + recall
    f1 = torch.where(denom > 0, 2 * precision * recall / denom.clamp(min=1e-12),
                     torch.zeros_like(tp))
    return {
        name: {
            "precision": float(precision[i]),
            "recall": float(recall[i]),
            "f1": float(f1[i]),
            "support": int(actual[i]),
        }
        for i, name in enumerate(class_names)
    }


def top_k_accuracy(logits: torch.Tensor, labels: torch.Tensor, k: int) -> float:
    k = min(k, logits.shape[1])
    topk = logits.topk(k, dim=1).indices
    return float((topk == labels.unsqueeze(1)).any(dim=1).double().mean())


def expected_calibration_error(probs: torch.Tensor, labels: torch.Tensor, n_bins: int) -> float:
    """Equal-width-bin ECE on the top-1 confidence: sum_b |acc_b - conf_b| * n_b / N."""
    conf, preds = probs.max(dim=1)
    correct = (preds == labels).double()
    conf = conf.double()
    # Bin i covers (i/n, (i+1)/n]; confidence 0 can't occur after softmax.
    bins = (conf * n_bins).ceil().long().clamp(1, n_bins) - 1
    ece = 0.0
    n = len(labels)
    for b in range(n_bins):
        mask = bins == b
        count = int(mask.sum())
        if count:
            ece += abs(float(correct[mask].mean()) - float(conf[mask].mean())) * count / n
    return ece


def summarize(
    logits: torch.Tensor, labels: torch.Tensor, class_names: list[str], cfg: dict
) -> tuple[dict, dict]:
    """Return (flat scalar metrics, nested per-class detail)."""
    top_k = int(cfg.get("top_k", 3))
    n_bins = int(cfg.get("ece_bins", 15))

    probs = torch.softmax(logits.double(), dim=1)
    preds = logits.argmax(dim=1)
    cm = confusion_matrix(preds, labels, len(class_names))
    per_class = per_class_prf(cm, class_names)

    scalars = {
        "test_accuracy": float((preds == labels).double().mean()),
        "macro_f1": sum(c["f1"] for c in per_class.values()) / len(per_class),
        f"top{top_k}_accuracy": top_k_accuracy(logits, labels, top_k),
        "ece": expected_calibration_error(probs, labels, n_bins),
    }
    detail = {
        "class_order": list(class_names),
        "per_class": per_class,
        "confusion_matrix": cm.tolist(),
    }
    return scalars, detail


def format_report(scalars: dict, detail: dict) -> str:
    """Human-readable per-class table + confusion matrix."""
    names = detail["class_order"]
    w = max(10, max(len(n) for n in names))
    lines = [f"{'class':<{w}}  precision  recall     f1  support"]
    for name in names:
        c = detail["per_class"][name]
        lines.append(
            f"{name:<{w}}  {c['precision']:9.4f}  {c['recall']:6.4f}  {c['f1']:5.4f}"
            f"  {c['support']:7d}"
        )
    lines.append("")
    lines.append("confusion matrix (rows = true, cols = predicted)")
    cw = max(6, max(len(str(v)) for row in detail["confusion_matrix"] for v in row) + 1)
    rw = w + 4
    lines.append(" " * rw + "".join(f"{i:>{cw}}" for i in range(len(names))))
    for i, row in enumerate(detail["confusion_matrix"]):
        lines.append(f"{f'{i} {names[i]}':<{rw}}" + "".join(f"{v:>{cw}}" for v in row))
    lines.append("")
    lines.extend(f"{k}: {v:.4f}" if isinstance(v, float) else f"{k}: {v}"
                 for k, v in scalars.items())
    return "\n".join(lines)
