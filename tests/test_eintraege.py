from datetime import datetime, timedelta

from src.database import BewerbungsDB
from src.eintraege import Eintraege, lies_datum
from src.nachfassen import NACHFASS_TAGE
from src.uebersicht import alle_bewerbungen, uebersicht
from tests.conftest import FakeDialog


def test_datum_lesen():
    jahr = datetime.now().year
    assert lies_datum("03.02.2025") == datetime(2025, 2, 3, 12)
    assert lies_datum("3.2.25") == datetime(2025, 2, 3, 12)
    assert lies_datum("1.1.").year == jahr
    assert lies_datum("31.02.2025") is None
    assert lies_datum("gestern") is None
    morgen = datetime.now() + timedelta(days=1)
    assert lies_datum(f"{morgen:%d.%m.%Y}") is None


def test_bewerbung_nachtragen_mit_altem_datum(config):
    alt = datetime.now() - timedelta(days=NACHFASS_TAGE + 1)
    dialog = FakeDialog(
        "neu",
        "Muster IT GmbH",
        "Admin (m/w/d)",
        f"{alt:%d.%m.%Y}",
        "mail",
        "jobs@muster.de",
        "0521 123",
        "Frau Meier",
        "fertig",
    )
    Eintraege(config, dialog).menue()

    db = BewerbungsDB(config.db_path)
    b = db.get_all_bewerbungen()[0]
    assert (b["unternehmen"], b["kanal"], b["empfaenger"]) == (
        "Muster IT GmbH",
        "email",
        "jobs@muster.de",
    )
    assert b["agent_self_score"] is None  # verfälscht die Passungs-Statistik nicht
    assert datetime.fromisoformat(b["datum_gesendet"]).date() == alt.date()
    assert db.nachfass_kandidaten(NACHFASS_TAGE)[0]["id"] == b["id"]


def test_ungueltige_mail_wird_nochmal_gefragt(config):
    dialog = FakeDialog(
        "neu", "Firma", "Pos", "", "mail", "keine-mail", "a@b.de", "", "", "fertig"
    )
    Eintraege(config, dialog).menue()
    assert (
        BewerbungsDB(config.db_path).get_all_bewerbungen()[0]["empfaenger"] == "a@b.de"
    )


def test_status_und_notizen_per_nummer_und_name(config):
    db = BewerbungsDB(config.db_path)
    db.insert_bewerbung("Alpha GmbH", position="Dev")
    beta = db.insert_bewerbung("Beta AG", position="Support")

    Eintraege(
        config, FakeDialog("beta", "notiz", "Telefonat mit Hr. X", "fertig")
    ).menue()
    Eintraege(
        config, FakeDialog("1", "einladung", "03.12. 10 Uhr", "fertig")
    ).menue()  # neueste zuerst → Beta

    b = db.get_bewerbung(beta)
    assert b["status"] == "einladung"
    notizen = b["notiz"].splitlines()
    assert notizen[0].endswith("Telefonat mit Hr. X")
    assert notizen[1].endswith("Einladung: 03.12. 10 Uhr")
    assert "Telefonat mit Hr. X" in uebersicht(config)


def test_zurueckziehen_und_wieder_oeffnen(config):
    db = BewerbungsDB(config.db_path)
    bid = db.insert_bewerbung("Gamma GmbH", position="Dev")

    Eintraege(config, FakeDialog("1", "zurueckgezogen", "fertig")).menue()
    assert db.get_bewerbung(bid)["status"] == "zurueckgezogen"
    assert "↩️" in alle_bewerbungen(config)
    assert db.nachfass_kandidaten(0) == []

    Eintraege(config, FakeDialog("1", "offen", "fertig")).menue()
    assert db.get_bewerbung(bid)["status"] == "gesendet"


def test_unbekannte_firma(config):
    dialog = FakeDialog("Gibtsnicht")
    Eintraege(config, dialog).menue()
    assert "Keine Bewerbung" in dialog.text


def test_warnung_bei_schon_beworben(config):
    db = BewerbungsDB(config.db_path)
    db.insert_bewerbung("Delta GmbH", position="Dev")
    Eintraege(config, FakeDialog("neu", "Delta", "n")).menue()
    assert len(db.get_all_bewerbungen()) == 1
