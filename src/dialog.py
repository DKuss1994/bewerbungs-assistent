"""Wie der Agent mit dir spricht: im Terminal – später auch per Chat-Bot.

Der Ablauf (main.py, kompetenz_frage.py) fragt nur über einen Dialog,
nie direkt per input()/print(). Ein Chat-Bot muss dieselben drei Methoden
anbieten, dann läuft die ganze Bewerbung auch über ihn."""

import re
import subprocess
from pathlib import Path
from typing import List, Optional

from src.stellen_info import EMAIL


class Dialog:
    def zeige(self, text: str) -> None:
        """Meldung an dich."""
        raise NotImplementedError

    def frage(self, text: str, optionen: Optional[List[str]] = None) -> Optional[str]:
        """Frage an dich. "" = übernehmen/überspringen, None = Abbruch.
        optionen: erlaubte Antworten (ein Bot kann daraus Knöpfe machen)."""
        raise NotImplementedError

    def zeige_dateien(self, pfade: List[Path]) -> None:
        """PDFs (und Ordner) zum Ansehen öffnen bzw. schicken."""
        raise NotImplementedError

    def frage_datei(self, text: str) -> Optional[Path]:
        """Bittet um eine Datei (PDF, Foto …). None = keine/Abbruch.
        Standard: Pfad eintippen – ein Chat-Bot nimmt stattdessen Anhänge an."""
        antwort = self.frage(f"{text}\nPfad zur Datei (leer = abbrechen): ")
        if not antwort:
            return None
        pfad = Path(antwort.strip().strip("'\"")).expanduser()
        if pfad.is_file():
            return pfad
        self.zeige(f"❌ Datei nicht gefunden: {pfad}")
        return None


class TerminalDialog(Dialog):
    def zeige(self, text: str) -> None:
        print(text)

    def frage(self, text: str, optionen: Optional[List[str]] = None) -> Optional[str]:
        try:
            return input(text).strip()
        except EOFError:
            return None

    def zeige_dateien(self, pfade: List[Path]) -> None:
        for pfad in pfade:
            subprocess.Popen(
                ["xdg-open", str(pfad)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )


def waehle(dialog: Dialog, text: str, optionen: List[str]) -> Optional[str]:
    """Menü-Frage: Antwort muss eine der Optionen sein (Anfang reicht, z.B.
    „pro“ für „projekte“ oder „3“). Rückgabe: Option, None = zurück/Abbruch."""
    while True:
        antwort = dialog.frage(text, optionen=optionen)
        if not antwort:
            return None
        antwort = antwort.strip().lower()
        if antwort in optionen:
            return antwort
        passend = [o for o in optionen if o.startswith(antwort)]
        if len(passend) == 1:
            return passend[0]
        dialog.zeige(f"❓ Bitte eins davon: {', '.join(optionen)}")


def frage_email(dialog: Dialog, frage: str) -> Optional[str]:
    """Fragt so lange, bis eine gültige Adresse kommt – Tippfehler fallen
    so vor dem Versand auf. "" = keine Adresse, None = Abbruch."""
    while True:
        antwort = dialog.frage(frage)
        if not antwort:
            return antwort
        if re.fullmatch(EMAIL, antwort.strip()):
            return antwort.strip()
        dialog.zeige(
            f"❌ „{antwort}“ ist keine gültige E-Mail-Adresse – bitte nochmal."
        )
