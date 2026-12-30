"""Request-driven, independent index writers. No source polling."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading

from .deepseek import Offline
from .ollama import Unavailable


class IndexWorkers:
    def __init__(self, vectors=None, graph=None):
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="index")
        self.lock = threading.Condition()
        self.jobs = {}
        self.index_cues = bool(vectors and graph and vectors.store.automatic)
        if vectors:
            self.jobs["vectors"] = vectors.fill
        if graph:
            self.jobs["graph"] = graph.build
        self.running = set()
        self.dirty = set()
        self.errors = {}
        self.closed = False

    def resume(self, *, graph=True, vectors=True):
        with self.lock:
            for name in self.jobs:
                if self.closed or not (graph if name == "graph" else vectors):
                    continue
                if name in self.running:
                    self.dirty.add(name)
                else:
                    self.running.add(name)
                    self.pool.submit(self._drain, name)

    def _drain(self, name):
        released = False
        try:
            while True:
                with self.lock:
                    if self.closed:
                        return
                    self.dirty.discard(name)
                n = self.jobs[name]()
                if name == "graph" and n and self.index_cues:
                    self.resume(graph=False)
                with self.lock:
                    self.errors.pop(name, None)
                    if not n and name not in self.dirty:
                        self.running.remove(name)
                        released = True
                        self.lock.notify_all()
                        return
        except (Unavailable, Offline, ValueError, sqlite3.Error, OSError) as exc:
            # A failed job stays pending. Only another accepted request can resume it.
            with self.lock:
                self.errors[name] = type(exc).__name__
        finally:
            with self.lock:
                if not released:
                    self.running.discard(name)
                self.lock.notify_all()

    def wait(self, seconds):
        with self.lock:
            return self.lock.wait_for(lambda: not self.running, seconds)

    def close(self):
        with self.lock:
            self.closed = True
        self.pool.shutdown(wait=True, cancel_futures=True)
