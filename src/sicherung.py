"""Dateien ändern, ohne etwas zu verlieren: vorher Sicherung „<name>.bak“."""

import json
import os
import shutil
import sqlite3
from datetime import date
from pathlib import Path
from typing import Optional, Union


def sichere(pfad: Path) -> None:
    """Kopiert die alte Fassung nach <name>.bak (überschreibt die vorige Sicherung)."""
    if pfad.is_file():
        shutil.copy2(pfad, pfad.with_name(pfad.name + ".bak"))


def schreibe(pfad: Path, inhalt: Union[str, bytes]) -> None:
    """Schreibt erst in eine Zwischendatei und tauscht dann aus – bricht etwas
    ab, bleibt die alte Datei heil. Die alte Fassung liegt danach in .bak."""
    pfad = pfad.resolve()  # Symlink bleibt Symlink, geändert wird das Ziel
    sichere(pfad)
    zwischen = pfad.with_name(pfad.name + ".neu")
    if isinstance(inhalt, bytes):
        zwischen.write_bytes(inhalt)
    else:
        zwischen.write_text(inhalt, encoding="utf-8")
    os.replace(zwischen, pfad)


def schreibe_json(pfad: Path, daten) -> None:
    schreibe(pfad, json.dumps(daten, ensure_ascii=False, indent=4) + "\n")


SICHERUNGEN_BEHALTEN = 7


def sichere_datenbank(
    db_pfad: Path, ordner: Path, behalten: int = SICHERUNGEN_BEHALTEN
) -> Optional[Path]:
    """Einmal am Tag eine Kopie der Datenbank nach <ordner>/<name>-<Datum>.db;
    die ältesten über `behalten` hinaus werden gelöscht. Nutzt die
    SQLite-Sicherung, damit die Kopie auch bei laufendem Bot stimmig ist.
    Rückgabe: neue Sicherung, None = heute schon gesichert / keine Datenbank."""
    if not db_pfad.is_file():
        return None
    ziel = ordner / f"{db_pfad.stem}-{date.today().isoformat()}.db"
    if ziel.exists():
        return None
    ordner.mkdir(parents=True, exist_ok=True)
    zwischen = ziel.with_name(ziel.name + ".neu")
    quelle = sqlite3.connect(db_pfad)
    kopie = sqlite3.connect(zwischen)
    try:
        quelle.backup(kopie)
    finally:
        kopie.close()
        quelle.close()
    os.replace(zwischen, ziel)
    alle = sorted(ordner.glob(f"{db_pfad.stem}-????-??-??.db"))
    for alt in alle[:-behalten]:
        alt.unlink()
    return ziel
