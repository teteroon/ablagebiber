#!/usr/bin/env python3
"""Panel-Vorschau ohne Home Assistant: echtes Panel + echte API mit Demodaten.

Für Design-Arbeit am Panel (ablagebiber/app/ablagebiber/static/index.html). Startet den
Web-Teil der App mit einer temporären Datenbank, Fake-Ablage und Fake-LLM und füllt
Verlauf, Statistik, Absender und Fehler mit erfundenen, unverfänglichen Beispielen.
Keine echten Dokumente, keine Verbindung zu einer Ablage oder HA.

    python3 tools/panel_preview.py [--port 8099]
    → http://127.0.0.1:8099/
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ablagebiber" / "app"), str(ROOT / "tests")]

from aiohttp import web  # noqa: E402

from ablagebiber.config import Config  # noqa: E402
from ablagebiber.db import DB  # noqa: E402
from ablagebiber.pipeline import Outcome  # noqa: E402
from ablagebiber.web import create_app  # noqa: E402
from ablagebiber.worker import Worker  # noqa: E402
from fakes import FakeBridge, FakeLLM  # noqa: E402

DEMO = [
    ("Kontoauszug", "Kontoauszüge", "Musterbank", ["Max"], "Kontoauszug Max Musterbank Oktober 2025 - 01.11.2025.pdf"),
    ("Lohnschein", "Lohn und Steuer", "Beispiel GmbH", ["Erika"], "Lohnabrechnung Erika Beispiel GmbH November 2025 - 28.11.2025.pdf"),
    ("Rechnung", "Rechnungen und Nachweise", "Stadtwerke Beispielstadt", [], "Rechnung Stadtwerke Beispielstadt - 03.12.2025.pdf"),
    ("Arztbrief", "Gesundheit", "Praxis Dr. Beispiel", ["Mia"], "Arztbrief Mia Praxis Dr. Beispiel - 05.12.2025.pdf"),
    ("Versicherungsnachtrag", "Verträge", "Beispiel Versicherung", ["Max"], "Beitragsanpassung Max Beispiel Versicherung - 10.12.2025.pdf"),
    ("Zeugnis", "Persönliches", "Grundschule Beispielort", ["Ben"], "Halbjahresinformation Ben Grundschule Beispielort - 12.12.2025.pdf"),
    ("Bescheid", "Institutionen", "Familienkasse Beispiel", ["Erika", "Max"], "Bescheid Erika Max Familienkasse Beispiel - 15.12.2025.pdf"),
]


def seed(w: Worker) -> None:
    rnd = random.Random(7)
    db = w.db
    for name, aliases in [("Musterbank", ["Musterbank AG"]), ("Beispiel GmbH", []),
                          ("Stadtwerke Beispielstadt", ["SWB"]), ("Praxis Dr. Beispiel", []),
                          ("Beispiel Versicherung", ["Beispiel Versicherung AG"]), ("Familienkasse Beispiel", [])]:
        db.institution_upsert(name, aliases, [])
        for _ in range(rnd.randint(1, 30)):
            db.institution_bump(name)
    now = time.time()
    for i in range(60):
        t, folder, inst, pers, fname = DEMO[i % len(DEMO)]
        db.run(ts=now - i * 86400 * 3 - rnd.randint(0, 80000), file=f"Scan_{i:03d}.pdf", target=f"{folder}/{fname}",
               doc_type=t, folder=folder, institution=inst, personen=pers, confidence=round(rnd.uniform(0.8, 0.98), 2),
               escalated=int(rnd.random() < 0.25), model="mistral-small-latest", ocr_s=rnd.uniform(3, 20),
               llm_s=rnd.uniform(15, 45), total_s=rnd.uniform(25, 70), mode="shadow", outcome="proposed")
    for i, (t, folder, inst, pers, fname) in enumerate(DEMO):
        w._remember(Outcome(file=f"Scan_{i:03d}.pdf", outcome="proposed", target=f"{folder}/{fname}",
                            detail=t, classification={"doc_type": t, "folder": folder, "institution": inst,
                                                      "personen": pers, "steuer": t == "Lohnschein",
                                                      "confidence": 0.9, "route": "lokal"}).__dict__)
    w._remember(Outcome(file="Foto_Quittung.heic", outcome="duplicate", detail="Mögliches Duplikat").__dict__)
    w._remember(Outcome(file="kaputt.pdf", outcome="unprocessable", detail="PDF beschädigt").__dict__)
    db.error("kaputt.pdf", "Unprocessable", "PDF beschädigt oder verschlüsselt")
    db.error("Scan_099.pdf", "LLMError", "Anbieter nicht erreichbar (Beispiel)")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8099)
    args = ap.parse_args()
    tmp = tempfile.TemporaryDirectory()
    w = Worker(Config(household=[{"name": n} for n in ("Max", "Erika", "Mia", "Ben")]), DB(Path(tmp.name) / "preview.db"))
    w.storage = w.pipe.storage = FakeBridge()
    w.llm = FakeLLM()
    w.llm.model = w.cfg.llm_model
    await w.tick()
    seed(w)
    runner = web.AppRunner(create_app(w))
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", args.port).start()
    print(f"Panel-Vorschau: http://127.0.0.1:{args.port}/  (Strg+C beendet)")
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
