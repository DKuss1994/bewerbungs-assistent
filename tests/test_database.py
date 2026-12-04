import sqlite3

from src.database import BewerbungsDB, firmen_gruppe, normalisiere_firma
from src.erfolg import ErfolgsTracker
from src.learning import LearningSystem


def test_migration_fuegt_neue_spalten_zu_alter_tabelle_hinzu(tmp_path):
    db_path = tmp_path / "alt.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE bewerbungen (
                id INTEGER PRIMARY KEY AUTOINCREMENT, datum_gesendet TEXT NOT NULL,
                unternehmen TEXT NOT NULL, branche TEXT, position TEXT, tech_stack TEXT,
                wochentag_gesendet TEXT, monat_gesendet INTEGER, agent_self_score INTEGER,
                status TEXT DEFAULT 'gesendet', is_reapply INTEGER DEFAULT 0,
                previous_id INTEGER NULL, cooldown_until TEXT)
        """)
        conn.execute(
            "INSERT INTO bewerbungen (datum_gesendet, unternehmen) VALUES ('2026-01-01', 'Alt')"
        )

    db = BewerbungsDB(db_path)
    alle = db.get_all_bewerbungen()
    assert alle[0]["unternehmen"] == "Alt"
    assert "projekte" in alle[0] and "berufsrichtung" in alle[0]


def test_duplikat_erkennung(tmp_path):
    db = BewerbungsDB(tmp_path / "t.db")
    db.insert_bewerbung("Firma", position="Dev")
    assert db.hat_doppelte_bewerbung("Firma", "Dev")
    assert not db.hat_doppelte_bewerbung("Firma", "Support")


def test_normalisiere_firma():
    assert normalisiere_firma("Musterlogistik GmbH") == "musterlogistik"
    # Niederlassungen bleiben für Cooldown/Duplikate eigene Firmen …
    assert normalisiere_firma("FERCHAU GmbH Niederlassung Bielefeld") != "ferchau"
    # … werden aber zum Bündeln zusammengefasst
    assert firmen_gruppe("FERCHAU GmbH Niederlassung Bielefeld") == "ferchau"
    assert firmen_gruppe("Muster AG - Standort Gütersloh") == "muster"


def test_finde_bewerbung(tmp_path):
    db = BewerbungsDB(tmp_path / "t.db")
    db.insert_bewerbung("Musterlogistik GmbH", position="Support")
    db.insert_bewerbung("Vega Systems AG", position="Dev")

    assert (
        db.finde_bewerbung("jobs@musterlogistik.de", "Ihre Bewerbung")["unternehmen"]
        == "Musterlogistik GmbH"
    )
    assert (
        db.finde_bewerbung("Vega Systems <hr@vega.de>")["unternehmen"]
        == "Vega Systems AG"
    )
    assert db.finde_bewerbung("newsletter@shop.de", "Angebot") is None


def test_rueckmeldung_setzt_status_und_dauer(tmp_path):
    db = BewerbungsDB(tmp_path / "t.db")
    bid = db.insert_bewerbung("Firma", position="Dev")
    db.add_rueckmeldung(bid, "absage", "tech_stack")

    assert db.get_all_bewerbungen()[0]["status"] == "absage"
    with sqlite3.connect(db.db_path) as conn:
        typ, grund, dauer = conn.execute(
            "SELECT typ, grund_kategorie, dauer_tage FROM rueckmeldungen"
        ).fetchone()
    assert (typ, grund, dauer) == ("absage", "tech_stack", 0)


def test_erfolgs_tracker_bonus(tmp_path):
    db = BewerbungsDB(tmp_path / "t.db")
    a = db.insert_bewerbung(
        "A", projekte=["backend", "linux"], berufsrichtung="itsupport"
    )
    b = db.insert_bewerbung("B", projekte=["linux"], berufsrichtung="itsupport")
    db.insert_bewerbung("C", projekte=["app"])  # noch offen → kein Bonus
    db.add_rueckmeldung(a, "einladung")
    db.add_rueckmeldung(b, "absage")

    tracker = ErfolgsTracker(db.db_path)
    assert tracker.projekt_bonus() == {"backend": 1.0, "linux": 0.75}
    stats = tracker.statistik()
    assert stats["berufsrichtung"]["itsupport"] == {
        "einladung": 1,
        "absage": 1,
        "offen": 0,
        "ohne_antwort": 0,
    }
    assert stats["projekte"]["app"]["offen"] == 1  # offene zählen im Report


def test_learning_keine_duplikate(tmp_path):
    ls = LearningSystem(tmp_path / "t.db")
    assert ls.add_learning("anschreiben", "x", "Regel A")
    assert not ls.add_learning("anschreiben", "y", "Regel A")
    assert ls.apply_learning_to_prompt("P", "anschreiben").endswith("- Regel A\n")
    assert ls.apply_learning_to_prompt("P", "skills") == "P"


def test_duplikat_ignoriert_rechtsform_und_schreibweise(tmp_path):
    db = BewerbungsDB(tmp_path / "t.db")
    db.insert_bewerbung("ANG GmbH", position="IT-Support (m/w/d)")
    assert db.hat_doppelte_bewerbung("ANG", "it-support  (m/w/d)")
    assert db.letzte_bewerbung_bei("ang gmbh")["unternehmen"] == "ANG GmbH"
    assert db.letzte_bewerbung_bei("Andere AG") is None


def test_cooldown_verschwindet_nach_neuer_bewerbung(config):
    from src.cooldown import CooldownManager

    db = BewerbungsDB(config.db_path)
    alt = db.insert_bewerbung("Firma", position="Dev")
    db.add_rueckmeldung(alt, "absage")
    with sqlite3.connect(config.db_path) as conn:  # Cooldown abgelaufen
        conn.execute("UPDATE bewerbungen SET cooldown_until = '2020-01-01'")
    cooldown = CooldownManager(config)
    assert [k["id"] for k in cooldown.get_rebewerbungs_kandidaten()] == [alt]

    neu = db.insert_bewerbung("Firma", position="Dev", previous_id=alt)
    assert cooldown.get_rebewerbungs_kandidaten() == []
    assert db.get_all_bewerbungen()[0]["is_reapply"] == 1
    # Die alte Absage bleibt eine Absage – sonst gingen Lerndaten verloren
    assert [b["status"] for b in db.get_all_bewerbungen() if b["id"] == alt] == [
        "absage"
    ]
    assert neu != alt


def test_verbindungen_werden_geschlossen(tmp_path):
    """Viele Abfragen dürfen keine Dateihandles offen lassen (sonst
    „unable to open database file“ mitten in der Stellensuche)."""
    import os

    import pytest

    from src.stellen import StellenDB

    if not os.path.isdir("/proc/self/fd"):
        pytest.skip("nur unter Linux messbar")
    db = StellenDB(tmp_path / "test.db")
    vorher = len(os.listdir("/proc/self/fd"))
    for i in range(200):
        db.bekannt("ba", str(i))
    assert len(os.listdir("/proc/self/fd")) <= vorher + 2


def test_statistik_nach_art_und_suchbegriff(tmp_path):
    from src.stellen import StellenDB
    from tests.test_stellen import fund

    db = BewerbungsDB(tmp_path / "t.db")
    a = db.insert_bewerbung("A", art="initiativ")
    b = db.insert_bewerbung("B")
    db.add_rueckmeldung(a, "einladung")
    db.add_rueckmeldung(b, "absage")
    stellen = StellenDB(db.db_path)
    f = fund("1", firma="B")
    f.suchbegriff = "Linux Administrator"
    stelle_id = stellen.speichere(f, "vorgeschlagen", "")
    stellen.setze_status(stelle_id, "beworben", b)

    stats = ErfolgsTracker(db.db_path).statistik()
    leer = {"einladung": 0, "absage": 0, "offen": 0, "ohne_antwort": 0}
    assert stats["art"] == {
        "initiativ": {**leer, "einladung": 1},
        "auf Stellenanzeige": {**leer, "absage": 1},
    }
    assert stats["suchbegriff"] == {"Linux Administrator": {**leer, "absage": 1}}


def test_art_wird_fuer_alte_eintraege_nachgeruestet(tmp_path):
    db_path = tmp_path / "alt.db"
    BewerbungsDB(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("ALTER TABLE bewerbungen DROP COLUMN art")
        for firma, position in [("A", "Initiativbewerbung IT"), ("B", "Admin")]:
            conn.execute(
                "INSERT INTO bewerbungen (datum_gesendet, unternehmen, position) "
                "VALUES ('2026-01-01', ?, ?)",
                (firma, position),
            )
    db = BewerbungsDB(db_path)
    arten = {b["unternehmen"]: b["art"] for b in db.get_all_bewerbungen()}
    assert arten == {"A": "initiativ", "B": "stelle"}


def test_statistik_zaehlt_offene_und_erkennt_alte_richtung(tmp_path):
    from src.analytics import ergebnis_zeile

    db = BewerbungsDB(tmp_path / "t.db")
    db.insert_bewerbung("A", position="Softwareentwickler (m/w/d)")  # ohne Richtung
    b = db.insert_bewerbung("B", berufsrichtung="softwareentwicklung")
    db.add_rueckmeldung(b, "absage")
    zurueck = db.insert_bewerbung("C", berufsrichtung="softwareentwicklung")
    db.update_status(zurueck, "zurueckgezogen")

    werte = ErfolgsTracker(db.db_path).statistik()["berufsrichtung"]
    assert werte == {
        "softwareentwicklung": {
            "einladung": 0,
            "absage": 1,
            "offen": 1,
            "ohne_antwort": 0,
        }
    }
    assert ergebnis_zeile(werte["softwareentwicklung"]) == (
        "0 Einladung(en), 1 Absage(n), 1 offen – 0 von 2 (0 %)"
    )
