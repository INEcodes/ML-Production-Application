"""Regression gate: is a new model version at least as good as the one it replaces?

Compares two metrics.json model cards. scripts/push_model.py runs this against the
version latest.json currently points at and refuses to push when it fails. Thresholds
come from the `gate:` section of training/configs/<model>_config.yaml (read as plain
YAML - nothing from training/ is imported).

Checks (each skipped with a warning when either card lacks the metric, e.g. cards
exported before evaluation/benchmark existed):
  - test_accuracy / macro_f1 absolute drop
  - any single class's recall absolute drop
  - batch-1 p95 latency relative increase, only when both benchmarks ran on the same
    hardware (laptop vs. VM numbers aren't comparable, so a mismatch is a warning)
  - model.pt size relative increase

Usage:
    python scripts/model_gate.py --model cnn --new 3 --baseline 2       # both local
    python scripts/model_gate.py --model cnn --new 3 --baseline remote  # vs latest.json
"""

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_THRESHOLDS = {
    "max_accuracy_drop": 0.01,
    "max_macro_f1_drop": 0.01,
    "max_class_recall_drop": 0.05,
    "max_latency_increase": 0.25,
    "max_size_increase": 0.50,
}
# What has to match for two latency measurements to be comparable.
HARDWARE_KEYS = ("machine", "processor", "system", "cpu_count", "num_threads")


@dataclass
class Check:
    name: str
    old: float | None
    new: float | None
    limit: str
    status: str  # PASS | FAIL | SKIP | WARN


@dataclass
class GateResult:
    passed: bool
    baseline_version: int | None = None
    checks: list[Check] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("checks")
        return d


def load_thresholds(model: str, config_dir: Path = REPO_ROOT / "training" / "configs") -> dict:
    path = config_dir / f"{model}_config.yaml"
    gate = {}
    if path.exists():
        gate = (yaml.safe_load(path.read_text()) or {}).get("gate") or {}
    return {**DEFAULT_THRESHOLDS, **gate}


def _model_size(card: dict) -> int | None:
    size = (card.get("benchmark") or {}).get("model_size_bytes")
    if size is None:
        size = ((card.get("files") or {}).get("model.pt") or {}).get("size_bytes")
    return size


def _p95_b1(card: dict) -> float | None:
    return (((card.get("benchmark") or {}).get("batch_sizes") or {}).get("1") or {}).get("p95_ms")


def _same_hardware(a: dict, b: dict) -> bool:
    ha = (a.get("benchmark") or {}).get("hardware") or {}
    hb = (b.get("benchmark") or {}).get("hardware") or {}
    return bool(ha) and all(ha.get(k) == hb.get(k) for k in HARDWARE_KEYS)


def compare(new: dict, old: dict, thresholds: dict | None = None) -> GateResult:
    t = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    result = GateResult(passed=True, baseline_version=old.get("version"))

    def record(name, o, n, limit, failed, missing_msg=None, warn_only=False):
        if o is None or n is None:
            result.checks.append(Check(name, o, n, limit, "SKIP"))
            result.warnings.append(missing_msg or f"{name}: missing in one card - not checked")
            return
        if failed and warn_only:
            result.checks.append(Check(name, o, n, limit, "WARN"))
            return
        result.checks.append(Check(name, o, n, limit, "FAIL" if failed else "PASS"))
        if failed:
            result.failures.append(f"{name}: {o:.4g} -> {n:.4g} (limit {limit})")

    new_m, old_m = new.get("test_metrics") or {}, old.get("test_metrics") or {}
    for key, tkey in (("test_accuracy", "max_accuracy_drop"), ("macro_f1", "max_macro_f1_drop")):
        o, n = old_m.get(key), new_m.get(key)
        record(key, o, n, f"drop <= {t[tkey]}",
               o is not None and n is not None and o - n > t[tkey])

    old_pc = (old.get("evaluation") or {}).get("per_class") or {}
    new_pc = (new.get("evaluation") or {}).get("per_class") or {}
    if old_pc and new_pc:
        for cls, o_stats in old_pc.items():
            n_stats = new_pc.get(cls)
            o = o_stats.get("recall")
            n = n_stats.get("recall") if n_stats else None
            record(f"recall[{cls}]", o, n, f"drop <= {t['max_class_recall_drop']}",
                   o is not None and n is not None and o - n > t["max_class_recall_drop"])
    else:
        result.warnings.append("per-class recall: missing in one card - not checked")

    o, n = _p95_b1(old), _p95_b1(new)
    same_hw = _same_hardware(new, old)
    worse = o is not None and n is not None and o > 0 and (n - o) / o > t["max_latency_increase"]
    record("p95_ms[batch=1]", o, n, f"+{t['max_latency_increase']:.0%} max", worse,
           missing_msg="latency: no benchmark in one card - not checked",
           warn_only=not same_hw)
    if o is not None and n is not None and not same_hw:
        result.warnings.append(
            "latency: benchmarks ran on different hardware - shown but not enforced"
        )

    o, n = _model_size(old), _model_size(new)
    record("model_size_bytes", o, n, f"+{t['max_size_increase']:.0%} max",
           o is not None and n is not None and o > 0 and (n - o) / o > t["max_size_increase"])

    result.passed = not result.failures
    return result


def format_result(result: GateResult, new_label: str = "new", old_label: str = "old") -> str:
    def fmt(v):
        if v is None:
            return "-"
        return f"{v:.4f}" if isinstance(v, float) else str(v)

    w = max([len(c.name) for c in result.checks] + [10])
    lines = [f"{'check':<{w}}  {old_label:>12}  {new_label:>12}  {'delta':>10}  status  limit"]
    for c in result.checks:
        delta = "-" if c.old is None or c.new is None else fmt(c.new - c.old)
        lines.append(f"{c.name:<{w}}  {fmt(c.old):>12}  {fmt(c.new):>12}  {delta:>10}  "
                     f"{c.status:<6}  {c.limit}")
    for msg in result.warnings:
        lines.append(f"warning: {msg}")
    lines.append(f"gate: {'PASSED' if result.passed else 'FAILED'}")
    return "\n".join(lines)


def _local_card(models_dir: Path, model: str, version: int) -> dict:
    path = models_dir / model / f"v{version}" / "metrics.json"
    if not path.exists():
        sys.exit(f"{path} does not exist")
    return json.loads(path.read_text())


def _remote_latest_card(model: str, prefix: str) -> dict | None:
    import os

    from push_model import load_dotenv, remote_latest_card, s3_client

    load_dotenv(REPO_ROOT / ".env")
    s3 = s3_client()
    model_prefix = f"{prefix.strip('/')}/{model}/"
    return remote_latest_card(s3, os.environ["OCI_BUCKET"], model_prefix)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", choices=["cnn", "rnn"], required=True)
    parser.add_argument("--new", type=int, required=True, help="local version to evaluate")
    parser.add_argument("--baseline", required=True,
                        help="local version number, or 'remote' for the bucket's latest.json")
    parser.add_argument("--models-dir", type=Path, default=REPO_ROOT / "models")
    parser.add_argument("--prefix", default="models", help="bucket key prefix (remote only)")
    args = parser.parse_args()

    new = _local_card(args.models_dir, args.model, args.new)
    if args.baseline == "remote":
        old = _remote_latest_card(args.model, args.prefix)
        if old is None:
            sys.exit("no promoted remote version to compare against")
        old_label = f"remote v{old.get('version')}"
    else:
        old = _local_card(args.models_dir, args.model, int(args.baseline))
        old_label = f"v{args.baseline}"

    result = compare(new, old, load_thresholds(args.model))
    print(format_result(result, new_label=f"v{args.new}", old_label=old_label))
    sys.exit(0 if result.passed else 1)


if __name__ == "__main__":
    main()
