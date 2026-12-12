"""Load-test a running serving container's POST /predict.

A pure HTTP client (httpx + asyncio): it imports nothing from serving/, so it measures
what a real caller sees - JSON parsing, preprocessing, inference and the network.

It asks GET /version for the model's input type, then sends image or text payloads
from `--concurrency` parallel workers and reports throughput, latency percentiles and
errors. --max-p95-ms / --max-error-rate turn it into a pass/fail check (exit code 1).

Against the VM, prefer an SSH tunnel to the container port (bypasses nginx and the
PROXY_KEY gate, and keeps the test off the public interface), and keep concurrency
low - the Always Free instance has a fraction of one OCPU:
    ssh -L 8001:127.0.0.1:8001 <vm>
    python scripts/load_test.py --url http://127.0.0.1:8001 --concurrency 2 --requests 100

Usage:
    python scripts/load_test.py --url http://127.0.0.1:8001 --requests 200
    python scripts/load_test.py --url https://api.example.com/cnn --duration 30 \\
        --header "X-Proxy-Key: <key>" --max-p95-ms 500 --output report.json
"""

import argparse
import asyncio
import base64
import json
import random
import statistics
import struct
import sys
import time
import zlib
from collections import Counter
from pathlib import Path

import httpx

SAMPLE_TEXTS = [
    "Stocks rallied on Wall Street after the central bank held interest rates steady",
    "The home team won the championship in a dramatic overtime finish",
    "New smartphone chip promises longer battery life and faster AI features",
    "Leaders met at the summit to discuss climate policy and trade agreements",
    "Oil prices fell as supply concerns eased across global markets",
    "Researchers unveiled a telescope image of a distant galaxy cluster",
    "The striker signed a record transfer deal with the European club",
    "Election officials began counting ballots after polls closed nationwide",
]


def make_png(width: int, height: int, rng: random.Random) -> bytes:
    """A random-pixel RGB PNG built with the stdlib (no Pillow needed)."""
    raw = b"".join(
        b"\x00" + bytes(rng.randrange(256) for _ in range(width * 3)) for _ in range(height)
    )

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def build_payloads(input_type: str, images_dir: Path | None = None,
                   texts_file: Path | None = None, n: int = 16, seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    if input_type == "image":
        if images_dir:
            files = sorted(p for p in images_dir.iterdir()
                           if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp"})
            if not files:
                sys.exit(f"no images in {images_dir}")
            blobs = [p.read_bytes() for p in files]
        else:
            blobs = [make_png(32, 32, rng) for _ in range(n)]
        return [{"image_base64": base64.b64encode(b).decode()} for b in blobs]
    if input_type == "text":
        texts = (texts_file.read_text(encoding="utf-8").splitlines() if texts_file
                 else SAMPLE_TEXTS)
        return [{"text": t} for t in texts if t.strip()]
    sys.exit(f"unsupported input_type {input_type!r}")


def _percentile(sorted_vals: list[float], q: float) -> float:
    idx = min(len(sorted_vals) - 1, max(0, round(q / 100 * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


async def run_load_test(
    client: httpx.AsyncClient,
    *,
    concurrency: int = 4,
    requests: int | None = 200,
    duration: float | None = None,
    warmup: int = 5,
    images_dir: Path | None = None,
    texts_file: Path | None = None,
) -> dict:
    """Drive POST /predict on `client` (base_url already set) and return a report dict."""
    version = (await client.get("/version")).raise_for_status().json()
    payloads = build_payloads(version["input_type"], images_dir, texts_file)

    for i in range(warmup):
        await client.post("/predict", json=payloads[i % len(payloads)])

    latencies: list[float] = []
    statuses: Counter = Counter()
    errors: Counter = Counter()
    sent = 0
    deadline = time.perf_counter() + duration if duration else None

    def take() -> int | None:
        nonlocal sent
        if deadline is not None:
            if time.perf_counter() >= deadline:
                return None
        elif sent >= requests:
            return None
        sent += 1
        return sent

    async def worker():
        while (n := take()) is not None:
            payload = payloads[n % len(payloads)]
            t0 = time.perf_counter()
            try:
                r = await client.post("/predict", json=payload)
                statuses[r.status_code] += 1
            except httpx.HTTPError as e:
                errors[type(e).__name__] += 1
                continue
            latencies.append((time.perf_counter() - t0) * 1000)

    started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(concurrency)))
    elapsed = time.perf_counter() - started

    ok = sum(c for s, c in statuses.items() if 200 <= s < 300)
    total = sum(statuses.values()) + sum(errors.values())
    lat = sorted(latencies)
    report = {
        "model_name": version.get("model_name"),
        "model_version": version.get("model_version"),
        "input_type": version["input_type"],
        "concurrency": concurrency,
        "total_requests": total,
        "successful": ok,
        "error_rate": round((total - ok) / total, 4) if total else 0.0,
        "status_codes": {str(k): v for k, v in sorted(statuses.items())},
        "transport_errors": dict(errors),
        "duration_s": round(elapsed, 3),
        "rps": round(total / elapsed, 2) if elapsed else 0.0,
    }
    if lat:
        report["latency_ms"] = {
            "p50": round(_percentile(lat, 50), 2),
            "p95": round(_percentile(lat, 95), 2),
            "p99": round(_percentile(lat, 99), 2),
            "max": round(lat[-1], 2),
            "mean": round(statistics.fmean(lat), 2),
        }
    return report


def format_report(r: dict) -> str:
    lines = [
        f"model:        {r['model_name']} v{r['model_version']} ({r['input_type']})",
        f"requests:     {r['total_requests']} in {r['duration_s']}s "
        f"@ concurrency {r['concurrency']} -> {r['rps']} req/s",
        f"success:      {r['successful']}  error rate: {r['error_rate']:.2%}",
        f"status codes: {r['status_codes']}"
        + (f"  transport errors: {r['transport_errors']}" if r["transport_errors"] else ""),
    ]
    if "latency_ms" in r:
        lat = r["latency_ms"]
        lines.append(f"latency ms:   p50 {lat['p50']}  p95 {lat['p95']}  p99 {lat['p99']}  "
                     f"max {lat['max']}  mean {lat['mean']}")
    return "\n".join(lines)


def check_thresholds(report: dict, max_p95_ms: float | None,
                     max_error_rate: float | None) -> list[str]:
    failures = []
    if max_error_rate is not None and report["error_rate"] > max_error_rate:
        failures.append(f"error rate {report['error_rate']:.2%} > {max_error_rate:.2%}")
    if max_p95_ms is not None:
        p95 = report.get("latency_ms", {}).get("p95")
        if p95 is None or p95 > max_p95_ms:
            failures.append(f"p95 {p95} ms > {max_p95_ms} ms")
    return failures


def _parse_headers(values: list[str]) -> dict:
    headers = {}
    for v in values:
        if ":" not in v:
            sys.exit(f"--header must look like 'Name: value', got {v!r}")
        k, val = v.split(":", 1)
        headers[k.strip()] = val.strip()
    return headers


async def _main(args) -> int:
    async with httpx.AsyncClient(
        base_url=args.url.rstrip("/"),
        headers=_parse_headers(args.header),
        timeout=args.timeout,
        limits=httpx.Limits(max_connections=args.concurrency),
    ) as client:
        report = await run_load_test(
            client,
            concurrency=args.concurrency,
            requests=None if args.duration else args.requests,
            duration=args.duration,
            warmup=args.warmup,
            images_dir=args.images,
            texts_file=args.texts,
        )
    print(format_report(report))
    if args.output:
        args.output.write_text(json.dumps(report, indent=2))
        print(f"wrote {args.output}")
    failures = check_thresholds(report, args.max_p95_ms, args.max_error_rate)
    for f in failures:
        print(f"FAIL: {f}")
    return 1 if failures else 0


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--url", required=True, help="base URL, e.g. http://127.0.0.1:8001")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--requests", type=int, default=200, help="total requests to send")
    parser.add_argument("--duration", type=float, default=None,
                        help="run for N seconds instead of a fixed request count")
    parser.add_argument("--warmup", type=int, default=5, help="untimed requests first")
    parser.add_argument("--header", action="append", default=[],
                        help="extra header, e.g. 'X-Proxy-Key: <key>' (repeatable)")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--images", type=Path, default=None,
                        help="directory of real images to send (CNN)")
    parser.add_argument("--texts", type=Path, default=None,
                        help="file with one text per line (RNN)")
    parser.add_argument("--max-p95-ms", type=float, default=None)
    parser.add_argument("--max-error-rate", type=float, default=None)
    parser.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    args = parser.parse_args()
    sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
