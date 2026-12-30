"""Duplikaterkennung ohne Sprachmodell.

L1: SHA-256 identisch -> Duplikat, Löschen nur wenn die bekannte Kopie existiert
    (die Ablage prüft das beim Löschen erneut).
L2: pHash der ersten Seite (4 Rotationen) als Vorfilter, max. 3 Kandidaten.
    Entscheidung über Textähnlichkeit der OCR-Texte (rapidfuzz). Ein L2-Treffer wird
    NIE gelöscht, nur mit dem Tag „Duplikat?“ markiert.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass

from PIL import Image
from rapidfuzz import fuzz


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# DCT-II-Koeffizienten für 32 Punkte, nur die ersten 8 Frequenzen (mehr braucht der pHash nicht).
_N, _K = 32, 8
_COS = [[math.cos(math.pi * k * (2 * n + 1) / (2 * _N)) for n in range(_N)] for k in range(_K)]


def _phash_gray(g: Image.Image) -> str:
    """pHash wie imagehash.phash (32x32 LANCZOS, 2D-DCT, 8x8 Tieffrequenz > Median, 16 Hex-Zeichen),
    in reinem Python statt numpy/scipy (spart Arbeitsspeicher)."""
    small = g.resize((_N, _N), Image.Resampling.LANCZOS)
    px = list(small.tobytes())  # Modus L: ein Byte je Pixel
    rows = [px[i * _N:(i + 1) * _N] for i in range(_N)]
    # erst entlang der Zeilenachse (axis 0), dann entlang der Spaltenachse (axis 1), wie imagehash
    a = [[sum(_COS[k][i] * rows[i][j] for i in range(_N)) for j in range(_N)] for k in range(_K)]
    low = [sum(_COS[l][j] * a[k][j] for j in range(_N)) for k in range(_K) for l in range(_K)]
    srt = sorted(low)
    med = (srt[31] + srt[32]) / 2
    bits = "".join("1" if v > med else "0" for v in low)
    return f"{int(bits, 2):016x}"


def phash(img: Image.Image) -> str:
    return _phash_gray(img.convert("L"))


def phash_rotations(img: Image.Image) -> list[str]:
    g = img.convert("L")
    return [_phash_gray(g.rotate(a, expand=True)) for a in (0, 90, 180, 270)]


def distance(a: str, b: str) -> int:
    try:
        if len(a) != len(b):
            return 64
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except Exception:
        return 64


@dataclass
class DupDecision:
    duplicate: bool
    path: str | None
    reason: str
    score: float = 0.0


def phash_candidates(rotations: list[str], index: dict[str, dict], max_distance: int,
                     limit: int = 3) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for path, meta in index.items():
        ph = meta.get("phash")
        if not ph:
            continue
        d = min(distance(r, ph) for r in rotations)
        if d <= max_distance:
            out.append((d, path))
    out.sort()
    return out[:limit]


def text_similarity(a: str, b: str) -> float:
    a, b = " ".join(a.split())[:20000], " ".join(b.split())[:20000]
    if not a or not b:
        return 0.0
    return fuzz.ratio(a, b) / 100.0


def decide(new_text: str, cand_text: str, cand_path: str, threshold: float,
           same_date: bool) -> DupDecision:
    sim = text_similarity(new_text, cand_text)
    if sim >= threshold and same_date:
        return DupDecision(True, cand_path, f"Textähnlichkeit {sim:.3f}, gleiches Datum", sim)
    return DupDecision(False, cand_path, f"Textähnlichkeit {sim:.3f}, gleiches Datum={same_date}", sim)
