from datetime import datetime, timedelta, timezone

from src.database import verbinde
from src.kompetenz_frage import KompetenzFrage
from src.kompetenz_pflege import KompetenzPflege, als_ja, frage_beleg, veraltet
from src.kompetenzen import KompetenzenDB, skill_aus_eingabe
from src.lebenslauf_pflege import LebenslaufPflege
from tests.conftest import FakeDialog


def test_skill_aus_eingabe():
    assert skill_aus_eingabe("docker, K8S") == ["Docker", "Kubernetes"]
    assert skill_aus_eingabe("active directory") == ["Active Directory"]
    assert skill_aus_eingabe("Blumenpflege") == []


def test_menue_aendert_level(config):
    db = KompetenzenDB(config.db_path)
    db.add_kompetenz("VPN", "lernend", "x")
    dialog = FakeDialog("vpn, firewall", "ja", "")
    KompetenzPflege(db, dialog).menue()
    assert db.hat_kompetenz("VPN") == db.hat_kompetenz("Firewall") == "ja"
    assert "📖 lernend: VPN" in dialog.ausgaben[0]


def test_lernend_veraltet_nach_einem_monat(config):
    db = KompetenzenDB(config.db_path)
    db.add_kompetenz("VPN", "lernend", "x")
    db.add_kompetenz("VLAN", "lernend", "x")
    alt = (datetime.now(timezone.utc) - timedelta(days=40)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    with verbinde(config.db_path) as conn:
        conn.execute(
            "UPDATE kompetenzen SET datum_erfasst = ? WHERE skill_name='VPN'", (alt,)
        )
        conn.commit()
    assert veraltet(db, ["VPN", "VLAN", "Java"]) == ["VPN"]

    KompetenzFrage(db).frage_veraltet(["VPN"], FakeDialog("lernend"))
    assert veraltet(db, ["VPN"]) == []  # „noch dabei“ → ein Monat Ruhe


def test_lebenslauf_skill_wird_kompetenz(config):
    db = KompetenzenDB(config.db_path)
    db.add_kompetenz("Docker", "lernend", "x")
    dialog = FakeDialog("neu", "1", "Docker, Bastelei", "zurueck")
    LebenslaufPflege(config, dialog).skills()
    assert db.hat_kompetenz("Docker") == "ja"
    assert "Auch als Kompetenz gemerkt: Docker" in dialog.text
    assert als_ja(db, ["Docker"], "x") == []  # schon ja


def test_zertifikat_belegt_kompetenz(config, tmp_path):
    db = KompetenzenDB(config.db_path)
    db.add_kompetenz("Azure", "lernend", "x")
    pdf = tmp_path / "AZ-900.pdf"
    pdf.write_bytes(b"kein echtes pdf")  # ohne Text → nur Knöpfe aus „lernend“
    dialog = FakeDialog("Azure")

    assert frage_beleg(db, dialog, pdf) == ["Azure"]
    assert dialog.fragen[0][1] == ["Azure"]
    assert db.get_kompetenz("Azure")["quelle"] == "zertifikat:AZ-900.pdf"
