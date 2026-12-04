"""Initiativbewerbungen: Firmen in der Nähe, die IT-Leute brauchen könnten.

Zwei Quellen: Firmen, die in den letzten Monaten IT-Stellen in der Jobbörse
hatten (aus der Tabelle `stellen`, ohne Netz), und IT-Firmen aus
OpenStreetMap. Jede Firma landet einmal in der Tabelle `firmen` (Status
vorgeschlagen / ignoriert / abgebrochen / beworben). „Bewerben“ läuft über
den normalen Ablauf mit Vorschau und Bestätigung, aber mit eigener
Anschreiben-Vorlage („initiativ“ in profil.json) und eigenem Mailtext."""

import re
import sqlite3
from datetime import datetime, timedelta
from html import unescape
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin

import requests

from src.config import AppConfig
from src.database import BewerbungsDB, normalisiere_firma, verbinde
from src.dialog import Dialog
from src.firmen_osm import Firma, OsmFirmen
from src.kompetenzen import kommt_vor
from src.kriterien import DATEI, Kriterien
from src.stellen_info import EMAIL, StellenInfo, finde_email
from src.stellen_link import KOPFZEILEN

STELLEN_TAGE = 180  # so lange zählt eine ausgeschriebene IT-Stelle als Hinweis
SPERRE_TAGE = 180  # nach einer Bewerbung dort keine Initiativbewerbung
# Titel, an denen man eine IT-Stelle erkennt (kurze Wörter nur als ganzes Wort)
IT_WOERTER = [
    "it",
    "edv",
    "admin",
    "support",
    "system",
    "netzwerk",
    "informatik",
    "software",
    "entwickl",
    "helpdesk",
    "service desk",
    "linux",
    "windows",
    "cloud",
    "server",
]
# Unterseiten, auf denen meist die Bewerbungs- oder Kontaktadresse steht
UNTERSEITEN = re.compile(
    r"karriere|jobs?\b|career|stellen|kontakt|contact|impressum", re.I
)
MAX_UNTERSEITEN = 3
KEINE_ADRESSE = re.compile(
    r"\.(png|jpe?g|gif|svg|webp)$|example\.|sentry|wixpress", re.I
)


def ist_it_stelle(titel: str) -> bool:
    t = titel.lower()
    return any(kommt_vor(w, t) for w in IT_WOERTER)


# ---------- E-MAIL VON DER WEBSEITE ----------
def _adressen(html: str) -> str:
    """E-Mail-Adressen einer Seite als Text – auch „name (at) firma.de“."""
    text = unescape(html)
    text = re.sub(r"\s*[\(\[\{]\s*(?:at|ät)\s*[\)\]\}]\s*", "@", text, flags=re.I)
    text = re.sub(r"\s*[\(\[\{]\s*(?:dot|punkt)\s*[\)\]\}]\s*", ".", text, flags=re.I)
    return " ".join(a for a in re.findall(EMAIL, text) if not KEINE_ADRESSE.search(a))


def finde_bewerbungsadresse(
    webseite: str, lade: Optional[Callable[[str], str]] = None
) -> Optional[str]:
    """Sucht auf Startseite, Karriere-, Kontakt- und Impressumsseite nach einer
    Adresse; bewerbung@/karriere@/jobs@ werden bevorzugt. None = nichts gefunden."""
    lade = lade or _lade_seite
    try:
        start = lade(webseite)
    except requests.RequestException:
        return None
    links = re.findall(r'href=["\']([^"\'#]+)["\']', start)
    unterseiten = []
    for link in links:
        if UNTERSEITEN.search(link) and not link.startswith("mailto:"):
            url = urljoin(webseite, link)
            if url not in unterseiten:
                unterseiten.append(url)
    texte = [_adressen(start)]
    for url in unterseiten[:MAX_UNTERSEITEN]:
        try:
            texte.append(_adressen(lade(url)))
        except requests.RequestException:
            continue
    return finde_email(" ".join(texte))


def _lade_seite(url: str) -> str:
    antwort = requests.get(url, headers=KOPFZEILEN, timeout=15)
    antwort.raise_for_status()
    return antwort.text


# ---------- DATENBANK ----------
class FirmenDB:
    def __init__(self, db_path):
        self.db_path = db_path
        with verbinde(db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS firmen (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    schluessel TEXT NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    quelle TEXT NOT NULL,
                    ort TEXT,
                    km INTEGER,
                    webseite TEXT,
                    email TEXT,
                    hinweis TEXT,
                    status TEXT NOT NULL,
                    gefunden_am TEXT NOT NULL,
                    entschieden_am TEXT,
                    bewerbung_id INTEGER
                )
            """)
            conn.commit()

    def _alle(self, sql: str = "", parameter: tuple = ()) -> List[Dict]:
        with verbinde(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(f"SELECT * FROM firmen {sql}", parameter).fetchall()
            return [dict(r) for r in rows]

    def bekannt(self, name: str) -> bool:
        return bool(self._alle("WHERE schluessel = ?", (normalisiere_firma(name),)))

    def speichere(self, firma: Firma) -> None:
        with verbinde(self.db_path) as conn:
            conn.execute(
                """INSERT OR IGNORE INTO firmen (schluessel, name, quelle, ort, km,
                   webseite, email, hinweis, status, gefunden_am)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'vorgeschlagen', ?)""",
                (
                    normalisiere_firma(firma.name),
                    firma.name,
                    firma.quelle,
                    firma.ort,
                    firma.km,
                    firma.webseite,
                    firma.email,
                    firma.hinweis,
                    datetime.now().isoformat(),
                ),
            )
            conn.commit()

    def vorschlaege(self, anzahl: int, km_nah: int = 15) -> List[Dict]:
        # Erst der Nahbereich (≤ km_nah), dann der Rest; darin jeweils:
        # Firmen mit ausgeschriebenen IT-Stellen, Software-Firmen (Support dort
        # ist der beste Einstieg in die Entwicklung), übrige IT-Firmen,
        # Computer-Läden – und Firmen ohne Webseite/E-Mail hinter die mit.
        return self._alle(
            "WHERE status = 'vorgeschlagen' "
            "ORDER BY km IS NULL, km > ?, quelle = 'osm', "
            "NOT (hinweis LIKE '%Software%' OR name LIKE '%software%'), "
            "hinweis LIKE '%Computer-Service%', "
            "COALESCE(webseite, '') = '' AND COALESCE(email, '') = '', "
            "km, id LIMIT ?",
            (km_nah, anzahl),
        )

    def setze(self, firma_id: int, **werte) -> None:
        werte.setdefault("entschieden_am", datetime.now().isoformat())
        spalten = ", ".join(f"{k} = ?" for k in werte)
        with verbinde(self.db_path) as conn:
            conn.execute(
                f"UPDATE firmen SET {spalten} WHERE id = ?", (*werte.values(), firma_id)
            )
            conn.commit()


# ---------- ABLAUF ----------
class Initiativ:
    def __init__(
        self,
        config: AppConfig,
        dialog: Dialog,
        osm: Optional[OsmFirmen] = None,
        agent=None,
        lade: Optional[Callable[[str], str]] = None,
    ):
        self.config = config
        self.dialog = dialog
        self.osm = osm or OsmFirmen()
        self.agent = agent
        self.lade = lade
        self.db = FirmenDB(config.db_path)
        self.bewerbungen = BewerbungsDB(config.db_path)

    # ----- Firmen sammeln -----
    def aus_stellen(self, kriterien: Kriterien) -> List[Firma]:
        """Firmen im Umkreis, die zuletzt IT-Stellen ausgeschrieben haben."""
        grenze = (datetime.now() - timedelta(days=STELLEN_TAGE)).isoformat()
        with verbinde(self.config.db_path) as conn:
            conn.row_factory = sqlite3.Row
            try:
                stellen = conn.execute(
                    "SELECT firma, titel, ort, km, text FROM stellen "
                    "WHERE gefunden_am >= ? ORDER BY km",
                    (grenze,),
                ).fetchall()
            except sqlite3.OperationalError:  # Stellensuche nie gelaufen
                return []
        firmen: Dict[str, Firma] = {}
        titel_je_firma: Dict[str, List[str]] = {}
        for s in stellen:
            if not s["firma"] or s["km"] is None or s["km"] > kriterien.km_max:
                continue
            # Nur Senior-Stellen o.Ä. sind kein Zeichen für einen Quereinstieg
            titel = s["titel"] or ""
            if not ist_it_stelle(titel) or kriterien.titel_ausgeschlossen(titel):
                continue
            schluessel = normalisiere_firma(s["firma"])
            firma = firmen.setdefault(
                schluessel, Firma(s["firma"], s["ort"] or "", s["km"], quelle="stellen")
            )
            firma.email = firma.email or finde_email(s["text"] or "") or ""
            liste = titel_je_firma.setdefault(schluessel, [])
            if titel not in liste:
                liste.append(titel)
        for schluessel, firma in firmen.items():
            liste = titel_je_firma[schluessel]
            mehr = f" (+{len(liste) - 2} weitere)" if len(liste) > 2 else ""
            firma.hinweis = "Hatte IT-Stellen: " + "; ".join(liste[:2]) + mehr
        return list(firmen.values())

    def _gesperrt(self, firma: Firma, kriterien: Kriterien) -> bool:
        """Schon bekannt, ausgeschlossen oder kürzlich dort beworben."""
        if self.db.bekannt(firma.name) or kriterien.firma_ausgeschlossen(firma.name):
            return True
        frueher = self.bewerbungen.letzte_bewerbung_bei(firma.name)
        if not frueher:
            return False
        grenze = (datetime.now() - timedelta(days=SPERRE_TAGE)).isoformat()
        cooldown = (frueher["cooldown_until"] or "") > datetime.now().isoformat()
        return frueher["datum_gesendet"] > grenze or (
            frueher["status"] == "absage" and cooldown
        )

    def sammle(self, kriterien: Kriterien) -> int:
        """Neue Firmen in die Tabelle. Rückgabe: Anzahl neu vorgeschlagen."""
        firmen = self.aus_stellen(kriterien)
        try:
            firmen += self.osm.suche(kriterien.plz, kriterien.km_max)
        except (requests.RequestException, ValueError, KeyError) as e:
            self.dialog.zeige(
                f"⚠️ OpenStreetMap nicht erreichbar ({type(e).__name__}) – "
                "diesmal keine neuen von dort, früher gefundene kommen trotzdem."
            )
        neu = 0
        for firma in firmen:
            if not self._gesperrt(firma, kriterien):
                self.db.speichere(firma)
                neu += 1
        return neu

    # ----- Dialog -----
    def pruefe(self) -> int:
        """Zeigt Firmen und startet auf Wunsch die Bewerbung. Rückgabe: Anzahl."""
        kriterien = Kriterien.laden(self.config)
        if not kriterien or not kriterien.plz:
            self.dialog.zeige(
                f"⚙️ Für Initiativbewerbungen data/{DATEI} mit deiner PLZ anlegen "
                "(python -m src.einrichtung)."
            )
            return 0
        self.dialog.zeige("🔎 Suche IT-Firmen in deiner Nähe …")
        neu = self.sammle(kriterien)
        liste = self.db.vorschlaege(kriterien.initiativ_anzahl, kriterien.km_optimal)
        if not liste:
            self.dialog.zeige("📭 Gerade keine neuen Firmen in deiner Nähe.")
            return 0
        self.dialog.zeige(
            f"🏢 {len(liste)} Firmen für Initiativbewerbungen ({neu} neu gefunden)."
        )
        beworben = 0
        for f in liste:
            self.dialog.zeige(karte(f))
            antwort = self.dialog.frage(
                "\n[b]ewerben / [i]gnorieren / [s]päter / [x] Schluss für heute: ",
                optionen=["b", "i", "s", "x"],
            )
            antwort = (antwort or "x").strip().lower()[:1]
            if antwort == "x":
                break
            if antwort == "i":
                self.db.setze(f["id"], status="ignoriert")
            elif antwort == "b":
                bewerbung_id = self._bewerben(f, kriterien)
                status = "beworben" if bewerbung_id else "abgebrochen"
                self.db.setze(f["id"], status=status, bewerbung_id=bewerbung_id)
                beworben += bool(bewerbung_id)
        self.dialog.zeige(f"📋 Initiativbewerbungen: {beworben} verschickt.")
        return beworben

    def _bewerben(self, f: Dict, kriterien: Kriterien) -> Optional[int]:
        from src.main import BewerbungsAgent, frage_stellendaten  # Kreisimport

        email = f["email"]
        if not email and f["webseite"]:
            self.dialog.zeige("🌐 Suche die Bewerbungsadresse auf der Webseite …")
            email = finde_bewerbungsadresse(f["webseite"], self.lade) or ""
            if email:
                self.db.setze(f["id"], email=email, entschieden_am=None)
        info = frage_stellendaten(
            StellenInfo(f["name"], kriterien.initiativ_position, email or None),
            dialog=self.dialog,
        )
        if not info:
            return None
        self.agent = self.agent or BewerbungsAgent(self.config, dialog=self.dialog)
        # Statt einer Anzeige: wonach du suchst und was die Firma ausgeschrieben hat
        text = f"Initiativbewerbung {info.position}\n{f['hinweis'] or ''}"
        return self.agent.bewerben(
            text,
            info.unternehmen,
            info.position,
            info.email,
            link=f["webseite"] or None,
            art="initiativ",
        )


def karte(f: Dict) -> str:
    zeilen = [f"🏢 {f['name']}" + (f" – {f['ort']}" if f["ort"] else "")]
    if f["km"] is not None:
        zeilen.append(f"📍 {f['km']} km")
    if f["hinweis"]:
        zeilen.append(f"🔎 {f['hinweis']}")
    if f["webseite"]:
        zeilen.append(f"🌐 {f['webseite']}")
    if f["email"]:
        zeilen.append(f"📧 {f['email']}")
    return "\n".join(zeilen)
