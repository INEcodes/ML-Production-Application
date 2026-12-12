"""CPU inference benchmark for an exported TorchScript model.

Inputs are built from the model card's "preprocessing" block (the same contract
serving uses), so this needs only torch - it never imports serving/ code and can
also be copied onto the VM to measure real production hardware.

export.py calls benchmark_torchscript() and stores the result as "benchmark" in
metrics.json. The "hardware" fingerprint lets scripts/model_gate.py tell whether two
versions' latencies were measured on comparable machines.

Usage:
    python -m training.benchmark --model cnn               # newest local export
    python -m training.benchmark --model rnn --version 2 --write
"""

import argparse
import json
import os
import platform
import statistics
import time
from pathlib import Path

import torch
import yaml

DEFAULT_CFG = {"batch_sizes": [1, 8, 32], "warmup_iters": 10, "iters": 100, "num_threads": 1}


def hardware_fingerprint(num_threads: int) -> dict:
    return {
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "system": platform.system(),
        "cpu_count": os.cpu_count(),
        "torch_version": torch.__version__,
        "num_threads": num_threads,
    }


def _peak_rss_bytes() -> int | None:
    try:
        import psutil
    except ImportError:
        return None
    info = psutil.Process().memory_info()
    # peak_wset on Windows; elsewhere current RSS is the best portable figure.
    return int(getattr(info, "peak_wset", info.rss))


def make_input(spec: dict, batch_size: int, vocab_size: int | None = None) -> torch.Tensor:
    """A random batch shaped exactly like what serving's preprocessors produce."""
    if spec["input_type"] == "image":
        return torch.randn(batch_size, int(spec["channels"]), int(spec["image_size"]),
                           int(spec["image_size"]))
    if spec["input_type"] == "text":
        if not vocab_size:
            raise ValueError("text models need vocab_size to build benchmark inputs")
        return torch.randint(0, vocab_size, (batch_size, int(spec["max_seq_len"])))
    raise ValueError(f"unsupported input_type {spec['input_type']!r}")


def _percentile(sorted_ms: list[float], q: float) -> float:
    idx = min(len(sorted_ms) - 1, max(0, round(q / 100 * (len(sorted_ms) - 1))))
    return sorted_ms[idx]


def benchmark_torchscript(
    model,
    spec: dict,
    cfg: dict | None = None,
    vocab_size: int | None = None,
    model_path: Path | None = None,
) -> dict:
    """Time `model` on random inputs at each configured batch size (CPU)."""
    cfg = {**DEFAULT_CFG, **(cfg or {})}
    num_threads = int(cfg["num_threads"])
    prev_threads = torch.get_num_threads()
    torch.set_num_threads(num_threads)
    model.eval()

    results = {}
    try:
        with torch.inference_mode():
            for bs in cfg["batch_sizes"]:
                x = make_input(spec, int(bs), vocab_size)
                for _ in range(int(cfg["warmup_iters"])):
                    model(x)
                times_ms = []
                for _ in range(int(cfg["iters"])):
                    t0 = time.perf_counter_ns()
                    model(x)
                    times_ms.append((time.perf_counter_ns() - t0) / 1e6)
                times_ms.sort()
                mean_ms = statistics.fmean(times_ms)
                results[str(bs)] = {
                    "p50_ms": round(_percentile(times_ms, 50), 4),
                    "p95_ms": round(_percentile(times_ms, 95), 4),
                    "p99_ms": round(_percentile(times_ms, 99), 4),
                    "mean_ms": round(mean_ms, 4),
                    "throughput_per_s": round(int(bs) * 1000 / mean_ms, 2) if mean_ms else None,
                }
    finally:
        torch.set_num_threads(prev_threads)

    out = {
        "device": "cpu",
        "iters": int(cfg["iters"]),
        "batch_sizes": results,
        "hardware": hardware_fingerprint(num_threads),
        "peak_rss_bytes": _peak_rss_bytes(),
    }
    if model_path is not None:
        out["model_size_bytes"] = Path(model_path).stat().st_size
    return out


def format_table(bench: dict) -> str:
    lines = [f"{'batch':>5}  {'p50 ms':>9}  {'p95 ms':>9}  {'p99 ms':>9}  {'items/s':>10}"]
    for bs, r in bench["batch_sizes"].items():
        lines.append(
            f"{bs:>5}  {r['p50_ms']:9.3f}  {r['p95_ms']:9.3f}  {r['p99_ms']:9.3f}"
            f"  {r['throughput_per_s']:10.1f}"
        )
    hw = bench["hardware"]
    lines.append(
        f"threads={hw['num_threads']} cpu_count={hw['cpu_count']} {hw['machine']} "
        f"torch={hw['torch_version']}"
    )
    if bench.get("model_size_bytes"):
        lines.append(f"model size: {bench['model_size_bytes'] / 1024:.1f} KiB")
    if bench.get("peak_rss_bytes"):
        lines.append(f"peak RSS: {bench['peak_rss_bytes'] / 2**20:.1f} MiB")
    return "\n".join(lines)


def benchmark_version_dir(version_dir: Path, cfg: dict | None = None) -> dict:
    """Benchmark an export folder (models/<name>/v{n}/) using its own metrics.json."""
    card = json.loads((version_dir / "metrics.json").read_text())
    spec = card["preprocessing"]
    vocab_size = None
    if spec["input_type"] == "text":
        vocab_size = len(json.loads((version_dir / spec["vocab_file"]).read_text()))
    model_path = version_dir / "model.pt"
    model = torch.jit.load(str(model_path), map_location="cpu")
    return benchmark_torchscript(model, spec, cfg, vocab_size=vocab_size, model_path=model_path)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", choices=["cnn", "rnn"], required=True)
    parser.add_argument("--version", type=int, default=None,
                        help="local export version (default: newest)")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--models-dir", type=Path, default=Path("models"))
    parser.add_argument("--write", action="store_true",
                        help="store the result in that version's local metrics.json "
                             "(only for versions not pushed yet)")
    args = parser.parse_args()

    config_path = args.config or Path(f"training/configs/{args.model}_config.yaml")
    config = yaml.safe_load(config_path.read_text())

    model_dir = args.models_dir / args.model
    versions = sorted(int(p.name[1:]) for p in model_dir.glob("v*")
                      if p.is_dir() and p.name[1:].isdigit())
    if not versions:
        raise SystemExit(f"no exports under {model_dir} - run training.export first")
    version = args.version if args.version is not None else versions[-1]
    version_dir = model_dir / f"v{version}"
    if not (version_dir / "metrics.json").exists():
        raise SystemExit(f"{version_dir} has no metrics.json")

    bench = benchmark_version_dir(version_dir, config.get("benchmark"))
    print(f"{args.model} v{version}")
    print(format_table(bench))

    if args.write:
        card_path = version_dir / "metrics.json"
        card = json.loads(card_path.read_text())
        card["benchmark"] = bench
        card_path.write_text(json.dumps(card, indent=2))
        print(f"wrote benchmark into {card_path}")


if __name__ == "__main__":
    main()
