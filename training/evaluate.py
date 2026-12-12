"""Evaluate a trained checkpoint against its held-out test set.

Reports loss/accuracy plus macro-F1, top-k accuracy, calibration (ECE), per-class
precision/recall/F1 and the confusion matrix (see training/metrics.py).

Usage:
    python -m training.evaluate --model cnn
    python -m training.evaluate --model rnn --output artifacts/eval_rnn.json
"""

import argparse
import json
from pathlib import Path

import torch
import yaml
from torch import nn

from training.datasets.cnn_dataset import CIFAR10_CLASSES, get_cifar10_test_dataloader
from training.datasets.rnn_dataset import (
    AG_NEWS_CLASSES,
    PAD_TOKEN,
    get_ag_news_test_dataloader,
    load_vocab,
)
from training.metrics import format_report, summarize
from training.models.cnn import SimpleCNN
from training.models.rnn import TextRNN


def run_eval(
    model: nn.Module, loader, device: torch.device, class_names: list[str], eval_cfg: dict
) -> tuple[dict, dict]:
    """Return (flat test metrics, per-class detail) over the whole loader."""
    model.eval()
    criterion = nn.CrossEntropyLoss(reduction="sum")

    total_loss = 0.0
    all_logits, all_labels = [], []

    with torch.no_grad():
        for inputs, labels in loader:
            inputs, labels = inputs.to(device), labels.to(device)
            outputs = model(inputs)
            total_loss += criterion(outputs, labels).item()
            all_logits.append(outputs.float().cpu())
            all_labels.append(labels.cpu())

    logits = torch.cat(all_logits)
    labels = torch.cat(all_labels)
    scalars, detail = summarize(logits, labels, class_names, eval_cfg)
    metrics = {
        "test_loss": total_loss / len(labels),
        "num_samples": len(labels),
        **scalars,
    }
    return metrics, detail


def evaluate_cnn(
    config: dict, checkpoint_path: Path, device: torch.device
) -> tuple[dict, dict]:
    model = SimpleCNN(config["model"])
    model.load_state_dict(torch.load(checkpoint_path, map_location=device))
    model.to(device)

    test_loader = get_cifar10_test_dataloader(config)
    return run_eval(model, test_loader, device, CIFAR10_CLASSES, config.get("evaluation", {}))


def evaluate_rnn(
    config: dict, checkpoint_path: Path, vocab_path: Path, device: torch.device
) -> tuple[dict, dict]:
    vocab = load_vocab(vocab_path)
    model = TextRNN(config["model"], vocab_size=len(vocab), pad_idx=vocab.stoi[PAD_TOKEN])
    model.load_state_dict(torch.load(checkpoint_path, map_location=device))
    model.to(device)

    test_loader = get_ag_news_test_dataloader(config, vocab)
    return run_eval(model, test_loader, device, AG_NEWS_CLASSES, config.get("evaluation", {}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=["cnn", "rnn"], required=True)
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument(
        "--checkpoint-dir", type=Path, default=Path("artifacts/checkpoints")
    )
    parser.add_argument(
        "--output", type=Path, default=None,
        help="write the full report (metrics + per-class + confusion matrix) as JSON",
    )
    args = parser.parse_args()

    config_path = args.config or Path(f"training/configs/{args.model}_config.yaml")
    with open(config_path) as f:
        config = yaml.safe_load(f)

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    checkpoint_dir = args.checkpoint_dir / args.model
    checkpoint_path = checkpoint_dir / "best.pt"
    if not checkpoint_path.exists():
        raise FileNotFoundError(
            f"No checkpoint at {checkpoint_path} - run `python -m training.train "
            f"--model {args.model}` first"
        )

    if args.model == "cnn":
        metrics, detail = evaluate_cnn(config, checkpoint_path, device)
    else:
        metrics, detail = evaluate_rnn(
            config, checkpoint_path, checkpoint_dir / "vocab.json", device
        )

    print(format_report(metrics, detail))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({"test_metrics": metrics, "evaluation": detail}, indent=2)
        )
        print()
        print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
