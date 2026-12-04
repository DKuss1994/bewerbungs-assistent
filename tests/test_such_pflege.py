import json

from src.kriterien import Kriterien
from src.stellen import StellenDB, StellenSuche
from src.such_pflege import SuchPflege, begriffe_aus_eingabe
from tests.conftest import FakeDialog
from tests.test_stellen import FUELLTEXT, FakeBA, fund


def schreibe_kriterien(config, **daten):
    werte = {"plz": "12345", "suchbegriffe": ["IT-Support"], "km_max": 30}
    werte.update(daten)
    (config.data_dir / "kriterien.json").write_text(json.dumps(werte))


def lies_kriterien(config):
    return json.loads((config.data_dir / "kriterien.json").read_text())


def test_begriffe_aus_eingabe():
    assert begriffe_aus_eingabe(" Leitstelle ,  IT  Koordinator,, ") == [
        "Leitstelle",
        "IT Koordinator",
    ]


def test_ohne_kriterien_kein_menue(config):
    dialog = FakeDialog("neu")
    SuchPflege(config, dialog).menue()
    assert "einrichtung" in dialog.text and not dialog.fragen


def test_neu_ohne_doppelte_und_rest_bleibt(config):
    schreibe_kriterien(config, kommentar="bleibt")
    dialog = FakeDialog("neu", "Leitstelle, it-support, Leitstelle", "fertig")
    SuchPflege(config, dialog).menue()
    daten = lies_kriterien(config)
    assert daten["suchbegriffe"] == ["IT-Support", "Leitstelle"]
    assert daten["kommentar"] == "bleibt" and daten["km_max"] == 30
    assert (config.data_dir / "kriterien.json.bak").exists()
    assert "Hinzugefügt: Leitstelle" in dialog.text


def test_neu_warnt_vor_titel_ausschluss(config):
    schreibe_kriterien(config, titel_nicht=["Leitung"])
    dialog = FakeDialog("neu", "IT-Leitung", "")
    SuchPflege(config, dialog).menue()
    assert "IT-Leitung" in lies_kriterien(config)["suchbegriffe"]
    assert "sortiert der Agent aus" in dialog.text


def test_weg_entfernt_nach_nummer(config):
    schreibe_kriterien(config, suchbegriffe=["A-Begriff", "B-Begriff", "C-Begriff"])
    dialog = FakeDialog("weg", "1,3", "fertig")
    SuchPflege(config, dialog).menue()
    assert lies_kriterien(config)["suchbegriffe"] == ["B-Begriff"]


def test_weg_ungueltige_nummer_aendert_nichts(config):
    schreibe_kriterien(config)
    SuchPflege(config, FakeDialog("weg", "7", "fertig")).menue()
    assert lies_kriterien(config)["suchbegriffe"] == ["IT-Support"]


def test_uebersicht_zaehlt_je_suchbegriff(config):
    schreibe_kriterien(config, suchbegriffe=["IT-Support", "Systemadministrator"])
    k = Kriterien.laden(config)
    ba = FakeBA(
        [fund("1"), fund("2", titel="IT-Support Level 1", firma="Andere AG")],
        {"1": FUELLTEXT, "2": FUELLTEXT},
    )
    StellenSuche(config, k, ba).lauf()
    db = StellenDB(config.db_path)
    # ältere Stelle ohne gespeicherten Suchbegriff zählt über den Titel
    db.speichere(fund("3", titel="IT-Systemadministrator", firma="Alt"), "beworben", "")

    zahlen = db.zahlen_je_begriff(["IT-Support", "Systemadministrator"])
    assert zahlen["IT-Support"]["gefunden"] == 2  # FakeBA liefert bei jedem Begriff
    assert zahlen["Systemadministrator"] == {"gefunden": 1, "passend": 1, "beworben": 1}
    text = SuchPflege(config, FakeDialog()).uebersicht()
    assert "1. IT-Support  –  2 /" in text


def test_neuer_begriff_sucht_weiter_zurueck(config):
    ba = FakeBA([fund("1")], {"1": FUELLTEXT})
    k = Kriterien(plz="12345", suchbegriffe=["IT-Support"], km_max=30)
    StellenSuche(config, k, ba).lauf()
    k.suchbegriffe.append("Leitstelle")
    StellenSuche(config, k, ba).lauf()
    assert [(a[0], a[3]) for a in ba.anfragen[-2:]] == [
        ("IT-Support", 7),
        ("Leitstelle", 28),
    ]
