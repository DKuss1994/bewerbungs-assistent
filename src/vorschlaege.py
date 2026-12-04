"""Tagesliste: neue Stellen suchen und dir die passenden zur Entscheidung zeigen.
„Bewerben“ startet den normalen Ablauf mit Vorschau und Bestätigung."""

from typing import Dict, List, Optional

from src.config import AppConfig
from src.database import BewerbungsDB, firmen_gruppe
from src.dialog import Dialog
from src.kriterien import DATEI, Kriterien
from src.main import BewerbungsAgent, frage_stellendaten
from src.stellen import StellenDB, StellenSuche
from src.stellen_info import bereinige_position

LAEUFT = ("gesendet", "einladung")  # Bewerbung bei der Firma ist noch offen


def karte(s: Dict) -> str:
    return (
        f"💼 {s['titel']}\n🏢 {s['firma']} – {s['ort']}\n"
        f"📍 {s['gruende']}\n⭐ {s['punkte']} Punkte\n🔗 {s['link']}"
    )


def nach_firma(stellen: List[Dict]) -> List[List[Dict]]:
    """Stellen derselben Firma (Niederlassung egal) zusammen, beste zuerst –
    so kommt z.B. FERCHAU als eine Karte statt viermal. Nur für die Anzeige."""
    gruppen: Dict[str, List[Dict]] = {}
    for s in stellen:  # schon nach Punkten sortiert
        schluessel = firmen_gruppe(s["firma"] or "") or str(s["id"])
        gruppen.setdefault(schluessel, []).append(s)
    return list(gruppen.values())


class Vorschlaege:
    def __init__(
        self,
        config: AppConfig,
        dialog: Dialog,
        suche: Optional[StellenSuche] = None,
        agent: Optional[BewerbungsAgent] = None,
    ):
        self.config = config
        self.dialog = dialog
        self.suche = suche
        self.agent = agent
        self.db = StellenDB(config.db_path)

    def pruefe(self, automatisch: bool = True) -> int:
        """Sucht neue Stellen und fragt bei jedem Vorschlag nach.
        automatisch: still bleiben, wenn nichts eingerichtet oder nichts Neues.
        Rückgabe: Anzahl Bewerbungen."""
        kriterien = Kriterien.laden(self.config)
        if not kriterien or not kriterien.plz:
            if not automatisch:
                self.dialog.zeige(
                    f"⚙️ Für die Stellensuche data/{DATEI} mit deiner PLZ anlegen "
                    "(python -m src.einrichtung)."
                )
            return 0
        if not automatisch:
            self.dialog.zeige("🔎 Suche neue Stellen …")
        suche = self.suche or StellenSuche(
            self.config, kriterien, melde=self.dialog.zeige
        )
        zahlen = suche.lauf()

        liste = nach_firma(self.db.vorschlaege(-1))[: kriterien.max_vorschlaege]
        if not liste:
            if not automatisch:
                self.dialog.zeige(
                    f"📭 Keine passenden Stellen ({zahlen['neu']} neue geprüft)."
                )
            return 0
        self.dialog.zeige(
            f"💼 {len(liste)} Stellen-Vorschläge – {zahlen['neu']} neue Stellen "
            f"gefunden, {zahlen['vorgeschlagen']} davon passen."
        )

        beworben = gesehen = 0
        for gruppe in liste:
            gesehen += 1
            s = gruppe[0]
            self.dialog.zeige(karte(s) + self._zusatz(gruppe))
            nummern = [str(i) for i in range(2, len(gruppe) + 1)]
            andere = f" / [2–{len(gruppe)}] auf eine andere" if nummern else ""
            antwort = self.dialog.frage(
                f"\n[b]ewerben{andere} / [i]gnorieren / [s]päter / "
                "[x] Schluss für heute: ",
                optionen=["b", *nummern, "i", "s", "x"],
            )
            antwort = (antwort or "x").strip().lower()
            if antwort[:1] == "x":
                break
            if antwort[:1] == "i":
                for g in gruppe:
                    self.db.setze_status(g["id"], "ignoriert")
            elif antwort[:1] == "b" or antwort in nummern:
                gewaehlt = gruppe[int(antwort) - 1] if antwort in nummern else s
                bewerbung_id = self._bewerben(gewaehlt)
                self.db.setze_status(
                    gewaehlt["id"],
                    "beworben" if bewerbung_id else "abgebrochen",
                    bewerbung_id,
                )
                beworben += bool(bewerbung_id)
            # "s" (später): bleibt vorgeschlagen, kommt beim nächsten Mal wieder
        offen = self.db.anzahl_vorschlaege()
        self.dialog.zeige(
            f"📋 Stellensuche beendet: {gesehen} von {len(liste)} Vorschlägen "
            f"angesehen, {beworben} beworben"
            + (f", {offen} warten auf später." if offen else ".")
        )
        return beworben

    def _zusatz(self, gruppe: List[Dict]) -> str:
        """Weitere Stellen derselben Firma und eine laufende Bewerbung dort."""
        zeilen = []
        if len(gruppe) > 1:
            zeilen.append("➕ Weitere passende Stellen dieser Firma:")
            zeilen += [
                f"   {i}. {g['titel']} – {g['ort']} ({g['punkte']} P.)"
                for i, g in enumerate(gruppe[1:], 2)
            ]
        gruppe_name = firmen_gruppe(gruppe[0]["firma"] or "")
        laufend = [
            b
            for b in BewerbungsDB(self.config.db_path).get_all_bewerbungen()
            if b["status"] in LAEUFT
            and gruppe_name
            and firmen_gruppe(b["unternehmen"] or "") == gruppe_name
        ]
        zeilen += [
            f"📨 Läuft schon: {b['position']} bei {b['unternehmen']} "
            f"({b['datum_gesendet'][:10]}, {b['status']})"
            for b in laufend
        ]
        return "\n" + "\n".join(zeilen) if zeilen else ""

    def _bewerben(self, s: Dict) -> Optional[int]:
        self.agent = self.agent or BewerbungsAgent(self.config, dialog=self.dialog)
        info = self.agent.erkenne_stelle(s["text"])
        # Firma und Titel aus der Jobbörse sind verlässlicher als aus dem Text
        info.unternehmen = s["firma"] or info.unternehmen
        info.position = bereinige_position(s["titel"]) or info.position
        info = frage_stellendaten(info, dialog=self.dialog)
        if not info:
            return None
        return self.agent.bewerben(
            s["text"], info.unternehmen, info.position, info.email, link=s["link"]
        )
