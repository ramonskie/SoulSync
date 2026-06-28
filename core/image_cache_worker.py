"""Warm disk image cache off hot request path."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Optional

from config.settings import config_manager
from core.worker_utils import interruptible_sleep
from utils.logging_config import get_logger

logger = get_logger("image_cache_worker")

DEFAULT_QUEUE_SIZE = 10_000
DEFAULT_WORKER_DELAY_SECONDS = 0.05


@dataclass(frozen=True)
class ImageCacheWorkerStats:
    queued: int
    processed: int
    failed: int
    dropped: int
    running: bool
    current_url: Optional[str]


class ImageCacheWorker:
    """One worker. Bounded queue. Dedupe URLs."""

    def __init__(self, *, max_queue_size: int = DEFAULT_QUEUE_SIZE, delay_seconds: float = DEFAULT_WORKER_DELAY_SECONDS):
        self._queue: queue.Queue[str] = queue.Queue(maxsize=max_queue_size)
        self._queued_urls: set[str] = set()
        self._queued_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._delay_seconds = delay_seconds
        self._processed = 0
        self._failed = 0
        self._dropped = 0
        self._current_url: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="image-cache-worker")
        self._thread.start()
        logger.info("Image cache worker started")

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=5)
        logger.info("Image cache worker stopped")

    def enqueue(self, url: str | None) -> bool:
        if not url or config_manager.get("image_cache.enabled", True) is False:
            return False

        text = str(url).strip()
        if not text.startswith(("http://", "https://")):
            return False

        with self._queued_lock:
            if text in self._queued_urls:
                return True
            try:
                self._queue.put_nowait(text)
            except queue.Full:
                self._dropped += 1
                return False
            self._queued_urls.add(text)

        self.start()
        return True

    def get_stats(self) -> ImageCacheWorkerStats:
        thread = self._thread
        return ImageCacheWorkerStats(
            queued=self._queue.qsize(),
            processed=self._processed,
            failed=self._failed,
            dropped=self._dropped,
            running=bool(thread and thread.is_alive()),
            current_url=self._current_url,
        )

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                url = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            self._current_url = url
            try:
                from core.image_cache import get_image_cache

                get_image_cache().get_url(url)
                self._processed += 1
            except Exception as exc:
                self._failed += 1
                logger.debug("image cache warm failed for %s: %s", url, exc)
            finally:
                with self._queued_lock:
                    self._queued_urls.discard(url)
                self._current_url = None
                self._queue.task_done()

            interruptible_sleep(self._stop_event, self._delay_seconds)


_worker: ImageCacheWorker | None = None
_worker_lock = threading.Lock()


def get_image_cache_worker() -> ImageCacheWorker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = ImageCacheWorker()
        return _worker


def enqueue_image_url(url: str | None) -> bool:
    return get_image_cache_worker().enqueue(url)
