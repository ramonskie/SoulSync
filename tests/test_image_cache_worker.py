from __future__ import annotations

import time

from core.image_cache_worker import ImageCacheWorker


def test_worker_deduplicates_queued_urls(monkeypatch):
    monkeypatch.setattr("core.image_cache_worker.config_manager.get", lambda key, default=None: True)
    worker = ImageCacheWorker(max_queue_size=10)

    assert worker.enqueue("https://images.example.test/cover.jpg") is True
    assert worker.enqueue("https://images.example.test/cover.jpg") is True

    stats = worker.get_stats()
    assert stats.queued == 1
    worker.stop()


def test_worker_processes_enqueued_urls(monkeypatch):
    monkeypatch.setattr("core.image_cache_worker.config_manager.get", lambda key, default=None: True)
    processed = []

    class FakeCache:
        def get_url(self, url):
            processed.append(url)

    monkeypatch.setattr("core.image_cache.get_image_cache", lambda: FakeCache())

    worker = ImageCacheWorker(max_queue_size=10, delay_seconds=0)
    worker.enqueue("https://images.example.test/cover.jpg")

    deadline = time.time() + 2
    while not processed and time.time() < deadline:
        time.sleep(0.01)

    worker.stop()
    stats = worker.get_stats()

    assert processed == ["https://images.example.test/cover.jpg"]
    assert stats.processed == 1
