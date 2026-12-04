import json

import requests

from src.database import BewerbungsDB
from src.firmen_osm import (
    NOMINATIM,
    OVERPASS,
    OVERPASS_SPIEGEL,
    Firma,
    OsmFirmen,
    entfernung_km,
)
from src.initiativ import FirmenDB, Initiativ, finde_bewerbungsadresse, ist_it_stelle
from src.stellen import StellenDB
from tests.conftest import FakeDialog
from tests.test_stellen import fund

MITTE = (52.0, 8.5)
OSM_ANTWORT = {
    "elements": [
        {
            "type": "node",
            "lat": 52.01,
            "lon": 8.5,
            "tags": {
                "office": "it",
                "name": "Systemhaus Nord GmbH",
                "addr:city": "Musterstadt",
                "website": "systemhaus-nord.example",
            },
        },
        {  # Gebäude mit Mittelpunkt, zweimal eingetragen
            "type": "way",
            "center": {"lat": 52.3, "lon": 8.5},
            "tags": {"shop": "computer", "name": "PC-Doktor", "email": "info@pc.de"},
        },
        {
            "type": "way",
            "center": {"lat": 52.3, "lon": 8.5},
            "tags": {"name": "PC-Doktor"},
        },
        {
            "type": "node",
            "lat": 52.0,
            "lon": 8.5,
            "tags": {"office": "it"},
        },  # ohne Name
    ]
}


def fake_osm(fehler=None):
    def hole(url, parameter):
        if fehler:
            raise fehler
        if url == NOMINATIM:
            return [{"lat": str(MITTE[0]), "lon": str(MITTE[1])}]
        assert url == OVERPASS and "around:30000" in parameter["data"]
        return OSM_ANTWORT

    return OsmFirmen(hole)


def schreibe_kriterien(config, **daten):
    werte = {"plz": "12345", "km_max": 30, "initiativ_anzahl": 5}
    werte.update(daten)
    (config.data_dir / "kriterien.json").write_text(json.dumps(werte))


class FakeAgent:
    def __init__(self, bewerbung_id):
        self.bewerbung_id = bewerbung_id
        self.aufrufe = []

    def bewerben(self, text, firma, position, email, link=None, art="stelle"):
        self.aufrufe.append((firma, position, email, link, art, text))
        return self.bewerbung_id


# ---------- OPENSTREETMAP ----------
def test_osm_firmen_mit_entfernung_ohne_doppelte():
    firmen = fake_osm().suche("12345", 30)
    assert [f.name for f in firmen] == ["Systemhaus Nord GmbH", "PC-Doktor"]
    nord, pc = firmen
    assert nord.km == 1 and nord.webseite == "https://systemhaus-nord.example"
    assert nord.hinweis == "OpenStreetMap: IT-Firma"
    assert pc.km == 33 and pc.email == "info@pc.de"


def test_overpass_ueberlastet_nimmt_spiegelserver():
    gefragt = []

    def hole(url, parameter):
        if url == NOMINATIM:
            return [{"lat": str(MITTE[0]), "lon": str(MITTE[1])}]
        gefragt.append(url)
        if url == OVERPASS:
            raise requests.HTTPError("502 Bad Gateway")
        return OSM_ANTWORT

    firmen = OsmFirmen(hole).suche("12345", 30)
    assert gefragt == [OVERPASS, OVERPASS_SPIEGEL[0]]
    assert len(firmen) == 2


def test_vorschlaege_nach_entfernung_jobboerse_nur_im_nahbereich_zuerst(config):
    db = FirmenDB(config.db_path)
    db.speichere(Firma("Weit AG", km=45, quelle="stellen"))
    db.speichere(Firma("Nah OSM", km=3))
    db.speichere(Firma("Mittel OSM", km=12))
    db.speichere(Firma("Nah Jobbörse", km=10, quelle="stellen"))
    namen = [f["name"] for f in db.vorschlaege(10, km_nah=15)]
    assert namen == ["Nah Jobbörse", "Nah OSM", "Mittel OSM", "Weit AG"]


def test_vorschlaege_software_vor_it_vor_laeden(config):
    db = FirmenDB(config.db_path)
    laden = "OpenStreetMap: Computer-Service"
    it = "OpenStreetMap: IT-Firma"
    db.speichere(Firma("PC-Laden", km=1, webseite="https://a.de", hinweis=laden))
    db.speichere(Firma("Ohne Kontakt IT", km=2, hinweis=it))
    db.speichere(Firma("Systemhaus", km=3, webseite="https://b.de", hinweis=it))
    db.speichere(Firma("Muster Software", km=9, email="x@y.de", hinweis=it))
    namen = [f["name"] for f in db.vorschlaege(10, km_nah=15)]
    assert namen == ["Muster Software", "Systemhaus", "Ohne Kontakt IT", "PC-Laden"]


def test_entfernung_km():
    assert round(entfernung_km((52.0, 8.5), (53.0, 8.5))) == 111


# ---------- E-MAIL VON DER WEBSEITE ----------
def test_bewerbungsadresse_von_karriereseite_bevorzugt():
    seiten = {
        "https://firma.example": '<a href="/karriere">Jobs</a> <a href="/team">Team</a>'
        '<a href="mailto:info@firma.example">info@firma.example</a>'
        '<img src="logo@2x.png">',
        "https://firma.example/karriere": "Bewerbungen an jobs (at) firma (dot) example",
    }
    besucht = []

    def lade(url):
        besucht.append(url)
        return seiten[url]

    assert (
        finde_bewerbungsadresse("https://firma.example", lade) == "jobs@firma.example"
    )
    assert "https://firma.example/team" not in besucht


def test_bewerbungsadresse_webseite_nicht_erreichbar():
    def lade(url):
        raise requests.ConnectionError("weg")

    assert finde_bewerbungsadresse("https://weg.example", lade) is None


# ---------- FIRMEN SAMMELN ----------
def test_ist_it_stelle():
    assert ist_it_stelle("IT-Support Mitarbeiter (m/w/d)")
    assert ist_it_stelle("Linux Administrator")
    assert not ist_it_stelle("Elektriker im Kundendienst")
    assert not ist_it_stelle("Digitalisierungsmanager")  # „it“ nur als Wort


def test_firmen_aus_stellen_und_osm_ohne_gesperrte(config):
    schreibe_kriterien(config, firmen_nicht=["Ausgeschlossen"])
    stellen = StellenDB(config.db_path)
    stellen.speichere(
        fund("1", firma="Muster GmbH", km=10),
        "verworfen",
        "",
        "Mail: bewerbung@muster.de",
    )
    stellen.speichere(
        fund("2", titel="Linux-Admin", firma="Muster GmbH", km=12), "ignoriert", ""
    )
    stellen.speichere(
        fund("3", titel="Elektriker", firma="Strom AG", km=5), "verworfen", ""
    )
    stellen.speichere(fund("4", firma="Weit weg AG", km=80), "verworfen", "")
    stellen.speichere(fund("5", firma="Ausgeschlossen GmbH", km=5), "verworfen", "")
    senior = fund("7", titel="Senior Cloud Engineer", firma="Nur Senior AG", km=5)
    stellen.speichere(senior, "verworfen", "")
    stellen.speichere(fund("6", firma="Schon beworben GmbH", km=5), "beworben", "")
    BewerbungsDB(config.db_path).insert_bewerbung(
        "Schon beworben GmbH", position="IT-Support"
    )

    dialog = FakeDialog("x")
    Initiativ(config, dialog, osm=fake_osm()).pruefe()

    firmen = {f["name"]: f for f in FirmenDB(config.db_path)._alle()}
    assert set(firmen) == {"Muster GmbH", "Systemhaus Nord GmbH", "PC-Doktor"}
    muster = firmen["Muster GmbH"]
    assert muster["email"] == "bewerbung@muster.de" and muster["quelle"] == "stellen"
    assert "IT-Support (m/w/d); Linux-Admin" in muster["hinweis"]
    # Jobbörse-Firmen zuerst: die erste Karte ist Muster GmbH
    assert dialog.ausgaben[2].startswith("🏢 Muster GmbH")


def test_osm_nicht_erreichbar_nur_jobboerse(config):
    schreibe_kriterien(config)
    StellenDB(config.db_path).speichere(fund("1", km=10), "verworfen", "")
    dialog = FakeDialog("x")
    Initiativ(config, dialog, osm=fake_osm(requests.ConnectionError())).pruefe()
    assert "OpenStreetMap nicht erreichbar" in dialog.text
    assert [f["name"] for f in FirmenDB(config.db_path)._alle()] == ["Muster GmbH"]


def test_ohne_kriterien_hinweis(config):
    dialog = FakeDialog()
    assert Initiativ(config, dialog, osm=fake_osm()).pruefe() == 0
    assert "kriterien.json" in dialog.text


# ---------- BEWERBEN ----------
def test_bewerben_sucht_adresse_und_merkt_status(config):
    schreibe_kriterien(config, initiativ_position="IT-Support")
    agent = FakeAgent(bewerbung_id=5)
    lade = lambda url: "Kontakt: karriere@systemhaus-nord.example"  # noqa: E731
    # Karte 1 (Systemhaus, mit Webseite): bewerben, Firma/Position/E-Mail
    # übernehmen; Karte 2 (PC-Doktor): ignorieren
    dialog = FakeDialog("b", "", "", "", "i")
    anzahl = Initiativ(config, dialog, osm=fake_osm(), agent=agent, lade=lade).pruefe()

    assert anzahl == 1
    firma, position, email, link, art, text = agent.aufrufe[0]
    assert (firma, position, email, art) == (
        "Systemhaus Nord GmbH",
        "IT-Support",
        "karriere@systemhaus-nord.example",
        "initiativ",
    )
    assert link == "https://systemhaus-nord.example" and "IT-Support" in text
    status = {f["name"]: f for f in FirmenDB(config.db_path)._alle()}
    assert status["Systemhaus Nord GmbH"]["status"] == "beworben"
    assert status["Systemhaus Nord GmbH"]["bewerbung_id"] == 5
    assert status["Systemhaus Nord GmbH"]["email"] == "karriere@systemhaus-nord.example"
    assert status["PC-Doktor"]["status"] == "ignoriert"

    # Beim nächsten Mal kommen beide nicht wieder
    dialog = FakeDialog()
    Initiativ(config, dialog, osm=fake_osm(), agent=agent, lade=lade).pruefe()
    assert "keine neuen Firmen" in dialog.text


def test_abgebrochen_und_spaeter(config):
    schreibe_kriterien(config)
    # Systemhaus: später; PC-Doktor: bewerben, aber abgebrochen
    dialog = FakeDialog("s", "b", "", "", "")
    Initiativ(config, dialog, osm=fake_osm(), agent=FakeAgent(None)).pruefe()
    status = {f["name"]: f["status"] for f in FirmenDB(config.db_path)._alle()}
    assert status == {
        "Systemhaus Nord GmbH": "vorgeschlagen",
        "PC-Doktor": "abgebrochen",
    }
