from datetime import datetime, timedelta

from src.database import BewerbungsDB, verbinde
from src.kompetenzen import KompetenzenDB
from src.lernempfehlung import Lernempfehlung
from src.stellen import StellenDB
from tests.conftest import FakeDialog


def stelle(config, text, tage_alt=1, bewerbung_id=None):
    StellenDB(config.db_path)  # legt die Tabelle an
    datum = (datetime.now() - timedelta(days=tage_alt)).isoformat()
    with verbinde(config.db_path) as conn:
        conn.execute(
            "INSERT INTO stellen (quelle, ref, text, status, gefunden_am, bewerbung_id)"
            " VALUES ('ba', ?, ?, 'verworfen', ?, ?)",
            (f"{text}{datum}{bewerbung_id}", text, datum, bewerbung_id),
        )
        conn.commit()


def test_empfiehlt_haeufige_luecke_mit_lernweg(config):
    k = KompetenzenDB(config.db_path)
    k.add_kompetenz("Active Directory", "nein", "selbstauskunft")
    k.add_kompetenz("Linux", "ja", "profil")
    for i in range(6):
        stelle(config, f"Admin {i}: Active Directory und Linux")
    for i in range(4):
        stelle(config, f"Entwickler {i}: Linux")

    empfehlungen = Lernempfehlung(config).empfehlungen()

    assert [e.weg.id for e in empfehlungen] == ["windows-server"]
    assert empfehlungen[0].stellen == 6
    text = Lernempfehlung(config).bericht()
    assert "Active Directory ❌ (6×)" in text and "Zertifikat" in text


def test_seltene_und_alte_anforderungen_zaehlen_nicht(config):
    for i in range(4):  # zu selten
        stelle(config, f"Stelle {i}: Kubernetes")
    for i in range(10):  # zu alt
        stelle(config, f"Alt {i}: Azure", tage_alt=400)
    assert Lernempfehlung(config).empfehlungen() == []
    assert "Keine Lernempfehlung" in Lernempfehlung(config).bericht()


def test_bewerbungen_zaehlen_mit_aber_nicht_doppelt(config):
    db = BewerbungsDB(config.db_path)
    for i in range(5):
        bid = db.insert_bewerbung(f"F{i}", skills_gefordert=["Azure"])
        stelle(config, "Azure Cloud", bewerbung_id=bid)  # dieselbe Stelle
    empfehlung = Lernempfehlung(config).empfehlungen()[0]
    assert empfehlung.weg.id == "azure" and empfehlung.stellen == 5


def test_lernend_steht_unter_dranbleiben(config):
    KompetenzenDB(config.db_path).add_kompetenz("Firewall", "lernend", "x")
    for i in range(6):  # drei größere Lücken verdrängen Firewall aus den Top 3
        stelle(config, f"Stelle {i}: Firewall, Active Directory, IT-Sicherheit, Azure")
    text = Lernempfehlung(config).bericht()
    assert "Dranbleiben lohnt sich" in text and "Firewall (100 %)" in text


def test_start_setzt_lernend_und_nicht_blendet_aus(config):
    for i in range(6):
        stelle(config, f"Stelle {i}: Active Directory, IT-Sicherheit")
    k = KompetenzenDB(config.db_path)

    # Reihenfolge bei Gleichstand alphabetisch: IT-Sicherheit, dann Windows Server
    Lernempfehlung(config, FakeDialog("nicht", "start")).pruefe()

    assert k.hat_kompetenz("Active Directory") == "lernend"
    assert k.hat_kompetenz("IT-Security") is None
    assert [e.weg.id for e in Lernempfehlung(config).empfehlungen()] == [
        "windows-server"
    ]
