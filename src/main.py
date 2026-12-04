#!/usr/bin/env python
"""Hauptprogramm des Bewerbungs-Agenten."""

import html
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from src.analytics import Analytics
from src.anlagen import Anlagen, sammle_anlagen
from src.anrufen import Anrufen
from src.config import AppConfig
from src.cooldown import CooldownManager
from src.cover_letter import CoverLetterGenerator
from src.database import BewerbungsDB, normalisiere_firma
from src.dialog import Dialog, TerminalDialog, frage_email
from src.eintraege import Eintraege
from src.email_handler import EmailHandler
from src.gap_check import GapCheck
from src.imap_reader import ImapReader
from src.kompetenz_frage import KompetenzFrage
from src.kompetenz_pflege import KompetenzPflege, veraltet
from src.kompetenzen import KompetenzenDB
from src.lebenslauf_pflege import LebenslaufPflege
from src.lernempfehlung import Lernempfehlung
from src.llm_client import LLMClient
from src.nachfassen import Nachfassen
from src.resume_builder import ResumeBuilder, skill_name
from src.stellen_info import (
    EMAIL,
    StellenInfo,
    erkenne_stelle,
    finde_ansprechpartner,
    finde_telefon,
)
from src.stellen_link import URL, lies_anzeige
from src.such_pflege import SuchPflege
from src.uebersicht import alle_bewerbungen, schliesse_ohne_antwort, uebersicht

NUTZUNG = """❌ Nutzung:
  python -m src.main <stelle.txt|link>  Bewerbung – Firma, Position, E-Mail werden erkannt (mit Vorschau + Bestätigung)
  python -m src.main <stelle.txt|link> <unternehmen> <position> <empfaenger>   dasselbe, alles von Hand
  python -m src.main postfach      Rückmeldungen (Absagen/Einladungen) einlesen und daraus lernen
  python -m src.main report        Statistik und Gelerntes anzeigen
  python -m src.main cooldown      Re-Bewerbungen prüfen
  python -m src.main nachfassen    bei Firmen ohne Antwort nachfragen (mit Vorschau + Bestätigung)
  python -m src.main anrufen       Anruf-Erinnerungen mit Spickzettel (nach Nachfass-Mail ohne Antwort)
  python -m src.main offen         Übersicht: was läuft, was ist fällig
  python -m src.main alle          Alle Bewerbungen auf einen Blick
  python -m src.main kompetenzen   Kompetenzen anzeigen und ändern
  python -m src.main initiativ     Initiativbewerbungen an IT-Firmen in der Nähe
  python -m src.main suche         Suchbegriffe der Stellensuche ansehen und erweitern
  python -m src.main lernen        Lernempfehlung: welche Lücken kosten dich am meisten Chancen
  python -m src.main stellen       Neue Stellen suchen und zum Bewerben vorschlagen (data/kriterien.json)
  python -m src.main eintrag       Eigener Eintrag: Bewerbung nachtragen, Status oder Notiz setzen
  python -m src.main lebenslauf    Lebenslauf bearbeiten: Skills, Projekte, Profiltext, Foto, Vorlage
  python -m src.main anlagen       Zeugnisse und Zertifikate: anhängen, Seiten entfernen, löschen

Beispiel: python -m src.main Stellenanzeigen/firma.txt"""


# DIN-A4-Brief: 2 cm Rand, 11 pt – ein Anschreiben soll auf eine Seite passen
ANSCHREIBEN_HTML = (
    "<style>@page {{ size: A4; margin: 20mm 22mm; }}</style>"
    "<pre style='font-family: sans-serif; font-size: 11pt; line-height: 1.35; "
    "white-space: pre-wrap; margin: 0;'>{text}</pre>"
)


def erstelle_llm_client(config: AppConfig) -> Optional[LLMClient]:
    """KI-Client, falls erreichbar – sonst None (dann greifen die Fallbacks)."""
    try:
        client = LLMClient.from_config(config)
    except ValueError as e:
        print(f"⚠️ {e} – arbeite ohne KI.")
        return None
    if not client.ist_verfuegbar():
        print("⚠️ KI nicht erreichbar (läuft 'ollama serve'?) – arbeite ohne KI.")
        return None
    return client


# Mailtext für Initiativbewerbungen, falls profil.json keinen eigenen hat
EMAIL_INITIATIV = {
    "betreff": "Initiativbewerbung – {position} - {name}",
    "text": "Sehr geehrte Damen und Herren,\n\n"
    "hiermit bewerbe ich mich initiativ bei {unternehmen} für eine Tätigkeit "
    "im Bereich {position}.\n\nMeine Bewerbungsunterlagen finden Sie im "
    "Anhang.\n\nIch freue mich auf Ihre Rückmeldung.\n\n"
    "Mit freundlichen Grüßen\n{name}",
}

BESTAETIGUNGEN = {"j", "ja", "n", "nein", "ok", "x"}


def ist_versehen(antwort: str) -> bool:
    """Antwort, die kein Firmen- oder Stellenname sein kann: ein Befehl, ein
    einzelnes Zeichen oder eine Bestätigung wie „j“."""
    a = antwort.strip()
    return a.startswith("/") or len(a) < 2 or a.lower() in BESTAETIGUNGEN


def pruefe_unterlagen(
    stellen_text: str, unternehmen: str, position: str, anschreiben: str, art: str
) -> List[str]:
    """Warnungen für die Vorschau: was so wohl nicht rausgehen sollte."""
    warnungen = []
    for label, wert in (("Firma", unternehmen), ("Position", position)):
        if ist_versehen(wert):
            warnungen.append(f"{label} „{wert}“ sieht nach einem Versehen aus")
    if art == "stelle":
        text = stellen_text.lower()
        firma = [w for w in normalisiere_firma(unternehmen).split() if len(w) >= 3]
        if firma and not any(w in text for w in firma):
            warnungen.append(f"„{unternehmen}“ kommt in der Anzeige nicht vor")
        woerter = [w for w in re.findall(r"\w{4,}", position.lower())]
        if woerter and not any(w in text for w in woerter):
            warnungen.append(f"„{position}“ kommt in der Anzeige nicht vor")
    rest = re.findall(r"\{\w+\}", anschreiben)
    if rest:
        warnungen.append(f"Platzhalter im Anschreiben nicht gefüllt: {', '.join(rest)}")
    return warnungen


def frage_stellendaten(
    info: StellenInfo, mit_email: bool = True, dialog: Optional[Dialog] = None
) -> Optional[StellenInfo]:
    """Zeigt die erkannten Daten; leere Antwort übernimmt, Eingabe überschreibt.
    Leere E-Mail = Bewerbung über ein Portal. None, wenn Firma/Position fehlen."""
    dialog = dialog or TerminalDialog()
    dialog.zeige("\n🔎 Aus der Anzeige erkannt (Enter = übernehmen):")
    werte = {}
    for attr, label in [("unternehmen", "Firma"), ("position", "Position")]:
        vorschlag = getattr(info, attr) or ""
        while True:
            antwort = dialog.frage(
                f"   {label} [{vorschlag}]: " if vorschlag else f"   {label} ❓: "
            )
            if antwort is None:
                return None
            if not antwort or not ist_versehen(antwort):
                break
            # landet sonst wörtlich im Anschreiben („Bewerbung als x bei j“)
            dialog.zeige(
                f"❓ „{antwort.strip()}“ als {label}? Das sieht nach einem Versehen "
                "aus – bitte den Namen eintippen"
                + (" oder ⏎ für den Vorschlag." if vorschlag else ".")
            )
        werte[attr] = antwort or vorschlag
        if not werte[attr]:
            dialog.zeige(f"❌ {label} fehlt – Abbruch.")
            return None

    if mit_email:
        if info.email:
            frage = f"   E-Mail [{info.email}]: "
        else:
            frage = "   E-Mail ❓ – Adresse eintippen (leer = Bewerbung über Portal): "
        antwort = frage_email(dialog, frage)
        if antwort is None:
            return None
        werte["email"] = antwort or info.email or None
    return StellenInfo(**{**vars(info), **werte})


def ordnername(unternehmen: str) -> str:
    """Firmenname als Ordner-/Dateiname: ohne Leerzeichen und Sonderzeichen,
    damit man im Terminal ohne Anführungszeichen hineinkommt ("ANG GmbH" → "ANG_GmbH").
    """
    return re.sub(r"[^\w.\-]+", "_", unternehmen).strip("_")


def bewerbungsordner(
    basis: Path, unternehmen: str, position: str, stellen_text: str
) -> Path:
    """Ordner für eine Bewerbung. Gibt es den Firmenordner schon mit einer
    anderen Anzeige (zweite Bewerbung bei derselben Firma), bekommt die neue
    einen eigenen Ordner mit der Position im Namen – sonst würde sie die
    Unterlagen der ersten überschreiben."""
    kandidaten = [
        ordnername(unternehmen),
        f"{ordnername(unternehmen)}_{ordnername(position)[:60]}",
    ]
    kandidaten += [f"{kandidaten[1]}_{i}" for i in range(2, 100)]
    for name in kandidaten:
        ordner = basis / name
        anzeige = ordner / "Stellenanzeige.txt"
        if not ordner.exists() or not any(ordner.iterdir()):
            return ordner
        if anzeige.is_file() and anzeige.read_text(encoding="utf-8") == stellen_text:
            return ordner  # dieselbe Bewerbung nochmal (z.B. nach Abbruch)
    raise RuntimeError(f"Kein freier Ordner für {unternehmen} in {basis}")


class BewerbungsAgent:
    """Orchestriert den gesamten Bewerbungsprozess.

    Alle Fragen und Meldungen laufen über `dialog` (Terminal oder Chat-Bot)."""

    def __init__(
        self, config: Optional[AppConfig] = None, dialog: Optional[Dialog] = None
    ):
        self.config = config or AppConfig()
        self.dialog = dialog or TerminalDialog()
        self.client = erstelle_llm_client(self.config)
        self.db = BewerbungsDB(self.config.db_path)
        self.kompetenzen = KompetenzenDB(self.config.db_path)
        self.resume_builder = ResumeBuilder(self.config)
        text_client = (
            LLMClient.from_config(self.config, text=True) if self.client else None
        )
        self.cover_letter = CoverLetterGenerator(self.config, text_client)
        self.email = EmailHandler()
        self.gap_check = GapCheck(self.kompetenzen)
        self.kompetenz_frage = KompetenzFrage(self.kompetenzen)
        self._profil_skills_eintragen()

    def _profil_skills_eintragen(self):
        """Skills aus profil.json gelten als bekannt (kein erneutes Nachfragen)."""
        text = " ".join(
            skill_name(e)
            for eintraege in self.config.profil["skills"].values()
            for e in eintraege
        )
        self.kompetenzen.extract_from_text(text, quelle="profil")

    def erkenne_stelle(self, stellen_text: str) -> StellenInfo:
        """Stellendaten erkennen (evtl. mit dem kleinen Modell) – danach schon das
        Textmodell vorladen, während die Daten bestätigt werden."""
        info = erkenne_stelle(stellen_text, self.client)
        self.cover_letter.vorladen()
        return info

    # ---------- UNTERLAGEN ----------
    def erstelle_unterlagen(
        self,
        stellen_text: str,
        unternehmen: str,
        position: str,
        ausgabe_ordner: Path,
        art: str = "stelle",
    ) -> Dict:
        """Erzeugt Lebenslauf + Anschreiben als PDF (ohne Versand, ohne DB)."""
        self.dialog.zeige("   📄 Passe Lebenslauf an...")
        resume = self.resume_builder.anpassen_fuer_stelle(stellen_text)

        self.dialog.zeige(
            "   📝 Erstelle Anschreiben (KI schreibt, dauert ca. 1 Minute)..."
            if self.cover_letter.client
            else "   📝 Erstelle Anschreiben..."
        )
        cover = self.cover_letter.generate(
            stellen_text,
            unternehmen,
            position,
            projekte=resume["projekte"],
            berufsrichtung=resume["berufsrichtung"],
            vorlage=art,
        )

        ausgabe_ordner.mkdir(parents=True, exist_ok=True)
        resume_path = ausgabe_ordner / f"Lebenslauf_{ordnername(unternehmen)}.pdf"
        cover_path = ausgabe_ordner / f"Anschreiben_{ordnername(unternehmen)}.pdf"
        pdfs = {
            resume_path: resume["html"],
            cover_path: ANSCHREIBEN_HTML.format(text=html.escape(cover["text"])),
        }
        for pfad, inhalt in pdfs.items():
            seiten = self.resume_builder.speichere_pdf(inhalt, pfad)
            if seiten > 1:
                self.dialog.zeige(
                    f"   ⚠️ {pfad.name} hat {seiten} Seiten statt 1 – "
                    "Inhalt passt nicht, bitte PDF prüfen!"
                )
        (ausgabe_ordner / "Anschreiben.txt").write_text(cover["text"], encoding="utf-8")

        return {
            "resume": resume,
            "cover": cover,
            "resume_path": resume_path,
            "cover_path": cover_path,
        }

    # ---------- BEWERBEN ----------
    def bewerben(
        self,
        stellen_text: str,
        unternehmen: str,
        position: str,
        empfaenger: Optional[str],
        link: Optional[str] = None,
        art: str = "stelle",
    ) -> Optional[int]:
        """Komplette Bewerbung: Prüfen → Unterlagen → Vorschau → Bestätigung → Senden.
        art="initiativ": eigene Anschreiben-Vorlage und eigener Mailtext.
        Ohne Empfänger: Bewerbung über ein Portal – alle Dateien kommen in einen
        Ordner zum Hochladen, gespeichert wird nach deiner Bestätigung.
        link: Adresse der Anzeige, landet für spätere Nachfragen in der DB."""
        portal = not empfaenger
        self.dialog.zeige(f"\n🚀 Bewerbung für {position} bei {unternehmen}")

        # 1. Duplikat-Prüfung
        if self.db.hat_doppelte_bewerbung(unternehmen, position, tage=30):
            self.dialog.zeige(
                f"⚠️ Du hast dich in den letzten 30 Tagen bereits auf {position} "
                f"bei {unternehmen} beworben – Abbruch."
            )
            return None
        frueher = self.db.letzte_bewerbung_bei(unternehmen)
        if frueher and not self._trotz_frueherer_bewerbung(frueher):
            self.dialog.zeige("⏸️ Abgebrochen.")
            return None

        # 2. Kompetenz-Check + Nachfragen (die DB lernt deine Skills dazu)
        self.cover_letter.vorladen()  # Textmodell lädt, während du antwortest
        gap = self.gap_check.finde_luecken(stellen_text)
        self.dialog.zeige(self.gap_check.gap_report(gap))
        alt = veraltet(self.kompetenzen, gap["teilweise"])
        if gap["unbekannt"]:
            self.kompetenz_frage.frage_nach(gap["unbekannt"], self.dialog)
        if alt:  # „lernend“ seit über einem Monat – vielleicht kannst du es schon
            self.kompetenz_frage.frage_veraltet(alt, self.dialog)
        if gap["unbekannt"] or alt:
            gap = self.gap_check.finde_luecken(stellen_text)  # mit deinen Antworten
        passung = self.gap_check.passung(gap)

        # 3. Unterlagen erstellen
        ordner = bewerbungsordner(
            self.config.bewerbungen_ordner, unternehmen, position, stellen_text
        )
        unterlagen = self.erstelle_unterlagen(
            stellen_text, unternehmen, position, ordner, art
        )
        # Die Anzeige verschwindet oft aus dem Netz – für Gespräch und Anruf aufheben
        (ordner / "Stellenanzeige.txt").write_text(stellen_text, encoding="utf-8")
        kontakt = {
            "ansprechpartner": finde_ansprechpartner(stellen_text) or "",
            "telefon": finde_telefon(stellen_text) or "",
        }

        # 4. Vorschau + Bestätigung
        profil = self.config.profil
        platzhalter = {
            "position": position,
            "unternehmen": unternehmen,
            "name": profil["name"],
        }
        mail = profil["email"]
        if art == "initiativ":
            mail = profil.get("email_initiativ") or EMAIL_INITIATIV
        betreff = mail["betreff"].format(**platzhalter)
        email_text = mail["text"].format(**platzhalter)
        anlagen = sammle_anlagen(self.config)
        if portal:
            # Alles in einen Ordner – so lädt man es im Portal in einem Rutsch hoch
            anlagen = [Path(shutil.copy2(a, ordner / a.name)) for a in anlagen]
        anhaenge = [unterlagen["resume_path"], unterlagen["cover_path"], *anlagen]

        warnungen = pruefe_unterlagen(
            stellen_text, unternehmen, position, unterlagen["cover"]["text"], art
        )
        self._zeige_vorschau(
            unterlagen, empfaenger, betreff, anhaenge, ordner, passung, kontakt
        )
        if warnungen:
            self.dialog.zeige(
                "⚠️ Bitte prüfen, bevor es rausgeht:\n"
                + "\n".join(f"   • {w}" for w in warnungen)
            )
        while (antwort := self._bestaetigt(unterlagen, ordner, portal)) == "m":
            # Portal → doch per E-Mail: Adresse nachtragen, neue Vorschau
            neu = frage_email(
                self.dialog, "\n📧 An welche E-Mail-Adresse? (leer = zurück): "
            )
            if neu is None:
                antwort = "n"
                break
            if neu:
                empfaenger, portal = neu, False
                self._zeige_vorschau(
                    unterlagen, empfaenger, betreff, anhaenge, ordner, passung, kontakt
                )
        if antwort != "j":
            self.dialog.zeige(f"\n⏸️ Nicht gespeichert. Unterlagen liegen in: {ordner}")
            return None

        # 5. Senden – nur bei Erfolg in die Datenbank
        if not portal and not self.email.send_application(
            empfaenger, betreff, email_text, anhaenge
        ):
            self.dialog.zeige(
                f"❌ Versand fehlgeschlagen. Unterlagen liegen in: {ordner}"
            )
            return None

        bewerbung_id = self.db.insert_bewerbung(
            unternehmen=unternehmen,
            position=position,
            tech_stack=", ".join(gap["gefordert"]) or "Unbekannt",
            agent_score=passung,
            berufsrichtung=unterlagen["resume"]["berufsrichtung"],
            projekte=[p["id"] for p in unterlagen["resume"]["projekte"]],
            skills_gefordert=gap["gefordert"],
            empfaenger=empfaenger or "",
            kanal="portal" if portal else "email",
            previous_id=frueher["id"] if frueher else None,
            link=link or "",
            art=art,
            **kontakt,
        )
        self.dialog.zeige(f"✅ Bewerbung gespeichert (ID: {bewerbung_id})")
        return bewerbung_id

    def _trotz_frueherer_bewerbung(self, frueher: Dict) -> bool:
        """Zeigt die letzte Bewerbung bei derselben Firma. Läuft nach einer
        Absage noch der Cooldown, wird nachgefragt. False = abbrechen."""
        datum = datetime.fromisoformat(frueher["datum_gesendet"]).strftime("%d.%m.%Y")
        hinweis = (
            f"ℹ️ Bei {frueher['unternehmen']} hast du dich am {datum} schon "
            f"beworben ({frueher['position']}, Status: {frueher['status']})."
        )
        bis = frueher["cooldown_until"] or ""
        if frueher["status"] != "absage" or bis <= datetime.now().isoformat():
            self.dialog.zeige(hinweis)
            return True
        antwort = self.dialog.frage(
            f"{hinweis}\n⚠️ Nach der Absage läuft der Cooldown noch bis "
            f"{datetime.fromisoformat(bis).strftime('%d.%m.%Y')} – so bald "
            "wirkt eine neue Bewerbung oft ungeduldig.\n"
            "Trotzdem bewerben? [j]a / [n]ein: ",
            optionen=["j", "n"],
        )
        return (antwort or "").lower() in ("j", "ja")

    def _zeige_vorschau(
        self,
        unterlagen: Dict,
        empfaenger,
        betreff,
        anhaenge,
        ordner,
        passung: int,
        kontakt: Dict,
    ):
        resume = unterlagen["resume"]
        zeilen = [
            "",
            "=" * 60,
            "👀 VORSCHAU",
            "=" * 60,
            f"🎯 Berufsrichtung: {resume['berufsrichtung']}",
            f"🧩 Projekte: {', '.join(p['name'] for p in resume['projekte'])}",
            f"📊 Passung: {passung} % der geforderten Skills",
        ]
        if empfaenger:
            zeilen += [f"📧 An: {empfaenger}", f"   Betreff: {betreff}"]
        else:
            zeilen.append(
                f"📮 Bewerbung über Portal – alle Dateien liegen in:\n   {ordner}"
            )
        if any(kontakt.values()):
            zeilen.append(
                "☎️ Kontakt für Nachfragen: "
                + " · ".join(w for w in kontakt.values() if w)
            )
        groesse = sum(Path(a).stat().st_size for a in anhaenge) / 1_000_000
        zeilen.append(f"📎 Anhänge ({len(anhaenge)}, {groesse:.1f} MB):")
        zeilen += [f"   • {Path(a).name}" for a in anhaenge]
        kopf = next(
            (z.strip() for z in unterlagen["cover"]["text"].splitlines() if z.strip()),
            "",
        )
        zeilen.append(f"\n📝 Anschreiben beginnt mit: „{kopf}“")
        zeilen.append("📝 Anschreiben (Auszug Projekte):")
        zeilen += [
            f"   {absatz}"
            for absatz in unterlagen["cover"]["text"].split("\n\n")
            if any(p["name"] in absatz for p in resume["projekte"])
        ]
        self.dialog.zeige("\n".join(zeilen))

    def _bestaetigt(self, unterlagen: Dict, ordner: Path, portal: bool) -> str:
        """ "j" = senden/abgeschickt, "n" = nicht speichern, "m" = E-Mail nachtragen."""
        if portal:
            frage = (
                "\n📮 Im Portal abgeschickt? [j]a / [n]ein / [o] Ordner + PDFs öffnen"
                " / [m] doch per E-Mail senden: "
            )
            optionen = ["j", "n", "o", "m"]
        else:
            frage = "\n📬 Jetzt senden? [j]a / [n]ein / [o] PDFs öffnen: "
            optionen = ["j", "n", "o"]
        while True:
            antwort = self.dialog.frage(frage, optionen=optionen)
            if antwort is None:
                return "n"
            antwort = antwort.lower()
            if antwort in ("j", "ja"):
                return "j"
            if antwort in ("n", "nein", ""):
                return "n"
            if antwort == "m" and portal:
                return "m"
            if antwort == "o":
                zu_oeffnen = [unterlagen["resume_path"], unterlagen["cover_path"]]
                if portal:
                    zu_oeffnen.append(ordner)
                self.dialog.zeige_dateien(zu_oeffnen)


def main():
    """CLI-Einstiegspunkt."""
    args = sys.argv[1:]
    config = AppConfig()
    if args in (["nachfassen"], ["anrufen"], ["offen"]):
        abgeschlossen = schliesse_ohne_antwort(config)
        if abgeschlossen:
            print(abgeschlossen + "\n")

    if len(args) == 1 and args[0] == "postfach":
        ImapReader(
            config, erstelle_llm_client(config), dialog=TerminalDialog()
        ).check_postfach()
    elif len(args) == 1 and args[0] == "report":
        Analytics(config).print_report()
    elif len(args) == 1 and args[0] == "cooldown":
        CooldownManager(config).check_rebewerbung()
    elif len(args) == 1 and args[0] == "nachfassen":
        Nachfassen(config, TerminalDialog()).pruefe()
    elif len(args) == 1 and args[0] == "anrufen":
        Anrufen(config, TerminalDialog()).pruefe()
    elif len(args) == 1 and args[0] == "offen":
        print(uebersicht(config))
    elif len(args) == 1 and args[0] == "alle":
        print(alle_bewerbungen(config))
    elif len(args) == 1 and args[0] == "kompetenzen":
        KompetenzPflege(KompetenzenDB(config.db_path), TerminalDialog()).menue()
    elif len(args) == 1 and args[0] == "lernen":
        Lernempfehlung(config, TerminalDialog()).pruefe()
    elif len(args) == 1 and args[0] == "stellen":
        from src.vorschlaege import Vorschlaege  # importiert selbst src.main

        Vorschlaege(config, TerminalDialog()).pruefe(automatisch=False)
    elif len(args) == 1 and args[0] == "eintrag":
        Eintraege(config, TerminalDialog()).menue()
    elif len(args) == 1 and args[0] == "lebenslauf":
        LebenslaufPflege(config, TerminalDialog()).menue()
    elif len(args) == 1 and args[0] == "anlagen":
        Anlagen(config, TerminalDialog()).menue()
    elif len(args) == 1 and args[0] == "initiativ":
        from src.initiativ import Initiativ

        Initiativ(config, TerminalDialog()).pruefe()
    elif len(args) == 1 and args[0] == "suche":
        SuchPflege(config, TerminalDialog()).menue()
    elif len(args) == 1 and (Path(args[0]).is_file() or URL.fullmatch(args[0])):
        stellen_text = lies_anzeige(args[0])
        agent = BewerbungsAgent(config)
        info = frage_stellendaten(agent.erkenne_stelle(stellen_text))
        if info:
            agent.bewerben(
                stellen_text,
                info.unternehmen,
                info.position,
                info.email,
                link=args[0] if URL.fullmatch(args[0]) else None,
            )
    elif len(args) == 4:
        stelle_file, unternehmen, position, empfaenger = args
        stellen_text = lies_anzeige(stelle_file)
        BewerbungsAgent(config).bewerben(
            stellen_text,
            unternehmen,
            position,
            empfaenger,
            link=stelle_file if URL.fullmatch(stelle_file) else None,
        )
    else:
        print(NUTZUNG)
        sys.exit(1)


if __name__ == "__main__":
    main()
