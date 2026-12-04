"""Eigene Einträge: Bewerbungen, die außerhalb des Agenten liefen, nachtragen
und bei jeder Bewerbung selbst Status oder Notizen setzen (z.B. nach einem
Telefonat oder wenn eine Einladung per Post kam).

Einladung/Absage zählen wie eine Rückmeldung per Mail – sie fließen also in
die Projekt-Auswahl und den Report ein."""

import re
from datetime import datetime
from typing import Dict, List, Optional

from src.config import AppConfig
from src.database import BewerbungsDB, normalisiere_firma
from src.dialog import Dialog, frage_email, waehle
from src.uebersicht import STATUS_SYMBOL, notiz_zeilen

MAX_AUSWAHL = 10  # so viele Bewerbungen stehen zur Auswahl
LAUFEND = ("gesendet", "einladung")
AKTIONEN = ["einladung", "absage", "zurueckgezogen", "offen", "notiz", "fertig"]


def lies_datum(text: str) -> Optional[datetime]:
    """„21.11.2026“, „21.11.26“ oder „21.11.“ (dieses Jahr) – None, wenn
    ungültig oder in der Zukunft."""
    treffer = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{2}|\d{4})?", text.strip())
    if not treffer:
        return None
    tag, monat, jahr = treffer.groups()
    jahr = int(jahr) if jahr else datetime.now().year
    if jahr < 100:
        jahr += 2000
    try:
        datum = datetime(jahr, int(monat), int(tag), 12)
    except ValueError:
        return None
    return datum if datum.date() <= datetime.now().date() else None


class Eintraege:
    def __init__(self, config: AppConfig, dialog: Dialog):
        self.config = config
        self.dialog = dialog
        self.db = BewerbungsDB(config.db_path)

    def _auswahl(self) -> List[Dict]:
        """Laufende zuerst, dann die übrigen – jeweils neueste zuerst."""
        alle = self.db.get_all_bewerbungen()
        laufend = [b for b in alle if b["status"] in LAUFEND]
        return (laufend + [b for b in alle if b["status"] not in LAUFEND])[:MAX_AUSWAHL]

    def menue(self) -> None:
        auswahl = self._auswahl()
        zeilen = ["📝 Eigener Eintrag"]
        for i, b in enumerate(auswahl, 1):
            symbol = STATUS_SYMBOL.get(b["status"], "•")
            zeilen.append(
                f"   {i}. {symbol} {b['unternehmen']} – {b['position'] or '?'}"
            )
        self.dialog.zeige("\n".join(zeilen))
        nummern = [str(i) for i in range(1, len(auswahl) + 1)]
        antwort = self.dialog.frage(
            "\nNummer oder Firmenname – oder [neu]: Bewerbung nachtragen "
            "(leer = fertig): ",
            optionen=nummern + ["neu"],
        )
        if not antwort:
            return
        antwort = antwort.strip()
        if antwort.lower() == "neu":
            b = self.neu()
        elif antwort in nummern:
            b = auswahl[int(antwort) - 1]
        else:
            b = self._suche(antwort)
            if b is None:
                self.dialog.zeige(
                    f"❓ Keine Bewerbung bei „{antwort}“ gefunden – "
                    "mit [neu] kannst du sie nachtragen."
                )
                return
        if b:
            self.bearbeite(b)

    def _suche(self, text: str) -> Optional[Dict]:
        """Neueste Bewerbung, deren Firmenname den Suchtext enthält („muster“
        findet „Muster IT GmbH“) – oder deren Name im Text vorkommt."""
        such = normalisiere_firma(text)
        for b in self.db.get_all_bewerbungen():
            if such and such in normalisiere_firma(b["unternehmen"]):
                return b
        return self.db.finde_bewerbung(text)

    # ---------- NEUE BEWERBUNG ----------
    def neu(self) -> Optional[Dict]:
        firma = self.dialog.frage("🏢 Firma: ")
        if not firma:
            return None
        firma = firma.strip()
        vorher = self.db.letzte_bewerbung_bei(firma)
        if vorher:
            datum = datetime.fromisoformat(vorher["datum_gesendet"])
            if (
                waehle(
                    self.dialog,
                    f"⚠️ Bei {vorher['unternehmen']} schon beworben am "
                    f"{datum:%d.%m.%Y} ({vorher['position']}). Trotzdem neu "
                    "eintragen? [j]a / [n]ein: ",
                    ["j", "n"],
                )
                != "j"
            ):
                return None
        position = self.dialog.frage("💼 Position: ")
        if position is None:
            return None
        datum = self._frage_datum()
        if datum is None:
            return None
        weg = waehle(
            self.dialog,
            "Wie beworben? [mail] / [portal] (auch Post, persönlich): ",
            ["mail", "portal"],
        )
        if weg is None:
            return None
        empfaenger = ""
        if weg == "mail":
            empfaenger = frage_email(
                self.dialog, "📧 An welche Adresse? (für Nachfassen, leer = egal): "
            )
            if empfaenger is None:
                return None
        telefon = self.dialog.frage("☎️ Telefon (leer = keins): ")
        if telefon is None:
            return None
        ansprechpartner = self.dialog.frage("👤 Ansprechpartner (leer = keiner): ")
        if ansprechpartner is None:
            return None

        bewerbung_id = self.db.insert_bewerbung(
            unternehmen=firma,
            position=position.strip(),
            agent_score=None,  # nicht vom Agenten bewertet – verfälscht sonst die Statistik
            empfaenger=empfaenger,
            kanal="email" if empfaenger else "portal",
            previous_id=vorher["id"] if vorher else None,
            telefon=telefon.strip(),
            ansprechpartner=ansprechpartner.strip(),
            datum=datum,
        )
        self.dialog.zeige(f"✅ {firma} eingetragen.")
        return self.db.get_bewerbung(bewerbung_id)

    def _frage_datum(self) -> Optional[datetime]:
        while True:
            antwort = self.dialog.frage("🗓️ Beworben am (TT.MM.JJJJ, leer = heute): ")
            if antwort is None:
                return None
            if not antwort.strip():
                return datetime.now()
            datum = lies_datum(antwort)
            if datum:
                return datum
            self.dialog.zeige("❌ Bitte so: 21.11.2026 (nicht in der Zukunft).")

    # ---------- BESTEHENDE BEWERBUNG ----------
    def _steckbrief(self, b: Dict) -> str:
        datum = datetime.fromisoformat(b["datum_gesendet"])
        weg = f"Mail an {b['empfaenger']}" if b["empfaenger"] else "Portal"
        symbol = STATUS_SYMBOL.get(b["status"], "•")
        zeilen = [
            f"📌 {b['unternehmen']} – {b['position'] or '?'}",
            f"   {symbol} {b['status']}, beworben am {datum:%d.%m.%Y} ({weg})",
        ]
        return "\n".join(zeilen + notiz_zeilen(b))

    def bearbeite(self, b: Dict) -> None:
        while True:
            self.dialog.zeige(self._steckbrief(b))
            wahl = waehle(
                self.dialog,
                "\nWas eintragen? [einladung] / [absage] / [zurueckgezogen] / "
                "[offen] wieder auf „wartet“ / [notiz] / [fertig]: ",
                AKTIONEN,
            )
            if wahl in (None, "fertig"):
                return
            if wahl in ("einladung", "absage"):
                self.db.add_rueckmeldung(b["id"], wahl)
                frage = (
                    "🗓️ Termin/Details? (leer = keine): "
                    if wahl == "einladung"
                    else "Grund, falls bekannt (leer = keiner): "
                )
                details = self.dialog.frage(frage)
                if details:
                    self.db.notiz_hinzufuegen(
                        b["id"], f"{wahl.capitalize()}: {details}"
                    )
            elif wahl == "zurueckgezogen":
                self.db.update_status(b["id"], "zurueckgezogen")
            elif wahl == "offen":
                self.db.update_status(b["id"], "gesendet")
            elif wahl == "notiz":
                text = self.dialog.frage("📝 Notiz: ")
                if text:
                    self.db.notiz_hinzufuegen(b["id"], text)
            b = self.db.get_bewerbung(b["id"])
            self.dialog.zeige("✅ Gespeichert.")
