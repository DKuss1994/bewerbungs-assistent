import base64

import pytest

from src.anlagen import (
    Anlagen,
    bild_als_pdf,
    entferne_seiten,
    haenge_an,
    lies_seitenangabe,
    sammle_anlagen,
    seiten,
)
from tests.conftest import FakeDialog

pdfium = pytest.importorskip("pypdfium2")

# 1×1-Pixel-PNG
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg=="
)


def mache_pdf(pfad, anzahl):
    pdf = pdfium.PdfDocument.new()
    for _ in range(anzahl):
        pdf.new_page(595, 842)
    pdf.save(str(pfad))
    pdf.close()
    return pfad


@pytest.fixture
def ordner(config):
    """Wie beim echten Nutzer: beide Ordner zeigen auf dasselbe Verzeichnis."""
    echt = config.base_dir / "anlagen"
    echt.mkdir()
    config.data_dir.joinpath("zeugnisse").symlink_to(echt)
    config.data_dir.joinpath("zertifikate").symlink_to(echt)
    return echt


def test_seitenangabe():
    assert lies_seitenangabe("3", 5) == [3]
    assert lies_seitenangabe("2-4, 5", 5) == [2, 3, 4, 5]
    assert lies_seitenangabe("6", 5) is None
    assert lies_seitenangabe("drei", 5) is None
    assert lies_seitenangabe("", 5) is None


def test_anhaengen_und_seiten_entfernen_mit_sicherung(tmp_path):
    ziel = mache_pdf(tmp_path / "alle.pdf", 3)
    neu = mache_pdf(tmp_path / "neu.pdf", 2)

    assert haenge_an(ziel, neu) == 5
    assert seiten(ziel) == 5
    assert seiten(tmp_path / "alle.pdf.bak") == 3  # alte Fassung bleibt

    assert entferne_seiten(ziel, [1, 4, 5]) == 2
    assert seiten(ziel) == 2


def test_neues_zeugnis_wird_an_gemeinsame_datei_gehaengt(config, ordner, tmp_path):
    mache_pdf(ordner / "Zeugnisse.pdf", 4)
    neu = mache_pdf(tmp_path / "Zeugnis_neu.pdf", 1)
    dialog = FakeDialog(str(neu), "j")

    Anlagen(config, dialog).hinzufuegen()

    assert seiten(ordner / "Zeugnisse.pdf") == 5
    assert [p.name for p in sammle_anlagen(config)] == ["Zeugnisse.pdf"]
    assert "jetzt 5 Seiten" in dialog.text


def test_foto_wird_zur_pdf_seite(config, ordner, tmp_path):
    pytest.importorskip("weasyprint")
    mache_pdf(ordner / "Zeugnisse.pdf", 2)
    foto = tmp_path / "zeugnis.png"
    foto.write_bytes(PNG)

    Anlagen(config, FakeDialog(str(foto), "j")).hinzufuegen()

    assert seiten(ordner / "Zeugnisse.pdf") == 3


def test_als_eigene_datei_speichern(config, ordner, tmp_path):
    mache_pdf(ordner / "Zeugnisse.pdf", 2)
    neu = mache_pdf(tmp_path / "Zertifikat AWS.pdf", 1)

    Anlagen(config, FakeDialog(str(neu), "neu", "")).hinzufuegen()

    assert sorted(p.name for p in sammle_anlagen(config)) == [
        "Zertifikat_AWS.pdf",
        "Zeugnisse.pdf",
    ]


def test_falsche_datei_wird_abgelehnt(config, ordner, tmp_path):
    mache_pdf(ordner / "Zeugnisse.pdf", 2)
    text = tmp_path / "notiz.txt"
    text.write_text("x")
    dialog = FakeDialog(str(text))

    Anlagen(config, dialog).hinzufuegen()

    assert "PDF oder Foto" in dialog.text
    assert seiten(ordner / "Zeugnisse.pdf") == 2


def test_seiten_entfernen_fragt_nach_und_schuetzt_vor_allen(config, ordner):
    mache_pdf(ordner / "Zeugnisse.pdf", 3)

    Anlagen(config, FakeDialog("1-3")).seiten_entfernen()
    assert seiten(ordner / "Zeugnisse.pdf") == 3  # alle Seiten → abgelehnt

    Anlagen(config, FakeDialog("2", "n")).seiten_entfernen()
    assert seiten(ordner / "Zeugnisse.pdf") == 3  # nicht bestätigt

    dialog = FakeDialog("2", "j")
    Anlagen(config, dialog).seiten_entfernen()
    assert seiten(ordner / "Zeugnisse.pdf") == 2
    assert dialog.geoeffnet[0].suffix == ".png"  # Übersichtsbild der Seiten
    assert "gescannt" in dialog.text  # leere Seiten haben keinen Text


def test_loeschen_mit_sicherung(config, ordner):
    mache_pdf(ordner / "Alt.pdf", 1)
    mache_pdf(ordner / "Zeugnisse.pdf", 1)

    Anlagen(config, FakeDialog("1", "j")).loeschen()

    assert [p.name for p in sammle_anlagen(config)] == ["Zeugnisse.pdf"]
    assert (ordner / "Alt.pdf.bak").exists()


def test_liste_zeigt_seiten(config, ordner):
    mache_pdf(ordner / "Zeugnisse.pdf", 2)
    assert "Zeugnisse.pdf – 2 Seiten" in Anlagen(config, FakeDialog()).liste()
