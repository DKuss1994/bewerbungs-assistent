"""Lebenslauf bearbeiten – auch per Chat, ohne Dateien von Hand anzufassen.

Bearbeitet werden nur die Daten, aus denen der Lebenslauf entsteht:
Skills (profil.json), Projekte (projekte.json), Untertitel und Profiltext
(profiltexte.json) und das Foto. Alles andere (Berufserfahrung, Sprachen …)
steht in der HTML-Vorlage: die lässt sich herunterladen, am Rechner ändern
und wieder hochladen. Vor jeder Änderung bleibt die alte Fassung als .bak."""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from src.anlagen import BILDER, lies_seitenangabe
from src.berufsrichtung import BERUFSRICHTUNG_KEYWORDS
from src.config import AppConfig
from src.dialog import Dialog, waehle
from src.kompetenz_pflege import als_ja
from src.kompetenzen import KompetenzenDB
from src.resume_builder import ResumeBuilder, skill_name
from src.sicherung import schreibe, schreibe_json

MARKER = ("SKILLS", "PROJECTS", "SUBTITLE", "PROFIL", "KERNKOMPETENZEN")
PROJEKT_FELDER = ["name", "tech", "beschreibung", "link", "tags"]
MIN_PROJEKTE = 2  # so viele zeigt der Lebenslauf mindestens
BILD = re.compile(r'(<img[^>]*\ssrc=")([^"]+)(")')


def als_text(html: str) -> str:
    """Profiltext zum Lesen: <br> → Zeilenumbruch."""
    return re.sub(r"<br\s*/?>", "\n", html)


def als_html(text: str) -> str:
    return "<br>".join(text.strip().splitlines())


def fehlende_marker(html: str) -> List[str]:
    return [
        m
        for m in MARKER
        if f"<!-- START_{m} -->" not in html or f"<!-- END_{m} -->" not in html
    ]


def projekt_id(name: str, vergeben: List[str]) -> str:
    basis = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "projekt"
    kandidat, i = basis, 2
    while kandidat in vergeben:
        kandidat, i = f"{basis}-{i}", i + 1
    return kandidat


def liste(text: str) -> List[str]:
    """„Docker, Kubernetes“ → ["Docker", "Kubernetes"]"""
    return [t.strip() for t in text.split(",") if t.strip()]


class LebenslaufPflege:
    def __init__(self, config: AppConfig, dialog: Dialog):
        self.config = config
        self.dialog = dialog

    def _lies(self, name: str):
        return json.loads((self.config.data_dir / name).read_text(encoding="utf-8"))

    def _speichere(self, name: str, daten) -> None:
        schreibe_json(self.config.data_dir / name, daten)
        self.config.lade_profil_neu()

    def _nummer(self, text: str, anzahl: int) -> Optional[int]:
        """Fragt nach einer Nummer 1..anzahl. Rückgabe: Index (0-basiert)."""
        if anzahl == 0:
            return None
        wahl = waehle(self.dialog, text, [str(i) for i in range(1, anzahl + 1)])
        return int(wahl) - 1 if wahl else None

    def _ja(self, text: str) -> bool:
        return waehle(self.dialog, f"{text} [j/n]: ", ["j", "n"]) == "j"

    def menue(self) -> None:
        while True:
            wahl = waehle(
                self.dialog,
                "✏️ Lebenslauf – was ändern?\n"
                "[skills] / [projekte] / [profiltext] Untertitel + Profil / "
                "[foto] / [vorlage] HTML holen oder ersetzen / "
                "[vorschau] als PDF / [fertig]: ",
                [
                    "skills",
                    "projekte",
                    "profiltext",
                    "foto",
                    "vorlage",
                    "vorschau",
                    "fertig",
                ],
            )
            if wahl in (None, "fertig"):
                return
            getattr(self, wahl)()

    # ---------- SKILLS ----------
    def _zeige_skills(self, skills: Dict[str, list]) -> None:
        zeilen = ["🛠️ Skills im Lebenslauf:"]
        for i, (kategorie, eintraege) in enumerate(skills.items(), 1):
            namen = ", ".join(skill_name(e) for e in eintraege)
            zeilen.append(f"   {i}. {kategorie}: {namen or '–'}")
        self.dialog.zeige("\n".join(zeilen))

    def skills(self) -> None:
        while True:
            profil = self._lies("profil.json")
            self._zeige_skills(profil["skills"])
            wahl = waehle(
                self.dialog,
                "[neu] Skill hinzufügen / [weg] Skill entfernen / [zurueck]: ",
                ["neu", "weg", "zurueck"],
            )
            if wahl in (None, "zurueck"):
                return
            if wahl == "neu":
                self._skill_neu(profil)
            else:
                self._skill_weg(profil)

    def _skill_neu(self, profil: Dict) -> None:
        kategorien = list(profil["skills"])
        nummern = [str(i) for i in range(1, len(kategorien) + 1)]
        antwort = self.dialog.frage(
            "In welche Kategorie? Nummer – oder neuen Namen eintippen: ",
            optionen=nummern,
        )
        if not antwort:
            return
        antwort = antwort.strip()
        kategorie = kategorien[int(antwort) - 1] if antwort in nummern else antwort
        text = self.dialog.frage(
            "Welche Skills? Mehrere mit Komma, z.B. Docker, Jira: "
        )
        if not text:
            return
        vorhanden = {
            skill_name(e).lower() for es in profil["skills"].values() for e in es
        }
        neu = [s for s in liste(text) if s.lower() not in vorhanden]
        doppelt = [s for s in liste(text) if s.lower() in vorhanden]
        if doppelt:
            self.dialog.zeige(f"ℹ️ Steht schon drin: {', '.join(doppelt)}")
        if not neu:
            return
        profil["skills"].setdefault(kategorie, []).extend(neu)
        self._speichere("profil.json", profil)
        self.dialog.zeige(f"✅ Unter „{kategorie}“ ergänzt: {', '.join(neu)}")
        gemerkt = als_ja(KompetenzenDB(self.config.db_path), neu, "lebenslauf")
        if gemerkt:
            self.dialog.zeige(f"📚 Auch als Kompetenz gemerkt: {', '.join(gemerkt)}")

    def _skill_weg(self, profil: Dict) -> None:
        kategorien = list(profil["skills"])
        k = self._nummer("Aus welcher Kategorie? Nummer: ", len(kategorien))
        if k is None:
            return
        kategorie = kategorien[k]
        eintraege = profil["skills"][kategorie]
        self.dialog.zeige(
            f"{kategorie}:\n"
            + "\n".join(f"   {i}. {skill_name(e)}" for i, e in enumerate(eintraege, 1))
        )
        antwort = self.dialog.frage("Welche entfernen? Nummer(n), z.B. 2 oder 1,3: ")
        nummern = lies_seitenangabe(antwort or "", len(eintraege))
        if not nummern:
            return
        weg = [skill_name(eintraege[n - 1]) for n in sorted(set(nummern))]
        profil["skills"][kategorie] = [
            e for i, e in enumerate(eintraege, 1) if i not in nummern
        ]
        if not profil["skills"][kategorie]:
            del profil["skills"][kategorie]  # leere Kategorie nicht drucken
        self._speichere("profil.json", profil)
        self.dialog.zeige(f"🗑️ Entfernt: {', '.join(weg)}")

    # ---------- PROJEKTE ----------
    def projekte(self) -> None:
        while True:
            projekte = self._lies("projekte.json")
            self.dialog.zeige(
                "🧩 Projekte (der Agent wählt je Stelle 2–3 passende):\n"
                + "\n".join(
                    f"   {i}. {p['name']} ({p['tech']})"
                    for i, p in enumerate(projekte, 1)
                )
            )
            wahl = waehle(
                self.dialog,
                "[neu] / [aendern] / [loeschen] / [zurueck]: ",
                ["neu", "aendern", "loeschen", "zurueck"],
            )
            if wahl in (None, "zurueck"):
                return
            if wahl == "neu":
                self._projekt_neu(projekte)
            elif wahl == "aendern":
                self._projekt_aendern(projekte)
            else:
                self._projekt_loeschen(projekte)

    def _projekt_neu(self, projekte: List[Dict]) -> None:
        name = self.dialog.frage("Name des Projekts: ")
        if not name:
            return
        werte = {}
        for feld, frage in [
            ("tech", "Technik, z.B. Java, Spring Boot, SQL: "),
            ("beschreibung", "Beschreibung in 1–2 Sätzen: "),
            ("link", "Link (GitHub o.ä., leer = keiner): "),
            (
                "tags",
                "Stichwörter, bei denen es passt (Komma; leer = aus der Technik): ",
            ),
        ]:
            antwort = self.dialog.frage(frage)
            if antwort is None:
                return
            werte[feld] = antwort.strip()
        tags = liste(werte["tags"]) or [
            t.lower() for t in re.split(r"[,/+]", werte["tech"]) if t.strip()
        ]
        projekt = {
            "id": projekt_id(name, [p["id"] for p in projekte]),
            "name": name.strip(),
            "tech": werte["tech"],
            "beschreibung": werte["beschreibung"],
            "link": werte["link"],
            "link_text": "Code auf GitHub" if "github" in werte["link"] else "",
            "tags": [t.strip().lower() for t in tags],
        }
        projekte.append(projekt)
        self._speichere("projekte.json", projekte)
        self.dialog.zeige(f"✅ Projekt „{projekt['name']}“ angelegt.")

    def _projekt_aendern(self, projekte: List[Dict]) -> None:
        i = self._nummer("Welches Projekt? Nummer: ", len(projekte))
        if i is None:
            return
        p = projekte[i]
        self.dialog.zeige(
            "\n".join(
                f"{feld}: "
                + (", ".join(p.get(feld, [])) if feld == "tags" else p.get(feld, ""))
                for feld in PROJEKT_FELDER
            )
        )
        feld = waehle(self.dialog, "Was ändern? ", PROJEKT_FELDER)
        if feld is None:
            return
        neu = self.dialog.frage(f"Neuer Wert für {feld} (leer = so lassen): ")
        if not neu:
            return
        if feld == "tags":
            p["tags"] = [t.lower() for t in liste(neu)]
        else:
            p[feld] = neu.strip()
            if feld == "link":
                p["link_text"] = "Code auf GitHub" if "github" in neu else ""
        self._speichere("projekte.json", projekte)
        self.dialog.zeige(f"✅ {p['name']}: {feld} geändert.")

    def _projekt_loeschen(self, projekte: List[Dict]) -> None:
        i = self._nummer("Welches Projekt löschen? Nummer: ", len(projekte))
        if i is None or not self._ja(f"„{projekte[i]['name']}“ wirklich löschen?"):
            return
        weg = projekte.pop(i)
        self._speichere("projekte.json", projekte)
        self.dialog.zeige(f"🗑️ „{weg['name']}“ gelöscht.")
        if len(projekte) < MIN_PROJEKTE:
            self.dialog.zeige(
                f"⚠️ Nur noch {len(projekte)} Projekt(e) – der Lebenslauf "
                f"zeigt normalerweise {MIN_PROJEKTE}–3."
            )

    # ---------- PROFILTEXT ----------
    def _waehle_richtung(self, richtungen: List[str]) -> Optional[str]:
        if len(richtungen) == 1:
            return richtungen[0]
        return waehle(self.dialog, "Für welche Berufsrichtung? ", richtungen)

    def profiltext(self) -> None:
        texte = self._lies("profiltexte.json")
        richtung = self._waehle_richtung(list(texte))
        if richtung is None:
            return
        while True:
            eintrag = texte[richtung]
            self.dialog.zeige(
                f"📄 {richtung}\n\nUntertitel: {eintrag['subtitle']}\n\n"
                f"Profil:\n{als_text(eintrag['profil'])}"
            )
            wahl = waehle(
                self.dialog,
                "[untertitel] / [profil] ändern / [zurueck]: ",
                ["untertitel", "profil", "zurueck"],
            )
            if wahl in (None, "zurueck"):
                return
            if wahl == "untertitel":
                neu = self.dialog.frage("Neuer Untertitel (leer = so lassen): ")
                if neu:
                    eintrag["subtitle"] = neu.strip()
            else:
                neu = self.dialog.frage(
                    "Neuer Profiltext – Absätze mit Leerzeile, {jahre_erfahrung} "
                    "wird zu deinen Berufsjahren (leer = so lassen): "
                )
                if neu:
                    eintrag["profil"] = als_html(neu)
            if neu:
                self._speichere("profiltexte.json", texte)
                self.dialog.zeige("✅ Gespeichert.")

    # ---------- FOTO ----------
    def foto(self) -> None:
        vorlage = self.config.html_template
        html = vorlage.read_text(encoding="utf-8")
        treffer = BILD.search(html)
        if not treffer or treffer.group(2).startswith(("http", "data:")):
            self.dialog.zeige(
                "❌ In der Vorlage ist kein Foto als Datei eingebunden "
                '(<img src="foto.jpg">) – das Foto bitte direkt in der Vorlage ändern.'
            )
            return
        datei = self.dialog.frage_datei(
            "📷 Schick mir das neue Foto (JPG/PNG). Tipp: als Datei statt als "
            "Bild senden, dann bleibt die volle Qualität."
        )
        if datei is None:
            return
        if datei.suffix.lower() not in BILDER:
            self.dialog.zeige("❌ Bitte ein JPG- oder PNG-Bild schicken.")
            return
        alt = vorlage.parent / treffer.group(2)
        ziel = alt.with_suffix(datei.suffix.lower())
        schreibe(ziel, datei.read_bytes())
        if ziel != alt:  # andere Endung → Vorlage zeigt auf die neue Datei
            neu_src = str(Path(treffer.group(2)).with_suffix(ziel.suffix))
            schreibe(
                vorlage,
                html[: treffer.start(2)] + neu_src + html[treffer.end(2) :],
            )
        self.dialog.zeige("✅ Foto ersetzt – mit [vorschau] ansehen.")

    # ---------- VORLAGE ----------
    def vorlage(self) -> None:
        wahl = waehle(
            self.dialog,
            "[senden] aktuelle Vorlage schicken / [ersetzen] geänderte "
            "hochladen / [zurueck]: ",
            ["senden", "ersetzen", "zurueck"],
        )
        vorlage = self.config.html_template
        if wahl == "senden":
            self.dialog.zeige(
                "📄 Die Bereiche zwischen <!-- START_… --> und <!-- END_… --> "
                "füllt der Agent selbst – die Marker bitte stehen lassen."
            )
            self.dialog.zeige_dateien([vorlage])
        elif wahl == "ersetzen":
            datei = self.dialog.frage_datei("📄 Schick mir die geänderte HTML-Datei.")
            if datei is None:
                return
            try:
                html = datei.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                self.dialog.zeige("❌ Das ist keine lesbare HTML-Datei (UTF-8).")
                return
            fehlen = fehlende_marker(html)
            if fehlen:
                self.dialog.zeige(
                    "❌ Nicht übernommen – es fehlen Marker: "
                    + ", ".join(f"<!-- START_{m} -->/<!-- END_{m} -->" for m in fehlen)
                )
                return
            schreibe(vorlage, html)
            self.dialog.zeige(
                f"✅ Vorlage ersetzt (alte Fassung: {vorlage.name}.bak) – "
                "mit [vorschau] ansehen."
            )

    # ---------- VORSCHAU ----------
    def vorschau(self) -> None:
        richtungen = [
            r for r in self._lies("profiltexte.json") if r in BERUFSRICHTUNG_KEYWORDS
        ]
        richtung = self._waehle_richtung(richtungen or ["softwareentwicklung"])
        if richtung is None:
            return
        # eine „Stelle“ aus den Stichwörtern der Richtung – dann greift deren Profiltext
        stelle = " ".join(BERUFSRICHTUNG_KEYWORDS.get(richtung, []))
        builder = ResumeBuilder(self.config)
        daten = builder.anpassen_fuer_stelle(stelle)
        pfad = self.config.preview_ordner / f"Lebenslauf_Vorschau_{richtung}.pdf"
        pfad.parent.mkdir(parents=True, exist_ok=True)
        seiten = builder.speichere_pdf(daten["html"], pfad)
        self.dialog.zeige(
            f"👀 Vorschau ({richtung}, {seiten} Seite(n)) – Skills und Projekte "
            "wählt der Agent bei jeder Stelle passend neu."
        )
        self.dialog.zeige_dateien([pfad])
