"""Einstiegspunkt der HA-App: Worker + Ingress-Panel in einem Prozess."""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from aiohttp import web

from . import config
from .db import DB
from .web import create_app
from .worker import Worker


async def main() -> None:
    cfg = config.load()
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db = DB(config.DATA_DIR / "ablagebiber.db")
    worker = Worker(cfg, db)
    app = create_app(worker)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", "8099")))
    await site.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    task = asyncio.create_task(worker.run())
    await stop.wait()
    logging.info("Ablagebiber beendet sich (Signal)")
    task.cancel()
    await worker.storage.close()
    await worker.llm.close()
    await worker.ha.close()
    await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
