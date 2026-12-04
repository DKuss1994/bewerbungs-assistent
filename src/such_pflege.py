"""Suchbegriffe der Stellensuche ansehen und ändern – auch per Chat.

Zeigt je Begriff, was er bisher gebracht hat (gefunden / passend / beworben),
damit man sieht, welche sich lohnen. Gespeichert wird in data/kriterien.json
(alte Fassung bleibt als .bak); alle anderen Einstellungen bleiben unberührt."""

import json
from typing import List, Optional

from src.anlagen import lies_seitenangabe
from src.config import AppConfig
from src.dialog import Dialog, waehle
from src.kriterien import DATEI, Kriterien
from src.sicherung import schreibe_json
from src.stellen import StellenDB


def begriffe_aus_eingabe(text: str) -> List[str]:
    """„Leitstelle, IT-Koordinator“ → ["Leitstelle", "IT-Koordinator"]"""
    return [" ".join(t.split()) for t in text.split(",") if t.strip()]


class SuchPflege:
    def __init__(self, config: AppConfig, dialog: Dialog):
        self.config = config
        self.dialog = dialog
        self.pfad = config.data_dir / DATEI

    def _lies(self) -> dict:
        return json.loads(self.pfad.read_text(encoding="utf-8"))

    def _begriffe(self) -> List[str]:
        # Fehlt der Eintrag, sucht der Agent mit den Standard-Begriffen
        return list(self._lies().get("suchbegriffe") or Kriterien().suchbegriffe)

    def _speichere(self, begriffe: List[str]) -> None:
        daten = self._lies()
        daten["suchbegriffe"] = begriffe
        schreibe_json(self.pfad, daten)

    def uebersicht(self) -> str:
        begriffe = self._begriffe()
        zahlen = StellenDB(self.config.db_path).zahlen_je_begriff(begriffe)
        zeilen = ["🔎 Deine Suchbegriffe (gefunden / passend / beworben):"]
        for i, b in enumerate(begriffe, 1):
            z = zahlen[b]
            zeilen.append(
                f"   {i}. {b}  –  {z['gefunden']} / {z['passend']} / {z['beworben']}"
            )
        if not begriffe:
            zeilen.append("   (keine – die Stellensuche findet so nichts)")
        return "\n".join(zeilen)

    def menue(self) -> None:
        if not self.pfad.exists():
            self.dialog.zeige(
                "Die Stellensuche ist noch nicht eingerichtet – dafür braucht es "
                "deine PLZ: python -m src.einrichtung"
            )
            return
        while True:
            self.dialog.zeige(self.uebersicht())
            wahl = waehle(
                self.dialog,
                "[neu] Begriff hinzufügen / [weg] entfernen / [fertig]: ",
                ["neu", "weg", "fertig"],
            )
            if wahl == "neu":
                self.neu()
            elif wahl == "weg":
                self.weg()
            else:
                return

    def neu(self) -> None:
        antwort = self.dialog.frage(
            "Neuer Suchbegriff, z.B. „Leitstelle“ (mehrere mit Komma): "
        )
        neue = begriffe_aus_eingabe(antwort or "")
        if not neue:
            return
        begriffe = self._begriffe()
        vorhanden = {b.lower() for b in begriffe}
        neu = []
        for b in neue:
            if b.lower() not in vorhanden:
                vorhanden.add(b.lower())
                neu.append(b)
        if not neu:
            self.dialog.zeige("Die Begriffe sind schon in der Liste.")
            return
        self._speichere(begriffe + neu)
        self.dialog.zeige(
            f"✅ Hinzugefügt: {', '.join(neu)} – gesucht wird ab dem nächsten "
            "Lauf (/stellen), beim ersten Mal 4 Wochen zurück."
        )
        self._warne_ausschluss(neu)

    def _warne_ausschluss(self, neu: List[str]) -> None:
        """Ein Begriff, den der Titel-Filter sofort wieder aussortiert, bringt
        nichts – z.B. „IT-Leitung“, solange „Leitung“ ausgeschlossen ist."""
        k = Kriterien(
            titel_nicht=self._lies().get("titel_nicht", Kriterien().titel_nicht)
        )
        for b in neu:
            wort = k.titel_ausgeschlossen(b)
            if wort:
                self.dialog.zeige(
                    f"⚠️ „{b}“ enthält „{wort}“ – Stellen mit diesem Wort im "
                    "Titel sortiert der Agent aus (titel_nicht in kriterien.json)."
                )

    def weg(self) -> Optional[List[str]]:
        begriffe = self._begriffe()
        if not begriffe:
            return None
        antwort = self.dialog.frage("Welche entfernen? Nummer(n), z.B. 2 oder 1,3: ")
        nummern = lies_seitenangabe(antwort or "", len(begriffe))
        if not nummern:
            return None
        weg = [begriffe[n - 1] for n in sorted(set(nummern))]
        self._speichere([b for b in begriffe if b not in weg])
        self.dialog.zeige(f"🗑️ Entfernt: {', '.join(weg)}")
        return weg
