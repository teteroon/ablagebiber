"""Ablage: wo Eingang und Unterlagen liegen.

Fünf Arten mit derselben Schnittstelle:

- ``local``         Ordner in Home Assistant (/share oder /media)
- ``google_drive``  Ordner in Google Drive
- ``onedrive``      OneDrive direkt, mit eigener App-Registrierung bei Microsoft
- ``mac_bridge``    iCloud Drive oder OneDrive über den kleinen Dienst auf einem Mac (mit Finder-Tags)
- ``windows_bridge`` OneDrive über denselben Dienst auf einem Windows-PC

Jede Ablage bietet: health, list, read, write, tags, set_xattrs, delete, move, cleanup,
convert_office, close. Die Wurzeln heißen ``inbox`` (Eingang) und ``unterlagen`` (Ablage).
"""
from __future__ import annotations

from pathlib import Path

from ..config import Config
from .base import XATTR_PREFIX, StorageError


def create(cfg: Config, data_dir: Path):
    if cfg.storage == "google_drive":
        from .gdrive import GoogleDriveStorage
        return GoogleDriveStorage(cfg.gdrive_client_id, cfg.gdrive_client_secret, cfg.gdrive_inbox_folder,
                                  cfg.gdrive_archive_folder, data_dir)
    if cfg.storage == "onedrive":
        from .onedrive import OneDriveStorage
        return OneDriveStorage(cfg.onedrive_client_id, cfg.onedrive_tenant, cfg.onedrive_inbox_folder,
                               cfg.onedrive_archive_folder, data_dir)
    if cfg.storage in ("mac_bridge", "windows_bridge"):
        from .bridge import Bridge
        return Bridge(cfg.bridge_url, cfg.bridge_token)
    from .local import LocalStorage
    return LocalStorage(cfg.local_inbox, cfg.local_archive, data_dir)


__all__ = ["create", "StorageError", "XATTR_PREFIX"]
