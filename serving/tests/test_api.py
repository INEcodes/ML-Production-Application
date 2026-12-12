import pytest
from conftest import CNN_LABELS, RNN_LABELS


def test_health_reports_latest_version(cnn_client):
    r = cnn_client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "model_name": "cnn", "model_version": 2}


def test_version_endpoint(cnn_client):
    body = cnn_client.get("/version").json()
    assert body["model_version"] == 2
    assert body["input_type"] == "image"
    assert body["git_commit"] == "abc123"
    assert body["labels"] == CNN_LABELS


def test_version_without_evaluation_or_benchmark_is_null(cnn_client):
    # Cards exported before evaluation/benchmarking existed (the fixture is one).
    body = cnn_client.get("/version").json()
    assert body["evaluation"] is None
    assert body["benchmark"] is None
    assert body["gate"] is None


def test_version_exposes_evaluation_benchmark_gate(monkeypatch, tmp_path_factory):
    import torch
    from conftest import TinyCNN, _client, _write_version

    root = tmp_path_factory.mktemp("models_full")
    card = {
        "model_name": "cnn",
        "version": 3,
        "test_metrics": {"test_accuracy": 0.8, "macro_f1": 0.79},
        "evaluation": {"class_order": CNN_LABELS, "per_class": {}, "confusion_matrix": []},
        "benchmark": {"batch_sizes": {"1": {"p95_ms": 1.5}}, "hardware": {"num_threads": 1}},
        "gate": {"passed": True, "baseline_version": 2, "failures": [], "warnings": []},
        "labels": CNN_LABELS,
        "preprocessing": {"input_type": "image", "image_size": 32, "channels": 3,
                          "mean": [0.5] * 3, "std": [0.5] * 3},
    }
    traced = torch.jit.trace(TinyCNN().eval(), torch.zeros(1, 3, 32, 32))
    _write_version(root / "cnn" / "v3", traced, card)

    with _client(monkeypatch, root, "cnn") as c:
        body = c.get("/version").json()
    assert body["evaluation"]["class_order"] == CNN_LABELS
    assert body["benchmark"]["batch_sizes"]["1"]["p95_ms"] == 1.5
    assert body["gate"]["passed"] is True


def test_pinned_version_is_loaded(monkeypatch, model_root):
    from conftest import _client

    with _client(monkeypatch, model_root, "cnn", version="v1") as c:
        assert c.get("/health").json()["model_version"] == 1


def test_predict_image(cnn_client, png_b64):
    r = cnn_client.post("/predict", json={"image_base64": png_b64})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["label"] in CNN_LABELS
    assert body["label"] == CNN_LABELS[body["class_index"]]
    assert set(body["probabilities"]) == set(CNN_LABELS)
    assert sum(body["probabilities"].values()) == pytest.approx(1.0, abs=1e-4)
    assert 0.0 <= body["confidence"] <= 1.0


def test_predict_image_data_url(cnn_client, png_b64):
    r = cnn_client.post("/predict", json={"image_base64": "data:image/png;base64," + png_b64})
    assert r.status_code == 200, r.text


def test_predict_text(rnn_client):
    r = rnn_client.post("/predict", json={"text": "Stocks rallied, the team WON!"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model_name"] == "rnn"
    assert body["label"] in RNN_LABELS
    assert len(body["probabilities"]) == len(RNN_LABELS)


def test_long_text_is_truncated_not_rejected(rnn_client):
    r = rnn_client.post("/predict", json={"text": "stocks " * 500})
    assert r.status_code == 200


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"text": "hello", "image_base64": "aGk="},
        {"text": ""},
        {"text": "hi", "unexpected": 1},
    ],
)
def test_request_validation(rnn_client, payload):
    assert rnn_client.post("/predict", json=payload).status_code == 422


# Separate tests: both clients wrap the same module-level app, so only one can be live.
def test_text_sent_to_image_model(cnn_client):
    assert cnn_client.post("/predict", json={"text": "hello"}).status_code == 422


def test_image_sent_to_text_model(rnn_client, png_b64):
    assert rnn_client.post("/predict", json={"image_base64": png_b64}).status_code == 422


def test_text_without_tokens(rnn_client):
    r = rnn_client.post("/predict", json={"text": "!!! ???"})
    assert r.status_code == 422
    assert "no tokens" in r.json()["detail"]


@pytest.mark.parametrize("bad", ["not base64 !!", "aGVsbG8gd29ybGQ="])  # 2nd = "hello world"
def test_bad_image(cnn_client, bad):
    assert cnn_client.post("/predict", json={"image_base64": bad}).status_code == 422


def test_request_id_is_echoed_or_generated(cnn_client):
    echoed = cnn_client.get("/health", headers={"X-Request-ID": "abc"})
    assert echoed.headers["x-request-id"] == "abc"
    assert len(cnn_client.get("/health").headers["x-request-id"]) == 32
