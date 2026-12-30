import os
import sys
import tempfile
from pathlib import Path

import pytest

# Nie nach /data schreiben (auf CI-Rechnern nicht erlaubt); muss vor dem ersten Import stehen.
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="ablagebiber-test-"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ablagebiber" / "app"))
sys.path.insert(0, str(ROOT / "mac" / "bridge"))

from ablagebiber import household, taxonomy  # noqa: E402

# Erfundener Haushalt für die Tests.
HOUSEHOLD = [
    {"name": "Max", "role": "erwachsen", "salutation": "herr"},
    {"name": "Erika", "former_names": "Beispiel", "role": "erwachsen", "salutation": "frau"},
    {"name": "Mia", "role": "kind"},
    {"name": "Ben", "role": "kind"},
]


@pytest.fixture(autouse=True)
def _household():
    household.configure("Mustermann", HOUSEHOLD)
    taxonomy.set_folder_names({})
    yield
