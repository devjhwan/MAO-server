import hashlib
import hmac
import threading

import pytest

from board.core import config
from board.flow.worker import Worker


def test_worker_ticks_at_start_when_woken_and_after_errors():
    ticked = threading.Semaphore(0)

    class Engine:
        def tick(self):
            ticked.release()
            raise RuntimeError("tick trouble")
    worker = Worker(Engine())
    worker.start()
    assert ticked.acquire(timeout=5)
    worker.wake()
    assert ticked.acquire(timeout=5)
    worker.stop()
    assert not worker._thread.is_alive()


@pytest.fixture
def woken(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app.state.worker, "wake", lambda: calls.append(1))
    return calls


def _post(client, secret, body=b'{"a": 1}'):
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    del client.headers["Authorization"]
    return client.post("/webhooks/github", content=body, headers={"X-Hub-Signature-256": f"sha256={signature}"})


def test_signed_webhook_wakes_the_worker(client, monkeypatch, woken):
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "s3cret")
    assert _post(client, "s3cret").status_code == 202 and woken


def test_unsigned_webhook_is_refused(client, monkeypatch, woken):
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "s3cret")
    assert _post(client, "wrong").status_code == 401
    assert client.post("/webhooks/github", json={}).status_code == 401 and not woken


def test_webhook_is_off_without_a_secret(client, monkeypatch, woken):
    monkeypatch.setattr(config, "WEBHOOK_SECRET", None)
    assert _post(client, "").status_code == 404 and not woken
