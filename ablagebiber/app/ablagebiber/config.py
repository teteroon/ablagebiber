"""Konfiguration aus den App-Optionen (/data/options.json) plus Standardwerte.

Zugangsdaten stehen nie im Code: sie kommen aus den App-Optionen (Feldtyp password).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))

STORAGES = ("local", "google_drive", "onedrive", "mac_bridge", "windows_bridge")
PROVIDERS = ("mistral", "openai", "ollama")

# Konfigurationsschlüssel -> Standardname des Ordners
FOLDER_KEYS = {
    "folder_contracts": "Verträge",
    "folder_statements": "Kontoauszüge",
    "folder_payroll_tax": "Lohn und Steuer",
    "folder_invoices": "Rechnungen und Nachweise",
    "folder_authorities": "Institutionen",
    "folder_health": "Gesundheit",
    "folder_personal": "Persönliches",
    "folder_other": "Sonstiges",
}


@dataclass
class Config:
    # "shadow" schreibt nichts (nur Vorschläge im Panel), "live" sortiert.
    mode: str = "shadow"

    # -- Ablage ----------------------------------------------------------
    storage: str = "local"
    local_inbox: str = "/share/ablagebiber/Eingang"
    local_archive: str = "/share/ablagebiber/Unterlagen"
    gdrive_client_id: str = ""
    gdrive_client_secret: str = ""
    gdrive_inbox_folder: str = "Ablagebiber/Eingang"
    gdrive_archive_folder: str = "Ablagebiber/Unterlagen"
    onedrive_client_id: str = ""
    onedrive_tenant: str = "consumers"  # private Konten; Firmenkonten: Verzeichnis-ID oder "organizations"
    onedrive_inbox_folder: str = "Ablagebiber/Eingang"
    onedrive_archive_folder: str = "Ablagebiber/Unterlagen"
    bridge_url: str = ""
    bridge_token: str = ""

    # -- Sprachmodell ----------------------------------------------------
    llm_provider: str = "mistral"
    llm_api_key: str = ""
    llm_base_url: str = ""  # leer = Standardadresse des Anbieters
    llm_model: str = "mistral-small-latest"
    llm_escalation_model: str = ""  # zweites Modell für unsichere Fälle, leer = gleiches Modell
    llm_review_model: str = ""  # unabhängiger Prüfer, leer = aus
    llm_num_ctx: int = 8192  # nur Ollama
    llm_timeout_s: int = 300
    llm_monthly_token_limit: int = 0  # 0 = keine Grenze
    send_images: bool = True

    # -- Haushalt --------------------------------------------------------
    family_name: str = ""
    household: list = field(default_factory=list)
    extra_rules: str = ""
    tax_tag: bool = True
    folder_contracts: str = ""
    folder_statements: str = ""
    folder_payroll_tax: str = ""
    folder_invoices: str = ""
    folder_authorities: str = ""
    folder_health: str = ""
    folder_personal: str = ""
    folder_other: str = ""

    # -- Verarbeitung ----------------------------------------------------
    ocr_languages: str = "deu+eng"
    poll_interval_s: int = 30
    confidence_threshold: float = 0.85
    sonstiges_threshold: float = 0.6
    person_min_sources: int = 2
    dedup_phash_max_distance: int = 6
    dedup_text_similarity: float = 0.97
    sonstiges_reprocess_days: int = 7
    finder_tag_version: str = "ablagebiber"
    unprocessable_tag: str = "Nicht verarbeitbar"
    sensors: bool = True
    notify_service: str = ""  # z. B. "notify.mobile_app_mein_handy"; leer = persistent_notification
    log_level: str = "INFO"

    @property
    def live(self) -> bool:
        return self.mode == "live"

    def folder_names(self) -> dict[str, str]:
        return {default: getattr(self, key) for key, default in FOLDER_KEYS.items() if getattr(self, key)}


def load(path: Path | None = None) -> Config:
    path = path or DATA_DIR / "options.json"
    cfg = Config()
    raw: dict = {}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8") or "{}")
    known = {f.name for f in fields(Config)}
    for k, v in raw.items():
        if k in known and v is not None and v != "":
            setattr(cfg, k, type(getattr(cfg, k))(v))
    if cfg.mode not in ("shadow", "live"):
        cfg.mode = "shadow"
    if cfg.storage not in STORAGES:
        cfg.storage = "local"
    if cfg.llm_provider not in PROVIDERS:
        cfg.llm_provider = "mistral"
    return cfg
