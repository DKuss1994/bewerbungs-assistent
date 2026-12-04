"""Smarte Datenbank: lernt aus Einladungen und Absagen, was funktioniert."""

import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional

from src.berufsrichtung import Berufsrichtung
from src.database import verbinde

# Wie stark eine Rückmeldung die Projekt-Auswahl beeinflusst
BONUS_EINLADUNG = 1.0
MALUS_ABSAGE = -0.25


ERGEBNISSE = ("einladung", "absage", "offen", "ohne_antwort")

ART_NAMEN = {"stelle": "auf Stellenanzeige", "initiativ": "initiativ"}


def passungs_stufe(score) -> str:
    """Passung (0–100) grob einteilen, damit sich Ergebnisse vergleichen lassen."""
    if score is None:
        return "unbekannt"
    if score >= 75:
        return "hoch (ab 75 %)"
    return "mittel (50–74 %)" if score >= 50 else "niedrig (unter 50 %)"


class ErfolgsTracker:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._erkenne = Berufsrichtung().erkenne

    def _bewerbungen(self, nur_ergebnis: bool = True) -> List[Dict]:
        """nur_ergebnis: nur Einladungen/Absagen, sonst alle außer
        zurückgezogenen."""
        bedingung = (
            "status IN ('einladung', 'absage')"
            if nur_ergebnis
            else "status != 'zurueckgezogen'"
        )
        with verbinde(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    f"SELECT * FROM bewerbungen WHERE {bedingung}"
                ).fetchall()
            except sqlite3.OperationalError:
                # Tabelle/Spalten existieren noch nicht
                return []
            try:  # über welchen Suchbegriff die Stelle gefunden wurde
                begriffe = dict(
                    conn.execute(
                        "SELECT bewerbung_id, suchbegriff FROM stellen "
                        "WHERE bewerbung_id IS NOT NULL AND suchbegriff IS NOT NULL"
                    ).fetchall()
                )
            except sqlite3.OperationalError:  # Stellensuche nie gelaufen
                begriffe = {}
            return [{**dict(r), "suchbegriff": begriffe.get(r["id"])} for r in rows]

    def projekt_bonus(self, berufsrichtung: Optional[str] = None) -> Dict[str, float]:
        """Bonuspunkte pro Projekt-ID: Einladungen zählen stark, Absagen leicht
        negativ. Mit berufsrichtung nur Rückmeldungen derselben Richtung –
        Einladungen für Support sagen nichts über Entwickler-Stellen."""
        bonus: Dict[str, float] = defaultdict(float)
        for b in self._bewerbungen():
            if berufsrichtung and self._richtung(b) != berufsrichtung:
                continue
            wert = BONUS_EINLADUNG if b["status"] == "einladung" else MALUS_ABSAGE
            for pid in filter(None, (b["projekte"] or "").split(",")):
                bonus[pid] += wert
        return dict(bonus)

    def _richtung(self, b: Dict) -> str:
        """Gespeicherte Berufsrichtung, bei alten Einträgen aus der Position."""
        return b["berufsrichtung"] or self._erkenne(b["position"] or "")

    def statistik(self) -> Dict[str, Dict[str, Dict[str, int]]]:
        """Je Projekt, Berufsrichtung, Passungs-Stufe, Art (Stelle/initiativ)
        und Suchbegriff: Einladungen, Absagen, noch offen, ohne Antwort
        (geghosted). Erst mit allen vieren sieht man, ob wenige Einladungen an
        Absagen liegen oder daran, dass noch kaum jemand geantwortet hat."""
        stats = {
            k: defaultdict(lambda: dict.fromkeys(ERGEBNISSE, 0))
            for k in ("projekte", "berufsrichtung", "passung", "art", "suchbegriff")
        }
        for b in self._bewerbungen(nur_ergebnis=False):
            ergebnis = {"geghosted": "ohne_antwort"}.get(b["status"], b["status"])
            if ergebnis not in ERGEBNISSE:
                ergebnis = "offen"
            for pid in filter(None, (b["projekte"] or "").split(",")):
                stats["projekte"][pid][ergebnis] += 1
            stats["berufsrichtung"][self._richtung(b)][ergebnis] += 1
            stats["passung"][passungs_stufe(b["agent_self_score"])][ergebnis] += 1
            stats["art"][ART_NAMEN.get(b.get("art"), "auf Stellenanzeige")][
                ergebnis
            ] += 1
            if b.get("suchbegriff"):
                stats["suchbegriff"][b["suchbegriff"]][ergebnis] += 1
        return {k: dict(v) for k, v in stats.items()}
