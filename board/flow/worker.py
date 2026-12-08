"""Background thread that runs the engine when woken and every POLL_SECONDS."""

import logging
import threading

from board.core import config
from board.flow.engine import Engine

log = logging.getLogger("mao")


class Worker:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._wake = threading.Event()
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="mao-flow", daemon=True)

    def start(self) -> None:
        self._wake.set()  # catch up right away
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        self._thread.join(timeout=70)  # longer than any one HTTP call

    def _run(self) -> None:
        while True:
            self._wake.wait(config.POLL_SECONDS)
            self._wake.clear()
            if self._stopping:
                return
            try:
                self._engine.tick()
            except Exception:
                log.exception("tick failed")
