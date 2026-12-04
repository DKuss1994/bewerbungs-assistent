"""Kompetenzen aktuell halten – ohne dass man regelmäßig drüberschauen muss.

Die Kompetenz-DB lernt sonst nur einmal (beim ersten Auftauchen eines Skills).
Deshalb wird sie dort angepasst, wo man ohnehin gerade etwas tut:
- Skill im Lebenslauf ergänzt → Kompetenz „ja“ (`als_ja`)
- Zertifikat hochgeladen → kurze Frage, was es belegt (`frage_beleg`)
- „lernend“ älter als ein Monat und eine Stelle fordert den Skill → beim
  Bewerben kurz nachfragen (`veraltet` + KompetenzFrage.frage_veraltet)
Dazu `/kompetenzen` zum Ändern von Hand."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from src.dialog import Dialog, waehle
from src.kompetenz_frage import GUELTIGE_LEVEL
from src.kompetenzen import KompetenzenDB, finde_skills, skill_aus_eingabe

NACHFRAGEN_NACH_TAGE = 30  # so lange gilt „lernend“ als aktuell
MAX_KNOEPFE = 8


def als_ja(db: KompetenzenDB, texte: List[str], quelle: str) -> List[str]:
    """Merkt sich alle Skills aus den Texten als „ja“. Rückgabe: neu gesetzte."""
    neu = []
    for skill in finde_skills(" , ".join(texte)):
        if db.hat_kompetenz(skill) != "ja":
            db.add_kompetenz(skill, "ja", quelle=quelle)
            neu.append(skill)
    return neu


def veraltet(db: KompetenzenDB, skills: List[str]) -> List[str]:
    """Skills, die seit über einem Monat auf „lernend“ stehen."""
    grenze = datetime.now() - timedelta(days=NACHFRAGEN_NACH_TAGE)
    ergebnis = []
    for skill in skills:
        k = db.get_kompetenz(skill)
        if k and k["level"] == "lernend" and k["datum_erfasst"]:
            if datetime.fromisoformat(k["datum_erfasst"]) < grenze:
                ergebnis.append(skill)
    return ergebnis


def _pdf_text(pfad: Path) -> str:
    try:
        import pypdfium2 as pdfium

        dokument = pdfium.PdfDocument(pfad.read_bytes())
        try:
            return " ".join(
                dokument[i].get_textpage().get_text_range()
                for i in range(len(dokument))
            )
        finally:
            dokument.close()
    except Exception:  # Scan, kaputte Datei … – dann eben ohne Vorschlag
        return ""


def frage_beleg(db: KompetenzenDB, dialog: Dialog, pdf: Path) -> List[str]:
    """Nach dem Hochladen eines Zertifikats: welche Kompetenz belegt es?
    Knöpfe: im Text erkannte Skills + die, die du gerade lernst."""
    erkannt = finde_skills(_pdf_text(pdf)) if pdf.suffix.lower() == ".pdf" else []
    lernend = [
        k["skill_name"]
        for k in db.get_all_kompetenzen()
        if k["level"] in ("lernend", "teilweise")
    ]
    knoepfe = list(dict.fromkeys(erkannt + lernend))[:MAX_KNOEPFE]
    antwort = dialog.frage(
        "🎓 Belegt das eine Kompetenz? Antippen oder eintippen (mehrere mit "
        "Komma, leer = nein): ",
        optionen=knoepfe or None,
    )
    if not antwort:
        return []
    skills = skill_aus_eingabe(antwort)
    for skill in skills:
        db.add_kompetenz(skill, "ja", quelle=f"zertifikat:{pdf.name}")
    if skills:
        dialog.zeige(f"✅ Als Kompetenz gemerkt: {', '.join(skills)}")
    else:
        dialog.zeige(f"❓ „{antwort}“ kenne ich nicht als Kompetenz – nichts geändert.")
    return skills


class KompetenzPflege:
    def __init__(self, db: KompetenzenDB, dialog: Dialog):
        self.db = db
        self.dialog = dialog

    def menue(self) -> None:
        while True:
            self.dialog.zeige(self.db.uebersicht_text())
            antwort = self.dialog.frage(
                "\nWelche Kompetenz ändern oder neu eintragen? Name eintippen "
                "(mehrere mit Komma, leer = fertig): "
            )
            if not antwort:
                return
            skills = skill_aus_eingabe(antwort)
            if not skills:
                self.dialog.zeige(
                    f"❓ „{antwort}“ kenne ich nicht – der Agent sucht in Anzeigen "
                    "nur nach bekannten Kompetenzen (src/kompetenzen.py)."
                )
                continue
            level = self._frage_level(", ".join(skills))
            if level is None:
                continue
            for skill in skills:
                self.db.add_kompetenz(skill, level, quelle="selbstauskunft")
            self.dialog.zeige(f"✅ {', '.join(skills)} = {level}")

    def _frage_level(self, name: str) -> Optional[str]:
        return waehle(
            self.dialog, f"{name}: ja / teilweise / lernend / nein? ", GUELTIGE_LEVEL
        )
