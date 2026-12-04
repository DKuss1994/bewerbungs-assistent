"""Lernempfehlung: Welche Kompetenzen fordern deine Stellen oft, die du
(noch) nicht hast – und wie holst du sie am schnellsten nach?

Grundlage sind die Stellen der letzten Monate: gefundene Anzeigen (auch
verworfene – oft gerade wegen fehlender Skills) und deine Bewerbungen.
Zusammengehörige Skills sind zu Lernwegen gebündelt, jeweils mit einem
Praxisprojekt (zeigt man im Lebenslauf/auf GitHub) und, wo üblich, einem
Zertifikat. Alles ohne KI, nur aus Zählungen."""

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Set

from src.config import AppConfig
from src.database import BewerbungsDB, verbinde
from src.dialog import Dialog, waehle
from src.kompetenzen import SKILL_KEYWORDS, KompetenzenDB, finde_skills

ZEITRAUM_TAGE = 180  # nur aktuelle Stellen zählen
MIN_STELLEN = 5  # seltener gefordert → keine Empfehlung
MIN_JE_SKILL = 2  # Einzelfälle nicht als Lücke aufzählen
MIN_ANTEIL = 0.08  # … und mindestens in so vielen deiner Stellen
MAX_EMPFEHLUNGEN = 3
IGNORIEREN_TAGE = 180  # „nicht für mich“ gilt so lange
# Wie groß die Lücke ist: "ja" = keine, "lernend"/"teilweise" = halb
LUECKE = {None: 1.0, "nein": 1.0, "lernend": 0.5, "teilweise": 0.5, "ja": 0.0}
SYMBOL = {None: "❓", "nein": "❌", "lernend": "📖", "teilweise": "🟡", "ja": "✅"}


@dataclass
class Lernweg:
    id: str
    titel: str
    skills: List[str]
    projekt: str
    zertifikat: str = ""


LERNWEGE = [
    Lernweg(
        "windows-server",
        "Windows Server & Active Directory",
        ["Active Directory", "Windows Server"],
        "Testdomäne in einer VM: Windows Server (Testversion), Active Directory, "
        "Gruppenrichtlinien, DNS/DHCP – die Schritte auf GitHub dokumentieren",
        "z.B. Microsoft AZ-800 (Windows Server Hybrid Administrator)",
    ),
    Lernweg(
        "netzwerk",
        "Netzwerk & Firewall",
        ["Firewall", "VPN", "VLAN", "TCP/IP", "Netzwerk", "DNS", "DHCP"],
        "Firewall (z.B. OPNsense) in einer VM mit VLANs und WireGuard-VPN aufsetzen",
        "z.B. CompTIA Network+ oder Cisco CCNA",
    ),
    Lernweg(
        "virtualisierung",
        "Virtualisierung & Backup",
        ["Virtualisierung", "Backup"],
        "Homelab mit Proxmox oder Hyper-V: mehrere VMs, Snapshots, Backup und "
        "Wiederherstellung – ein dokumentiertes Homelab zählt oft mehr als ein Kurs",
    ),
    Lernweg(
        "security",
        "IT-Sicherheit",
        ["IT-Security", "EDR", "SIEM"],
        "Linux-Server härten (SSH-Schlüssel, Firewall, Updates, Fail2ban) und "
        "die Maßnahmen dokumentieren",
        "z.B. CompTIA Security+",
    ),
    Lernweg(
        "azure",
        "Microsoft Azure",
        ["Azure"],
        "Mit einem kostenlosen Azure-Konto eine kleine Web-App oder VM bereitstellen",
        "z.B. Microsoft AZ-900 (Einstieg), danach AZ-104",
    ),
    Lernweg(
        "aws",
        "Amazon Web Services",
        ["AWS"],
        "Eigenes Projekt auf AWS (Free Tier) betreiben",
        "z.B. AWS Certified Cloud Practitioner",
    ),
    Lernweg(
        "container",
        "Container & CI/CD",
        ["Docker", "Kubernetes", "CI/CD", "DevOps", "GitHub Actions", "Jenkins"],
        "Ein eigenes Projekt in Docker packen und per GitHub Actions testen und bauen",
        "z.B. CKAD (Kubernetes), wenn Kubernetes oft gefordert ist",
    ),
    Lernweg(
        "automatisierung",
        "Automatisierung (Infrastructure as Code)",
        ["Terraform", "Ansible", "PowerShell", "Bash"],
        "Homelab-VMs per Ansible oder Terraform einrichten, Skripte auf GitHub",
        "z.B. HashiCorp Terraform Associate",
    ),
    Lernweg(
        "web",
        "Webentwicklung",
        [
            "HTML",
            "CSS",
            "JavaScript",
            "TypeScript",
            "React",
            "Angular",
            "Vue",
            "Node.js",
        ],
        "Eine Weboberfläche für eines deiner Projekte bauen",
    ),
]
HINWEIS = (
    "💡 Fertige Projekte trägst du unter /lebenslauf ein, Zertifikate unter "
    "/anlagen – dann nutzt der Agent sie sofort.\n"
    "💶 Weiterbildungen kann die Arbeitsagentur fördern (Bildungsgutschein bzw. "
    "Förderung für Beschäftigte) – im Beratungsgespräch danach fragen. "
    "Welche Prüfung aktuell ist, vorher beim Anbieter nachsehen."
)


def _lernweg_fuer(skill: str) -> Lernweg:
    """Skills ohne eigenen Lernweg bekommen einen einfachen."""
    for weg in LERNWEGE:
        if skill in weg.skills:
            return weg
    return Lernweg(
        skill.lower(), skill, [skill], f"Kurs + kleines eigenes Projekt mit {skill}"
    )


@dataclass
class Empfehlung:
    weg: Lernweg
    stellen: int  # so viele Stellen fordern einen der fehlenden Skills
    anteil: float
    luecken: Dict[str, Optional[str]] = field(default_factory=dict)  # Skill → Stufe
    haeufig: Dict[str, int] = field(default_factory=dict)  # Skill → Anzahl Stellen


class Lernempfehlung:
    def __init__(self, config: AppConfig, dialog: Optional[Dialog] = None):
        self.config = config
        self.dialog = dialog
        self.db = BewerbungsDB(config.db_path)
        self.kompetenzen = KompetenzenDB(config.db_path)

    # ---------- AUSWERTUNG ----------
    def geforderte_skills(self) -> List[Set[str]]:
        """Je Stelle die geforderten Skills (jede Stelle nur einmal)."""
        seit = (datetime.now() - timedelta(days=ZEITRAUM_TAGE)).isoformat()
        stellen: List[Set[str]] = []
        beworben: Set[int] = set()
        with verbinde(self.config.db_path) as conn:
            try:
                zeilen = conn.execute(
                    "SELECT text, bewerbung_id FROM stellen "
                    "WHERE text IS NOT NULL AND text != '' AND gefunden_am >= ?",
                    (seit,),
                ).fetchall()
            except sqlite3.OperationalError:  # Stellensuche nie benutzt
                zeilen = []
        for text, bewerbung_id in zeilen:
            stellen.append(set(finde_skills(text)))
            if bewerbung_id:
                beworben.add(bewerbung_id)
        for b in self.db.get_all_bewerbungen():
            if b["id"] in beworben or b["datum_gesendet"] < seit:
                continue
            stellen.append(
                {
                    s.strip()
                    for s in (b["skills_gefordert"] or "").split(",")
                    if s.strip()
                }
            )
        return stellen

    def _ignoriert(self, weg: Lernweg) -> bool:
        datum = self.db.lies_zustand(f"lernweg_ignoriert:{weg.id}")
        return bool(datum) and date.fromisoformat(datum) > date.today() - timedelta(
            days=IGNORIEREN_TAGE
        )

    def empfehlungen(self) -> List[Empfehlung]:
        stellen = self.geforderte_skills()
        if not stellen:
            return []
        haeufig = Counter(s for skills in stellen for s in skills)
        wege: Dict[str, Lernweg] = {}
        for skill in haeufig:
            if skill in SKILL_KEYWORDS:
                weg = _lernweg_fuer(skill)
                wege[weg.id] = weg

        ergebnis = []
        for weg in wege.values():
            if self._ignoriert(weg):
                continue
            stufen = {s: self.kompetenzen.hat_kompetenz(s) for s in weg.skills}
            luecken = {
                s: stufe
                for s, stufe in stufen.items()
                if LUECKE.get(stufe, 1.0) > 0 and haeufig[s] >= MIN_JE_SKILL
            }
            if not luecken:
                continue
            anzahl = sum(1 for skills in stellen if skills & luecken.keys())
            gewicht = max(LUECKE.get(s, 1.0) for s in luecken.values())
            if anzahl >= MIN_STELLEN and anzahl / len(stellen) >= MIN_ANTEIL:
                ergebnis.append(
                    (
                        anzahl * gewicht,
                        Empfehlung(
                            weg,
                            anzahl,
                            anzahl / len(stellen),
                            luecken,
                            {s: haeufig[s] for s in luecken},
                        ),
                    )
                )
        ergebnis.sort(key=lambda x: (-x[0], x[1].weg.titel))  # Gleichstand: fest
        return [e for _, e in ergebnis[:MAX_EMPFEHLUNGEN]]

    # ---------- TEXT ----------
    def _block(self, i: int, e: Empfehlung) -> str:
        stufen = ", ".join(
            f"{s} {SYMBOL.get(e.luecken[s], '❓')} ({e.haeufig[s]}×)"
            for s in sorted(e.luecken, key=e.haeufig.get, reverse=True)
        )
        zeilen = [
            f"{i}. {e.weg.titel} – gefordert in {e.stellen} Stellen "
            f"({round(100 * e.anteil)} %)",
            f"   Fehlt dir: {stufen}",
            f"   🧪 Projekt: {e.weg.projekt}",
        ]
        if e.weg.zertifikat:
            zeilen.append(f"   📜 Zertifikat: {e.weg.zertifikat}")
        return "\n".join(zeilen)

    def dranbleiben(self, empfehlungen: List[Empfehlung]) -> List[str]:
        """Oft geforderte Skills, die du schon lernst – aber nicht oben stehen."""
        stellen = self.geforderte_skills()
        haeufig = Counter(s for skills in stellen for s in skills)
        oben = {s for e in empfehlungen for s in e.luecken}
        oben |= {  # „nicht für mich“ gilt auch hier
            s for weg in LERNWEGE if self._ignoriert(weg) for s in weg.skills
        }
        return [
            f"{s} ({round(100 * n / len(stellen))} %)"
            for s, n in haeufig.most_common()
            if s not in oben
            and n >= MIN_STELLEN
            and n / len(stellen) >= MIN_ANTEIL
            and self.kompetenzen.hat_kompetenz(s) in ("lernend", "teilweise")
        ]

    def bericht(self, empfehlungen: Optional[List[Empfehlung]] = None) -> str:
        empfehlungen = self.empfehlungen() if empfehlungen is None else empfehlungen
        dran = self.dranbleiben(empfehlungen)
        if not empfehlungen and dran:
            return "🎓 Dranbleiben lohnt sich: " + ", ".join(dran)
        if not empfehlungen:
            return (
                "🎓 Keine Lernempfehlung: Deine Kompetenzen decken ab, was deine "
                "Stellen oft fordern (oder es gibt noch zu wenige Stellen)."
            )
        anzahl = len(self.geforderte_skills())
        kopf = (
            f"🎓 Lernempfehlung – aus {anzahl} Stellen der letzten "
            f"{ZEITRAUM_TAGE // 30} Monate.\nDiese Lücken kosten dich am meisten "
            "Chancen:\n"
        )
        teile = [
            kopf + "\n\n".join(self._block(i, e) for i, e in enumerate(empfehlungen, 1))
        ]
        if dran:
            teile.append(
                "📖 Dranbleiben lohnt sich – du lernst schon: " + ", ".join(dran)
            )
        return "\n\n".join(teile + [HINWEIS])

    # ---------- DIALOG ----------
    def pruefe(self) -> None:
        """Zeigt die Empfehlungen und fragt je Lernweg kurz nach."""
        empfehlungen = self.empfehlungen()
        self.dialog.zeige(self.bericht(empfehlungen))
        for e in empfehlungen:
            wahl = waehle(
                self.dialog,
                f"\n{e.weg.titel}: [start] fange ich an / [nicht] für mich / "
                "[spaeter]: ",
                ["start", "nicht", "spaeter"],
            )
            if wahl is None:
                return
            if wahl == "start":
                for skill, stufe in e.luecken.items():
                    if stufe in (None, "nein"):
                        self.kompetenzen.add_kompetenz(
                            skill, "lernend", quelle="lernempfehlung"
                        )
                self.dialog.zeige(
                    f"📖 Viel Erfolg! {', '.join(e.luecken)} stehen jetzt auf "
                    "„lernend“ – in etwa einem Monat frage ich bei passenden "
                    "Stellen nach, wie weit du bist."
                )
            elif wahl == "nicht":
                self.db.setze_zustand(
                    f"lernweg_ignoriert:{e.weg.id}", date.today().isoformat()
                )
                self.dialog.zeige(
                    f"🙈 Ok, {e.weg.titel} schlage ich ein halbes Jahr nicht mehr vor."
                )
