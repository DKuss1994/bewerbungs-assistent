"""Telegram-Bot: Stellenanzeige schicken → Unterlagen bekommen → „ja“ zum Senden.

Start:  python -m src.telegram_bot
Autostart mit dem Rechner:  python -m src.telegram_bot --dienst
Braucht in .env: TELEGRAM_TOKEN (von @BotFather) und TELEGRAM_CHAT_ID
(ohne Chat-ID nennt dir der Bot sie bei der ersten Nachricht).

Läuft lokal: der Bot holt sich neue Nachrichten selbst ab (Long Polling),
kein Server und keine offenen Ports nötig. Er reagiert nur auf deinen Chat
und sendet nie ohne dein ausdrückliches „ja“.

Nebenbei prüft er regelmäßig das Postfach (POSTFACH_PRUEFEN=taeglich,
woechentlich oder aus), meldet Einladungen/Absagen, fragt, ob er bei
Firmen ohne Antwort nachfassen soll, erinnert mit Spickzettel ans Anrufen
und schickt einmal pro Woche eine Übersicht aller laufenden Bewerbungen.
Ist data/kriterien.json eingerichtet, sucht er außerdem täglich neue Stellen
und schlägt dir die passenden zum Bewerben vor."""

import io
import os
import queue
import re
import sqlite3
import sys
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

import requests

from src.analytics import Analytics
from src.anlagen import Anlagen
from src.anrufen import Anrufen
from src.config import PROJEKT_DIR, AppConfig
from src.cooldown import CooldownManager
from src.database import BewerbungsDB
from src.dialog import Dialog
from src.eintraege import Eintraege
from src.imap_reader import ImapReader
from src.initiativ import Initiativ
from src.kompetenz_pflege import KompetenzPflege
from src.kompetenzen import KompetenzenDB
from src.lebenslauf_pflege import LebenslaufPflege
from src.lernempfehlung import Lernempfehlung
from src.main import BewerbungsAgent, erstelle_llm_client, frage_stellendaten
from src.nachfassen import Nachfassen
from src.sicherung import sichere_datenbank
from src.stellen_link import URL, lade_anzeige
from src.such_pflege import SuchPflege
from src.uebersicht import alle_bewerbungen, schliesse_ohne_antwort, uebersicht
from src.vorschlaege import Vorschlaege

MAX_NACHRICHT = 4000  # Telegram erlaubt 4096 Zeichen
ANTWORT_TIMEOUT = 6 * 3600  # so lange wartet eine Rückfrage, dann Abbruch
ABBRECHEN = "/abbrechen"
LEER = "\x00leer"  # Knopf „übernehmen“ – Telegram kann keine leeren Nachrichten
DATEI = "\x00datei:"  # Antwort = Pfad einer hochgeladenen Datei
KNOEPFE_PRO_ZEILE = 4
INTERVALLE = {"taeglich": 1, "woechentlich": 7}  # Tage zwischen Postfach-Prüfungen
LETZTE_PRUEFUNG = "postfach_geprueft"  # Schlüssel in der Tabelle "zustand"
LETZTE_UEBERSICHT = "uebersicht_gesendet"
LETZTE_SUCHE = "stellen_gesucht"
LETZTE_LERNEMPFEHLUNG = "lernempfehlung_gesendet"
LERNEMPFEHLUNG_TAGE = 30
UEBERSICHT_TAGE = 7
BEFEHLE = {
    "stellen": "Neue Stellen suchen und vorschlagen",
    "initiativ": "Initiativbewerbungen an IT-Firmen in der Nähe",
    "suche": "Suchbegriffe ansehen und erweitern",
    "offen": "Übersicht: was läuft, was ist fällig",
    "alle": "Alle Bewerbungen auf einen Blick",
    "eintrag": "Selbst eintragen: Bewerbung, Status, Notiz",
    "lebenslauf": "Lebenslauf bearbeiten",
    "anlagen": "Zeugnisse & Zertifikate verwalten",
    "kompetenzen": "Kompetenzen ansehen und ändern",
    "lernen": "Lernempfehlung: was bringt die meisten Chancen?",
    "postfach": "Postfach prüfen, nachfassen, Anrufe",
    "report": "Statistik und Gelerntes",
    "cooldown": "Re-Bewerbungen prüfen",
    "hilfe": "Was kann der Bot?",
}
KNOPF_TEXTE = {
    "j": "✅ Ja",
    "n": "❌ Nein",
    "o": "📄 PDFs zeigen",
    "m": "📧 Per E-Mail",
    "s": "⏰ Später",
    "e": "🎉 Einladung",
    "a": "📭 Absage",
    "w": "⏳ Wartet noch",
    "b": "✍️ Bewerben",
    "i": "🙈 Ignorieren",
    "x": "🛑 Schluss",
    LEER: "⏎ Übernehmen / leer",
    # Menüs (Lebenslauf, Anlagen, Einträge)
    "neu": "➕ Neu",
    "weg": "➖ Entfernen",
    "zurueck": "↩️ Zurück",
    "fertig": "✔️ Fertig",
    "skills": "🛠️ Skills",
    "projekte": "🧩 Projekte",
    "profiltext": "📄 Profiltext",
    "foto": "📷 Foto",
    "vorlage": "🧾 Vorlage",
    "vorschau": "👀 Vorschau",
    "aendern": "✏️ Ändern",
    "loeschen": "🗑️ Löschen",
    "untertitel": "🏷️ Untertitel",
    "profil": "📄 Profil",
    "senden": "📤 Schicken",
    "ersetzen": "📥 Ersetzen",
    "hinzufuegen": "➕ Anhängen",
    "seiten": "✂️ Seiten entfernen",
    "zeigen": "📄 Zeigen",
    "zeugnis": "📜 Zeugnis",
    "zertifikat": "🎓 Zertifikat",
    "einladung": "🎉 Einladung",
    "absage": "📭 Absage",
    "zurueckgezogen": "↩️ Zurückgezogen",
    "offen": "⏳ Wieder offen",
    "notiz": "📝 Notiz",
    "mail": "📧 Mail",
    "start": "📖 Fange ich an",
    "nicht": "🙈 Nicht für mich",
    "spaeter": "⏰ Später",
    "portal": "🌐 Portal/sonstiges",
    # Absage-Gründe (imap_reader.ABSAGE_GRUENDE)
    "fehlende_erfahrung": "🕰️ Zu wenig Erfahrung",
    "tech_stack": "🛠️ Technik fehlt",
    "nicht_qualifiziert": "📋 Profil passt nicht",
    "ueberqualifiziert": "🎓 Überqualifiziert",
    "gehalt": "💶 Gehalt",
    "team_fit": "👥 Team",
    "zu_viele_bewerber": "📚 Zu viele Bewerber",
    "sonstiges": "🤷 Kein Grund genannt",
}


WIEDERHOLEN_NACH = (2, 5)  # Sekunden Pause vor dem 2. und 3. Versuch


class TelegramAPI:
    def __init__(self, token: str):
        self.url = f"https://api.telegram.org/bot{token}"
        self.datei_url = f"https://api.telegram.org/file/bot{token}"

    def _post(self, url: str, **kwargs) -> requests.Response:
        """POST mit neuen Versuchen bei kurzen Netz-Aussetzern.

        Nur bei Verbindungsfehlern (Nachricht kam nicht an), nicht bei
        Lese-Timeouts – sonst käme eine Nachricht womöglich doppelt."""
        for warte in WIEDERHOLEN_NACH:
            try:
                return requests.post(url, **kwargs)
            except requests.ConnectionError:
                threading.Event().wait(warte)
        return requests.post(url, **kwargs)

    def rufe(self, methode: str, http_timeout: int = 30, **daten) -> dict:
        antwort = self._post(f"{self.url}/{methode}", json=daten, timeout=http_timeout)
        ergebnis = antwort.json()
        if not ergebnis.get("ok"):
            raise RuntimeError(f"Telegram-Fehler: {ergebnis.get('description')}")
        return ergebnis["result"]

    def sende_datei(self, chat_id: int, pfad: Path) -> None:
        inhalt = (
            pfad.read_bytes()
        )  # nicht als offene Datei: bei neuem Versuch wieder von vorn
        self._post(
            f"{self.url}/sendDocument",
            data={"chat_id": chat_id},
            files={"document": (pfad.name, inhalt)},
            timeout=120,
        ).raise_for_status()

    def lade_datei(self, file_id: str) -> bytes:
        info = self.rufe("getFile", file_id=file_id)
        antwort = requests.get(f"{self.datei_url}/{info['file_path']}", timeout=60)
        antwort.raise_for_status()
        return antwort.content


class TelegramDialog(Dialog):
    """Dialog über einen Telegram-Chat. Läuft im Bewerbungs-Thread; die
    Antworten legt die Hauptschleife in `antworten`."""

    def __init__(
        self, api: TelegramAPI, chat_id: int, timeout: float = ANTWORT_TIMEOUT
    ):
        self.api = api
        self.chat_id = chat_id
        self.timeout = timeout
        self.antworten: "queue.Queue[str]" = queue.Queue()
        self.wartet = False
        self.wartet_auf_datei = False
        self.frage_id: Optional[int] = None  # Nachricht der offenen Frage
        self.hat_gesprochen = False  # nur dann am Ende „Fertig“ melden

    def zeige(self, text: str) -> None:
        self.hat_gesprochen = True
        # Trennlinien aus dem Terminal sehen auf dem Handy nur unruhig aus
        text = "\n".join(z for z in text.splitlines() if not re.fullmatch(r"=+", z))
        text = text.strip()
        for i in range(0, len(text), MAX_NACHRICHT):
            self.api.rufe(
                "sendMessage", chat_id=self.chat_id, text=text[i : i + MAX_NACHRICHT]
            )

    def frage(self, text: str, optionen: Optional[List[str]] = None) -> Optional[str]:
        knoepfe = [
            {"text": KNOPF_TEXTE.get(o, o), "callback_data": o}
            for o in (optionen or [LEER])
        ]
        # viele Knöpfe in einer Zeile werden auf dem Handy unlesbar schmal
        breite = KNOEPFE_PRO_ZEILE if len(knoepfe) > KNOEPFE_PRO_ZEILE else len(knoepfe)
        tastatur = [knoepfe[i : i + breite] for i in range(0, len(knoepfe), breite)]
        self.hat_gesprochen = True
        gesendet = self.api.rufe(
            "sendMessage",
            chat_id=self.chat_id,
            text=text.strip(),
            reply_markup={"inline_keyboard": tastatur},
        )
        self.frage_id = gesendet.get("message_id")
        self.wartet = True
        try:
            antwort = self.antworten.get(timeout=self.timeout)
        except queue.Empty:
            self._beantwortet(text, "⌛ Keine Antwort")
            self.zeige("⌛ Keine Antwort – Bewerbung abgebrochen.")
            return None
        finally:
            self.wartet = False
        self._beantwortet(text, wahl_text(antwort))
        if antwort == ABBRECHEN:
            return None
        return "" if antwort == LEER else antwort.strip()

    def _beantwortet(self, frage: str, vermerk: str) -> None:
        """Knöpfe unter der Frage entfernen und die Wahl dazuschreiben – so sieht
        man, dass der Druck angekommen ist, und alte Knöpfe verwirren nicht."""
        if self.frage_id is None:
            return
        try:
            self.api.rufe(
                "editMessageText",
                chat_id=self.chat_id,
                message_id=self.frage_id,
                text=f"{frage.strip()}\n\n{vermerk}"[:MAX_NACHRICHT],
            )
        except (RuntimeError, requests.RequestException):
            pass  # nur Komfort – die Antwort selbst ist schon angekommen
        self.frage_id = None

    def frage_datei(self, text: str) -> Optional[Path]:
        """Wartet auf einen Anhang (Datei oder Foto); die Hauptschleife lädt ihn
        herunter und reicht den Pfad weiter. Tippen/„übernehmen“ = keine Datei."""
        self.wartet_auf_datei = True
        try:
            antwort = self.frage(
                f"{text}\n(Als Anhang schicken – oder ⏎ / {ABBRECHEN} für keine.)"
            )
        finally:
            self.wartet_auf_datei = False
        if antwort and antwort.startswith(DATEI):
            return Path(antwort[len(DATEI) :])
        if antwort:
            self.zeige("📎 Das war keine Datei – nichts geändert.")
        return None

    def zeige_dateien(self, pfade: List[Path]) -> None:
        for pfad in map(Path, pfade):
            if pfad.is_file():  # Ordner lassen sich nicht verschicken
                self.api.sende_datei(self.chat_id, pfad)


def wahl_text(antwort: str) -> str:
    """Wie die Antwort unter der Frage vermerkt wird."""
    if antwort == ABBRECHEN:
        return "🛑 Abgebrochen"
    if antwort.startswith(DATEI):
        return "📎 Datei erhalten"
    return f"👉 {KNOPF_TEXTE.get(antwort, antwort)}"


def text_aus_pdf(daten: bytes) -> str:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(daten)) as pdf:
        return "\n".join(seite.extract_text() or "" for seite in pdf.pages)


class BewerbungsBot:
    def __init__(
        self,
        config: AppConfig,
        api: TelegramAPI,
        chat_id: Optional[int],
        intervall_tage: Optional[int] = 1,
    ):
        """intervall_tage: wie oft das Postfach geprüft wird (None = nie)."""
        self.config = config
        self.api = api
        self.chat_id = chat_id
        self.intervall_tage = intervall_tage
        self.db = BewerbungsDB(config.db_path)
        self.dialog: Optional[TelegramDialog] = None
        self.thread: Optional[threading.Thread] = None

    # ---------- HAUPTSCHLEIFE ----------
    def starte(self) -> None:
        print("🤖 Bot läuft – schick ihm eine Stellenanzeige. Beenden mit Strg+C.")
        try:  # Befehle im Telegram-Menü („/“) anzeigen
            self.api.rufe(
                "setMyCommands",
                commands=[{"command": b, "description": t} for b, t in BEFEHLE.items()],
            )
        except (requests.RequestException, RuntimeError):
            pass
        offset = None
        while True:
            self.pruefe_wenn_faellig()
            try:
                # Telegram hält die Anfrage bis zu 50 s offen, bis etwas kommt
                updates = self.api.rufe(
                    "getUpdates", http_timeout=60, offset=offset, timeout=50
                )
            except (requests.RequestException, RuntimeError) as e:
                print(f"⚠️ Verbindung zu Telegram: {e} – neuer Versuch …")
                threading.Event().wait(10)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.verarbeite(update)
                except Exception:
                    traceback.print_exc()

    # ---------- EINGEHENDE NACHRICHTEN ----------
    def verarbeite(self, update: dict) -> None:
        if "callback_query" in update:
            self._knopf(update["callback_query"])
            return

        nachricht = update.get("message")
        if not nachricht:
            return
        chat_id = nachricht["chat"]["id"]
        if self.chat_id is None:
            self.api.rufe(
                "sendMessage",
                chat_id=chat_id,
                text=f"👋 Deine Chat-ID ist {chat_id}.\n"
                f"Trag in .env ein: TELEGRAM_CHAT_ID={chat_id}\n"
                "und starte den Bot neu.",
            )
            return
        if not self._erlaubt(chat_id):
            return  # fremde Chats ignorieren

        text = nachricht.get("text", "")
        anhang = "document" in nachricht or "photo" in nachricht
        if self._laeuft():
            if anhang:
                if self.dialog.wartet and self.dialog.wartet_auf_datei:
                    pfad = self._speichere_anhang(nachricht)
                    if pfad:
                        self._antwort(DATEI + str(pfad))
                else:
                    self._sende(
                        "📎 Gerade erwarte ich keine Datei – bitte erst die "
                        f"offene Frage beantworten (oder {ABBRECHEN})."
                    )
            elif self.dialog.wartet and len(text) >= 200:
                # keine Antwort, sondern wohl eine neue Anzeige – nicht verschlucken
                self._sende(
                    "❓ Bitte erst die offene Frage beantworten (oder "
                    f"{ABBRECHEN}), dann die Anzeige nochmal schicken."
                )
            elif text == ABBRECHEN:
                self._antwort(text)
            elif self.dialog.wartet and text.startswith("/"):
                # Befehle (auch vertippte) sind nie eine Antwort
                self._sende(
                    f"❓ {text.split()[0]} geht gerade nicht – erst die offene Frage "
                    f"beantworten oder mit {ABBRECHEN} abbrechen."
                )
            elif self.dialog.wartet:
                self._antwort(text)
            else:
                self._sende("⏳ Ich bin noch beschäftigt – einen Moment.")
            return

        if "photo" in nachricht:
            self._sende(
                "📷 Wofür ist das Foto? Für ein Zeugnis erst /anlagen, für dein "
                "Bewerbungsfoto erst /lebenslauf – dann nochmal schicken."
            )
            return
        if "document" in nachricht:
            text = self._lies_dokument(nachricht["document"])
            if text is None:
                return
        if text.startswith("/"):
            self._befehl(text[1:].split("@")[0].split()[0].lower() if text[1:] else "")
            return
        link = URL.search(text)
        if link and len(text) < 500:  # nur ein Link (evtl. mit "Schau mal: …")
            link = link.group()
            text = self._lies_link(link)
            if text is None:
                return
        else:
            link = None
        if len(text) < 200:
            self._sende(
                "Das ist zu kurz für eine Stellenanzeige – bitte den ganzen Text schicken."
            )
            return
        self._starte_bewerbung(text, link)

    def _knopf(self, knopf: dict) -> None:
        """Ein Knopf zählt nur für die gerade offene Frage – ein alter Knopf weiter
        oben im Chat würde sonst eine ganz andere Frage beantworten."""
        nachricht = knopf.get("message", {})
        aktiv = (
            self._erlaubt(nachricht.get("chat", {}).get("id"))
            and self._laeuft()
            and self.dialog.wartet
            and nachricht.get("message_id") == self.dialog.frage_id
        )
        hinweis = {} if aktiv else {"text": "⌛ Diese Frage ist schon erledigt."}
        self.api.rufe("answerCallbackQuery", callback_query_id=knopf["id"], **hinweis)
        if aktiv:
            self._antwort(knopf["data"])

    def _speichere_anhang(self, nachricht: dict) -> Optional[Path]:
        """Lädt Datei oder Foto in den Eingangsordner (data/preview/eingang)."""
        if "document" in nachricht:
            file_id = nachricht["document"]["file_id"]
            name = Path(nachricht["document"].get("file_name") or "datei").name
        else:  # Fotos kommen in mehreren Größen – die größte nehmen
            file_id = nachricht["photo"][-1]["file_id"]
            name = f"foto_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        try:
            daten = self.api.lade_datei(file_id)
        except (requests.RequestException, RuntimeError) as e:
            self._sende(f"❌ Datei kam nicht an ({e}) – bitte nochmal schicken.")
            return None
        ordner = self.config.preview_ordner / "eingang"
        ordner.mkdir(parents=True, exist_ok=True)
        pfad = ordner / name
        pfad.write_bytes(daten)
        return pfad

    def _lies_dokument(self, dokument: dict) -> Optional[str]:
        name = dokument.get("file_name", "").lower()
        if not name.endswith((".txt", ".pdf")):
            self._sende(
                "📎 Bitte die Anzeige als Text, .txt oder .pdf schicken. "
                "(Zeugnisse: /anlagen, Lebenslauf: /lebenslauf)"
            )
            return None
        daten = self.api.lade_datei(dokument["file_id"])
        return (
            text_aus_pdf(daten)
            if name.endswith(".pdf")
            else daten.decode("utf-8", "replace")
        )

    def _lies_link(self, url: str) -> Optional[str]:
        self._sende("🔗 Lade die Anzeige …")
        try:
            text = lade_anzeige(url)
        except requests.RequestException as e:
            self._sende(f"❌ Seite nicht erreichbar ({e}) – bitte den Text schicken.")
            return None
        if len(text) < 200:
            self._sende(
                "🔗 Auf der Seite steht kaum Text (lädt sie per JavaScript?) – "
                "bitte den Text der Anzeige kopieren und schicken."
            )
            return None
        return text

    def _befehl(self, befehl: str) -> None:
        if befehl == "offen":
            self._sende(uebersicht(self.config))
        elif befehl == "alle":
            self._sende(alle_bewerbungen(self.config))
        elif befehl == "report":
            self._sende(Analytics(self.config).bericht())
        elif befehl == "cooldown":
            self._sende(CooldownManager(self.config).bericht())
        elif befehl == "postfach":
            self._starte(self._postfach_routine, False)
        elif befehl == "stellen":
            self._starte(self._stellen_routine, False)
        elif befehl == "eintrag":
            self._starte(lambda d: Eintraege(self.config, d).menue())
        elif befehl == "lebenslauf":
            self._starte(lambda d: LebenslaufPflege(self.config, d).menue())
        elif befehl == "anlagen":
            self._starte(lambda d: Anlagen(self.config, d).menue())
        elif befehl == "kompetenzen":
            self._starte(
                lambda d: KompetenzPflege(KompetenzenDB(self.config.db_path), d).menue()
            )
        elif befehl == "lernen":
            self._starte(lambda d: Lernempfehlung(self.config, d).pruefe())
        elif befehl == "initiativ":
            self._starte(lambda d: Initiativ(self.config, d).pruefe())
        elif befehl == "suche":
            self._starte(lambda d: SuchPflege(self.config, d).menue())
        else:
            self._sende(
                "Schick mir eine Stellenanzeige: Text, Link oder .txt/.pdf – "
                "ich erstelle die Unterlagen und sende erst nach deinem ✅.\n\n"
                + "\n".join(f"/{b} – {t}" for b, t in BEFEHLE.items())
                + f"\n{ABBRECHEN} – laufende Bewerbung abbrechen"
            )

    # ---------- POSTFACH + NACHFASSEN ----------
    def pruefe_wenn_faellig(self) -> None:
        """Prüft das Postfach, wenn das Intervall seit der letzten Prüfung um ist,
        sonst einmal am Tag die Stellensuche. Die Zeitpunkte stehen in der DB –
        so zählen sie auch über Neustarts hinweg."""
        try:  # einmal am Tag – die Datenbank ist das Gedächtnis des Agenten
            gesichert = sichere_datenbank(
                self.config.db_path, self.config.sicherungen_ordner
            )
            if gesichert:
                print(f"💾 Datenbank gesichert: {gesichert.name}")
        except (OSError, sqlite3.Error) as e:
            print(f"⚠️ Datenbank-Sicherung fehlgeschlagen: {e}")
        if self.chat_id is None or self._laeuft():
            return
        if self.intervall_tage is not None and self._faellig(
            LETZTE_PRUEFUNG, self.intervall_tage
        ):
            self._starte(self._postfach_routine, True)
        elif self._faellig(LETZTE_SUCHE, 1):
            self._starte(self._stellen_routine, True)

    def _faellig(self, schluessel: str, tage: int) -> bool:
        letzte = self.db.lies_zustand(schluessel)
        return not letzte or datetime.now() - datetime.fromisoformat(
            letzte
        ) >= timedelta(days=tage)

    def _postfach_routine(self, dialog: TelegramDialog, automatisch: bool) -> None:
        self.db.setze_zustand(LETZTE_PRUEFUNG, datetime.now().isoformat())
        meldungen: List[str] = []
        ImapReader(
            self.config,
            erstelle_llm_client(self.config),
            meldungen.append,
            dialog=dialog,
        ).check_postfach()
        neu = [m for m in meldungen if not m.startswith("📭")]
        if neu or not automatisch:  # automatisch nur melden, wenn es Neues gibt
            dialog.zeige("📬 Postfach geprüft:\n" + "\n".join(meldungen))
        # erst nach dem Postfach: eine späte Antwort hat Vorrang
        abgeschlossen = schliesse_ohne_antwort(self.config)
        if abgeschlossen:
            dialog.zeige(abgeschlossen)
        Nachfassen(self.config, dialog).pruefe()
        Anrufen(self.config, dialog).pruefe()
        self._wochen_uebersicht(dialog, automatisch)
        self._lernempfehlung(dialog, automatisch)

    def _wochen_uebersicht(self, dialog: TelegramDialog, automatisch: bool) -> None:
        """Einmal pro Woche – und nur, wenn gerade etwas läuft."""
        laeuft = any(
            b["status"] in ("gesendet", "einladung")
            for b in self.db.get_all_bewerbungen()
        )
        letzte = self.db.lies_zustand(LETZTE_UEBERSICHT)
        if (
            automatisch
            and laeuft
            and (
                not letzte
                or datetime.now() - datetime.fromisoformat(letzte)
                >= timedelta(days=UEBERSICHT_TAGE)
            )
        ):
            self.db.setze_zustand(LETZTE_UEBERSICHT, datetime.now().isoformat())
            dialog.zeige(uebersicht(self.config))

    def _lernempfehlung(self, dialog: TelegramDialog, automatisch: bool) -> None:
        """Einmal im Monat – nur wenn es wirklich eine Empfehlung gibt."""
        if not automatisch or not self._faellig(
            LETZTE_LERNEMPFEHLUNG, LERNEMPFEHLUNG_TAGE
        ):
            return
        lernen = Lernempfehlung(self.config, dialog)
        if lernen.empfehlungen():
            self.db.setze_zustand(LETZTE_LERNEMPFEHLUNG, datetime.now().isoformat())
            lernen.pruefe()

    def _stellen_routine(self, dialog: TelegramDialog, automatisch: bool) -> None:
        self.db.setze_zustand(LETZTE_SUCHE, datetime.now().isoformat())
        Vorschlaege(self.config, dialog).pruefe(automatisch)

    # ---------- ARBEIT IM HINTERGRUND ----------
    def _starte(self, ziel, *args) -> None:
        """Startet eine Aufgabe mit eigenem Dialog; Antworten kommen über den Chat."""
        self.dialog = TelegramDialog(self.api, self.chat_id)
        self.thread = threading.Thread(
            target=self._sicher, args=(ziel, self.dialog, *args), daemon=True
        )
        self.thread.start()

    @staticmethod
    def _sicher(ziel, dialog: TelegramDialog, *args) -> None:
        try:
            ziel(dialog, *args)
        except Exception as e:
            traceback.print_exc()
            dialog.zeige(f"💥 Fehler: {e}")
            return
        if dialog.hat_gesprochen:  # stille Routinen bleiben still
            dialog.zeige(
                "🏁 Fertig – ich bin wieder frei für neue Anzeigen und Befehle."
            )

    def _starte_bewerbung(self, stellen_text: str, link: Optional[str] = None) -> None:
        self._starte(self._bewerbung, stellen_text, link)

    def _bewerbung(
        self, dialog: TelegramDialog, stellen_text: str, link: Optional[str] = None
    ) -> None:
        dialog.zeige("📥 Anzeige erhalten – ich lese sie …")
        agent = BewerbungsAgent(self.config, dialog=dialog)
        info = frage_stellendaten(agent.erkenne_stelle(stellen_text), dialog=dialog)
        if info:
            agent.bewerben(
                stellen_text, info.unternehmen, info.position, info.email, link=link
            )

    # ---------- HILFEN ----------
    def _laeuft(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _antwort(self, text: str) -> None:
        if self._laeuft():
            self.dialog.antworten.put(text)

    def _erlaubt(self, chat_id: int) -> bool:
        return self.chat_id is not None and chat_id == self.chat_id

    def _sende(self, text: str) -> None:
        TelegramDialog(self.api, self.chat_id).zeige(text)  # stückelt lange Texte


DIENST_NAME = "bewerbungs-bot"
DIENST = """[Unit]
Description=Bewerbungs-Agent Telegram-Bot
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory={ordner}
ExecStart={python} -m src.telegram_bot
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""


def installiere_dienst() -> Path:
    """Legt einen systemd-Benutzerdienst an, damit der Bot mit dem Rechner startet.
    Pfade kommen vom aktuellen Projekt und venv – passt auf jedem Rechner."""
    ziel = Path.home() / ".config" / "systemd" / "user" / f"{DIENST_NAME}.service"
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_text(
        DIENST.format(ordner=PROJEKT_DIR, python=sys.executable), encoding="utf-8"
    )
    return ziel


def main():
    if sys.argv[1:] == ["--dienst"]:
        pfad = installiere_dienst()
        print(f"✅ Dienst angelegt: {pfad}\n\nJetzt einschalten:")
        print("   systemctl --user daemon-reload")
        print(f"   systemctl --user enable --now {DIENST_NAME}")
        print("\nLog ansehen:  journalctl --user -u " + DIENST_NAME + " -f")
        print("Auch ohne Anmeldung laufen lassen:  loginctl enable-linger $USER")
        return
    token = os.getenv("TELEGRAM_TOKEN", "")  # .env lädt src.config beim Import
    if not token:
        print("❌ TELEGRAM_TOKEN fehlt in .env (Token bekommst du von @BotFather).")
        raise SystemExit(1)
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "")
    pruefen = os.getenv("POSTFACH_PRUEFEN", "taeglich").lower()
    if pruefen not in (*INTERVALLE, "aus"):
        print(f"❌ POSTFACH_PRUEFEN={pruefen} – erlaubt: taeglich, woechentlich, aus")
        raise SystemExit(1)
    BewerbungsBot(
        AppConfig(),
        TelegramAPI(token),
        int(chat_id) if chat_id else None,
        INTERVALLE.get(pruefen),
    ).starte()


if __name__ == "__main__":
    main()
