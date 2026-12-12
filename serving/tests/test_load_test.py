"""scripts/load_test.py driven in-process against the serving app (no network)."""

import asyncio
import base64
import io
import sys
from pathlib import Path

import httpx
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from load_test import check_thresholds, format_report, make_png, run_load_test  # noqa: E402


def _run(client, **kwargs):
    # cnn_client/rnn_client already ran the app's lifespan, so the model is loaded;
    # ASGITransport then talks to that same app object.
    async def go():
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            return await run_load_test(c, **kwargs)

    return asyncio.run(go())


def test_generated_png_is_valid():
    import random

    img = Image.open(io.BytesIO(make_png(32, 32, random.Random(0))))
    img.load()
    assert img.size == (32, 32) and img.mode == "RGB"


def test_load_test_cnn(cnn_client):
    report = _run(cnn_client, concurrency=3, requests=12, warmup=1)
    assert report["model_name"] == "cnn"
    assert report["input_type"] == "image"
    assert report["total_requests"] == 12
    assert report["error_rate"] == 0.0
    assert report["status_codes"] == {"200": 12}
    lat = report["latency_ms"]
    assert 0 < lat["p50"] <= lat["p95"] <= lat["p99"] <= lat["max"]
    assert "req/s" in format_report(report)
    assert check_thresholds(report, max_p95_ms=1e6, max_error_rate=0.0) == []
    assert check_thresholds(report, max_p95_ms=0.0, max_error_rate=None)


def test_load_test_rnn(rnn_client):
    report = _run(rnn_client, concurrency=2, requests=6, warmup=0)
    assert report["input_type"] == "text"
    assert report["successful"] == 6


def test_load_test_uses_real_image_dir(cnn_client, tmp_path, png_b64):
    (tmp_path / "x.png").write_bytes(base64.b64decode(png_b64))
    report = _run(cnn_client, concurrency=1, requests=2, warmup=0, images_dir=tmp_path)
    assert report["successful"] == 2
