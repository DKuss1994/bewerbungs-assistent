import sqlite3
from datetime import date

from src.sicherung import sichere_datenbank


def test_datenbank_einmal_am_tag_gesichert_alte_geloescht(tmp_path):
    db = tmp_path / "bewerbungen.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE t (x)")
        conn.execute("INSERT INTO t VALUES (42)")
    ordner = tmp_path / "sicherungen"
    ordner.mkdir()
    for tag in ("2026-01-01", "2026-01-02", "2026-01-03"):
        (ordner / f"bewerbungen-{tag}.db").write_text("alt")

    neu = sichere_datenbank(db, ordner, behalten=3)

    assert neu.name == f"bewerbungen-{date.today().isoformat()}.db"
    with sqlite3.connect(neu) as conn:
        assert conn.execute("SELECT x FROM t").fetchone() == (42,)
    assert sorted(p.name for p in ordner.iterdir()) == [
        "bewerbungen-2026-01-02.db",
        "bewerbungen-2026-01-03.db",
        neu.name,
    ]
    assert sichere_datenbank(db, ordner, behalten=3) is None  # heute schon


def test_ohne_datenbank_keine_sicherung(tmp_path):
    assert sichere_datenbank(tmp_path / "fehlt.db", tmp_path / "s") is None
    assert not (tmp_path / "s").exists()
