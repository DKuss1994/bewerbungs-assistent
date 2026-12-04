import json

import pytest

from src.lebenslauf_pflege import LebenslaufPflege, als_html, als_text
from src.resume_builder import ResumeBuilder
from tests.conftest import TEMPLATE_HTML, FakeDialog


def lies(config, name):
    return json.loads((config.data_dir / name).read_text(encoding="utf-8"))


def pflege(config, *antworten):
    dialog = FakeDialog(*antworten)
    return LebenslaufPflege(config, dialog), dialog


def test_skill_hinzufuegen_neue_kategorie_und_doppelte(config):
    _ = config.profil  # Cache füllen – muss danach neu geladen werden
    p, dialog = pflege(config, "neu", "1", "Docker, java 17+", "neu", "Tools", "Jira")
    p.skills()

    skills = lies(config, "profil.json")["skills"]
    assert skills["Programmierung"][-1] == "Docker"
    assert skills["Tools"] == ["Jira"]
    assert "Steht schon drin: java 17+" in dialog.text
    assert config.profil["skills"]["Tools"] == ["Jira"]
    assert (config.data_dir / "profil.json.bak").exists()


def test_skill_entfernen_leert_kategorie(config):
    p, _ = pflege(config, "weg", "3", "1", "weg", "1", "1,3")
    p.skills()
    skills = lies(config, "profil.json")["skills"]
    assert "Netzwerk" not in skills
    assert skills["Programmierung"] == ["Python"]


def test_projekt_anlegen_aendern_loeschen(config):
    pflege(
        config,
        "neu",
        "Mein Tool",
        "Python, Docker",
        "Ein Werkzeug.",
        "https://github.com/x/tool",
        "",
    )[0].projekte()
    projekte = lies(config, "projekte.json")
    neu = projekte[-1]
    assert neu["id"] == "mein-tool"
    assert neu["tags"] == ["python", "docker"]
    assert neu["link_text"] == "Code auf GitHub"

    pflege(config, "aendern", "4", "beschreibung", "Besser beschrieben.")[0].projekte()
    assert lies(config, "projekte.json")[-1]["beschreibung"] == "Besser beschrieben."

    pflege(config, "loeschen", "4", "j")[0].projekte()
    assert [p["id"] for p in lies(config, "projekte.json")] == [
        "backend",
        "linux",
        "app",
    ]


def test_neues_projekt_wird_fuer_passende_stelle_gewaehlt(config):
    pflege(config, "neu", "Kubi", "Kubernetes", "Cluster.", "", "kubernetes")[
        0
    ].projekte()
    gewaehlt = ResumeBuilder(config).waehle_projekte("Wir nutzen Kubernetes.")
    assert gewaehlt[0]["name"] == "Kubi"


def test_profiltext_mit_absaetzen(config):
    p, _ = pflege(
        config, "itsupport", "profil", "Absatz 1\n\nAbsatz 2", "untertitel", "Admin"
    )
    p.profiltext()
    eintrag = lies(config, "profiltexte.json")["itsupport"]
    assert eintrag["profil"] == "Absatz 1<br><br>Absatz 2"
    assert eintrag["subtitle"] == "Admin"
    assert als_text(als_html("a\nb")) == "a\nb"


def test_vorlage_ohne_marker_wird_abgelehnt(config, tmp_path):
    kaputt = tmp_path / "neu.html"
    kaputt.write_text("<html>ohne Marker</html>", encoding="utf-8")
    p, dialog = pflege(config, "ersetzen", str(kaputt))
    p.vorlage()
    assert "fehlen Marker" in dialog.text
    assert config.html_template.read_text(encoding="utf-8") == TEMPLATE_HTML

    gut = tmp_path / "gut.html"
    gut.write_text(TEMPLATE_HTML.replace("<body>", "<body>NEU"), encoding="utf-8")
    pflege(config, "ersetzen", str(gut))[0].vorlage()
    assert "NEU" in config.html_template.read_text(encoding="utf-8")


def test_foto_ersetzen_mit_anderer_endung(config, tmp_path):
    config.html_template.write_text(
        TEMPLATE_HTML.replace("<body>", '<body><img src="ich.jpg" alt="x">'),
        encoding="utf-8",
    )
    (config.html_template.parent / "ich.jpg").write_bytes(b"alt")
    foto = tmp_path / "neu.png"
    foto.write_bytes(b"png")

    pflege(config, str(foto))[0].foto()

    assert (config.html_template.parent / "ich.png").read_bytes() == b"png"
    assert 'src="ich.png"' in config.html_template.read_text(encoding="utf-8")


def test_vorschau_als_pdf(config):
    pytest.importorskip("weasyprint")
    p, dialog = pflege(config, "itsupport")
    p.vorschau()
    assert dialog.geoeffnet[0].name == "Lebenslauf_Vorschau_itsupport.pdf"
    assert dialog.geoeffnet[0].exists()


def test_menue_springt_in_bereiche(config):
    p, dialog = pflege(config, "sk", "zurueck", "fertig")
    p.menue()
    assert "Skills im Lebenslauf" in dialog.text
