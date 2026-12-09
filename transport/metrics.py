import asyncio
import json
import resource
import sys
import time
from datetime import datetime, timezone


class Metrics:
    def __init__(self, path):
        self.path = path
        self.queue = asyncio.Queue(maxsize=4096)
        self.dropped = 0

    def emit(self, event, room=None, **fields):
        if self.queue.full():
            self.dropped += 1
            return
        self.queue.put_nowait({
            "event": event, "room": room,
            "utc": datetime.now(timezone.utc).isoformat(),
            "monotonic_ns": time.monotonic_ns(),
            **fields,
        })

    def append(self, batch):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as file:
            file.writelines(json.dumps(row, allow_nan=False) + "\n" for row in batch)

    async def run(self):
        while (row := await self.queue.get()) is not None:
            batch = [row]
            stopping = False
            while len(batch) < 256 and not self.queue.empty():
                row = self.queue.get_nowait()
                if row is None:
                    stopping = True
                    break
                batch.append(row)
            if self.dropped:
                batch.append({"event": "metrics_dropped", "count": self.dropped})
                self.dropped = 0
            try:
                await asyncio.to_thread(self.append, batch)
            except OSError:
                print("Cannot write transport metrics", file=sys.stderr)
            if stopping:
                return

    async def sample_process(self):
        wall, cpu = time.monotonic(), time.process_time()
        while True:
            await asyncio.sleep(5)
            now, used = time.monotonic(), time.process_time()
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            self.emit("process", cpu_percent=100 * (used - cpu) / (now - wall),
                      peak_rss_bytes=rss if sys.platform == "darwin" else rss * 1024)
            wall, cpu = now, used
