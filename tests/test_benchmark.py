"""training/benchmark.py on the real model classes (random weights, tiny iteration counts)."""

from pathlib import Path

import torch
import yaml

from training.benchmark import benchmark_torchscript, benchmark_version_dir, format_table
from training.export import serving_spec
from training.models.cnn import SimpleCNN
from training.models.rnn import TextRNN

CONFIGS = Path(__file__).resolve().parent.parent / "training" / "configs"
FAST = {"batch_sizes": [1, 4], "warmup_iters": 1, "iters": 3, "num_threads": 1}


def _config(name):
    return yaml.safe_load((CONFIGS / f"{name}_config.yaml").read_text())


def _check(bench):
    assert set(bench["batch_sizes"]) == {"1", "4"}
    for r in bench["batch_sizes"].values():
        assert 0 < r["p50_ms"] <= r["p95_ms"] <= r["p99_ms"]
        assert r["throughput_per_s"] > 0
    assert bench["hardware"]["num_threads"] == 1
    assert "threads=1" in format_table(bench)


def test_config_has_benchmark_section():
    for name in ("cnn", "rnn"):
        cfg = _config(name)["benchmark"]
        assert cfg["batch_sizes"] and cfg["iters"] > 0


def test_benchmark_cnn_from_saved_file(tmp_path):
    config = _config("cnn")
    model = SimpleCNN(config["model"]).eval()
    traced = torch.jit.trace(model, torch.zeros(1, 3, 32, 32))
    path = tmp_path / "model.pt"
    traced.save(str(path))

    spec = serving_spec("cnn", config)["preprocessing"]
    bench = benchmark_torchscript(torch.jit.load(str(path)), spec, FAST, model_path=path)
    _check(bench)
    assert bench["model_size_bytes"] == path.stat().st_size


def test_benchmark_rnn_version_dir(tmp_path):
    import json

    config = _config("rnn")
    vocab = ["<pad>", "<unk>", "a", "b"]
    model = TextRNN(config["model"], vocab_size=len(vocab), pad_idx=0).eval()
    max_len = config["data"]["max_seq_len"]
    traced = torch.jit.trace(model, torch.zeros(1, max_len, dtype=torch.long))

    vdir = tmp_path / "v1"
    vdir.mkdir()
    traced.save(str(vdir / "model.pt"))
    (vdir / "vocab.json").write_text(json.dumps(vocab))
    (vdir / "metrics.json").write_text(json.dumps(serving_spec("rnn", config)))

    _check(benchmark_version_dir(vdir, FAST))
