"""Zeugnisse und Zertifikate verwalten – auch per Chat.

Die Anlagen sind PDFs in data/zeugnisse/ und data/zertifikate/ (die Ordner
dürfen identisch sein). Ein neues Zeugnis schickt man einzeln als PDF oder
Foto; es wird hinten an die gemeinsame Datei angehängt, damit der Bewerbung
weiter nur eine Datei beiliegt. Vor jeder Änderung bleibt die alte Fassung
als <name>.pdf.bak liegen."""

import re
import shutil
from pathlib import Path
from typing import List, Optional

from src.config import AppConfig
from src.dialog import Dialog, waehle
from src.kompetenz_pflege import frage_beleg
from src.kompetenzen import KompetenzenDB
from src.sicherung import schreibe, sichere

BILDER = (".jpg", ".jpeg", ".png")
GROSS_MB = 10  # ab dieser Gesamtgröße lehnen manche Postfächer Mails ab
VORSCHAU_ZEICHEN = 50  # Textanfang je Seite, damit man Seiten wiedererkennt
VORSCHAU_BREITE = 160  # Pixel je Seite im Übersichtsbild


def sammle_anlagen(config: AppConfig) -> List[Path]:
    """Zeugnisse + Zertifikate – jede Datei nur einmal, auch wenn beide
    Ordner (z.B. per Symlink) auf dasselbe Verzeichnis zeigen."""
    gesehen, anlagen = set(), []
    for ordner in (config.zeugnisse_ordner, config.zertifikate_ordner):
        for pfad in sorted(ordner.glob("*.pdf")):
            if pfad.resolve() not in gesehen:
                gesehen.add(pfad.resolve())
                anlagen.append(pfad)
    return anlagen


def bild_als_pdf(bild: Path, ziel: Path) -> None:
    """Foto (z.B. vom Handy abfotografiertes Zeugnis) → eine A4-Seite."""
    from weasyprint import HTML

    HTML(
        string="<style>@page { size: A4; margin: 10mm; }"
        "img { display: block; margin: auto; max-width: 100%; max-height: 277mm; }"
        f'</style><img src="{bild.resolve().as_uri()}">'
    ).write_pdf(ziel)


def seiten(pfad: Path) -> int:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pfad.read_bytes())
    try:
        return len(pdf)
    finally:
        pdf.close()


def haenge_an(ziel: Path, neu: Path) -> int:
    """Hängt alle Seiten von `neu` hinten an `ziel` an. Rückgabe: Seiten gesamt."""
    import pypdfium2 as pdfium

    # aus Bytes öffnen: so ist die Datei beim Überschreiben nicht gesperrt
    dokument = pdfium.PdfDocument(ziel.read_bytes())
    dazu = pdfium.PdfDocument(neu.read_bytes())
    try:
        dokument.import_pages(dazu)
        anzahl = len(dokument)
        schreibe(ziel, _als_bytes(dokument))
    finally:
        dazu.close()
        dokument.close()
    return anzahl


def entferne_seiten(pfad: Path, nummern: List[int]) -> int:
    """Löscht Seiten (1-basiert). Rückgabe: verbleibende Seiten."""
    import pypdfium2 as pdfium

    dokument = pdfium.PdfDocument(pfad.read_bytes())
    try:
        for nummer in sorted(set(nummern), reverse=True):  # hinten anfangen
            dokument.del_page(nummer - 1)
        anzahl = len(dokument)
        schreibe(pfad, _als_bytes(dokument))
    finally:
        dokument.close()
    return anzahl


def seiten_vorschau(pfad: Path) -> List[str]:
    """Textanfang jeder Seite – Scans haben keinen Text."""
    import pypdfium2 as pdfium

    dokument = pdfium.PdfDocument(pfad.read_bytes())
    zeilen = []
    try:
        for i in range(len(dokument)):
            seite = dokument[i]
            text = seite.get_textpage().get_text_range()
            text = " ".join(text.split())[:VORSCHAU_ZEICHEN]
            zeilen.append(f"   S. {i + 1}: {text or '(Scan, kein Text)'}")
    finally:
        dokument.close()
    return zeilen


def uebersichtsbild(pfad: Path, ziel: Path, spalten: int = 6) -> Path:
    """Alle Seiten klein nebeneinander, mit Seitenzahl – so findet man in
    gescannten Zeugnissen die richtige Seite."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw, ImageFont

    dokument = pdfium.PdfDocument(pfad.read_bytes())
    try:
        bilder = [
            dokument[i].render(scale=VORSCHAU_BREITE / dokument[i].get_width()).to_pil()
            for i in range(len(dokument))
        ]
    finally:
        dokument.close()
    hoehe = max(b.height for b in bilder)
    zeilen = -(-len(bilder) // spalten)  # aufrunden
    blatt = Image.new(
        "RGB", (spalten * (VORSCHAU_BREITE + 10), zeilen * (hoehe + 10)), "white"
    )
    zeichne = ImageDraw.Draw(blatt)
    schrift = ImageFont.load_default(size=16)
    for i, bild in enumerate(bilder):
        x = (i % spalten) * (VORSCHAU_BREITE + 10) + 5
        y = (i // spalten) * (hoehe + 10) + 5
        blatt.paste(bild, (x, y))
        zeichne.rectangle([x, y, x + 34, y + 22], fill="black")
        zeichne.text((x + 6, y + 2), str(i + 1), fill="white", font=schrift)
    blatt.save(ziel)
    return ziel


def lies_seitenangabe(text: str, anzahl: int) -> Optional[List[int]]:
    """„3“, „3-5“, „2, 7“ → Seitennummern; None, wenn etwas nicht passt."""
    nummern: List[int] = []
    for teil in re.split(r"[,\s]+", text.strip()):
        if not teil:
            continue
        treffer = re.fullmatch(r"(\d+)(?:-(\d+))?", teil)
        if not treffer:
            return None
        von = int(treffer.group(1))
        bis = int(treffer.group(2) or von)
        if not 1 <= von <= bis <= anzahl:
            return None
        nummern += range(von, bis + 1)
    return nummern or None


def _als_bytes(dokument) -> bytes:
    import io

    puffer = io.BytesIO()
    dokument.save(puffer)
    return puffer.getvalue()


def _mb(pfad: Path) -> float:
    return pfad.stat().st_size / 1_000_000


class Anlagen:
    def __init__(self, config: AppConfig, dialog: Dialog):
        self.config = config
        self.dialog = dialog

    def liste(self) -> str:
        anlagen = sammle_anlagen(self.config)
        if not anlagen:
            return "📎 Noch keine Anlagen (data/zeugnisse/, data/zertifikate/)."
        zeilen = ["📎 Anlagen, die jeder Bewerbung beiliegen:"]
        for i, pfad in enumerate(anlagen, 1):
            zeilen.append(
                f"   {i}. {pfad.name} – {seiten(pfad)} Seiten, {_mb(pfad):.1f} MB"
            )
        gesamt = sum(_mb(p) for p in anlagen)
        if gesamt > GROSS_MB:
            zeilen.append(
                f"⚠️ Zusammen {gesamt:.1f} MB – manche Postfächer nehmen "
                f"nur Mails bis etwa {GROSS_MB} MB an."
            )
        return "\n".join(zeilen)

    def menue(self) -> None:
        while True:
            self.dialog.zeige(self.liste())
            wahl = waehle(
                self.dialog,
                "\nWas tun? [hinzufuegen] Zeugnis/Zertifikat anhängen / "
                "[seiten] Seiten entfernen / [loeschen] Datei löschen / "
                "[zeigen] Dateien schicken / [fertig]: ",
                ["hinzufuegen", "seiten", "loeschen", "zeigen", "fertig"],
            )
            if wahl in (None, "fertig"):
                return
            if wahl == "hinzufuegen":
                self.hinzufuegen()
            elif wahl == "seiten":
                self.seiten_entfernen()
            elif wahl == "loeschen":
                self.loeschen()
            elif wahl == "zeigen":
                self.dialog.zeige_dateien(sammle_anlagen(self.config))

    # ---------- HINZUFÜGEN ----------
    def hinzufuegen(self) -> None:
        datei = self.dialog.frage_datei(
            "📄 Schick mir das neue Zeugnis/Zertifikat als PDF oder Foto."
        )
        if datei is None:
            return
        endung = datei.suffix.lower()
        if endung not in (".pdf", *BILDER):
            self.dialog.zeige("❌ Bitte als PDF oder Foto (JPG/PNG) schicken.")
            return
        neu = datei
        if endung in BILDER:
            neu = self.config.preview_ordner / f"{datei.stem}.pdf"
            neu.parent.mkdir(parents=True, exist_ok=True)
            bild_als_pdf(datei, neu)

        ziel = self._waehle_ziel()
        if ziel is None:
            return
        if ziel == "neu":
            if not self._als_neue_datei(neu, datei):
                return
        else:
            anzahl = haenge_an(ziel, neu)
            self.dialog.zeige(
                f"✅ Angehängt an {ziel.name} – jetzt {anzahl} Seiten, "
                f"{_mb(ziel):.1f} MB. (Alte Fassung: {ziel.name}.bak)"
            )
        frage_beleg(KompetenzenDB(self.config.db_path), self.dialog, neu)

    def _waehle_ziel(self):
        """Datei, an die angehängt wird – oder "neu" für eine eigene Datei."""
        anlagen = sammle_anlagen(self.config)
        if not anlagen:
            return "neu"
        if len(anlagen) == 1:
            wahl = waehle(
                self.dialog,
                f"An {anlagen[0].name} hinten anhängen? "
                "[j]a / [neu] als eigene Datei: ",
                ["j", "neu"],
            )
            return {"j": anlagen[0], "neu": "neu"}.get(wahl)
        nummern = [str(i) for i in range(1, len(anlagen) + 1)]
        wahl = waehle(
            self.dialog,
            "An welche Datei hinten anhängen? Nummer oder [neu] als eigene Datei: ",
            nummern + ["neu"],
        )
        if wahl is None or wahl == "neu":
            return wahl
        return anlagen[int(wahl) - 1]

    def _als_neue_datei(self, neu: Path, original: Path) -> bool:
        ordner = self.config.zeugnisse_ordner
        if ordner.resolve() != self.config.zertifikate_ordner.resolve():
            wahl = waehle(
                self.dialog,
                "Ist es ein [zeugnis] oder ein [zertifikat]? ",
                ["zeugnis", "zertifikat"],
            )
            if wahl is None:
                return False
            if wahl == "zertifikat":
                ordner = self.config.zertifikate_ordner
        name = self.dialog.frage(f"Dateiname [{original.stem}] (leer = übernehmen): ")
        if name is None:
            return False
        name = re.sub(r"[^\w.+-]+", "_", name.strip() or original.stem)
        ziel = ordner / f"{name.removesuffix('.pdf')}.pdf"
        if ziel.exists():
            self.dialog.zeige(f"❌ {ziel.name} gibt es schon – anderen Namen wählen.")
            return False
        ordner.mkdir(parents=True, exist_ok=True)
        shutil.copy2(neu, ziel)
        self.dialog.zeige(f"✅ Gespeichert als {ziel.name} ({seiten(ziel)} Seiten).")
        return True

    # ---------- ENTFERNEN ----------
    def _waehle_datei(self, wozu: str) -> Optional[Path]:
        anlagen = sammle_anlagen(self.config)
        if not anlagen:
            self.dialog.zeige("📎 Keine Anlagen vorhanden.")
            return None
        if len(anlagen) == 1:
            return anlagen[0]
        nummern = [str(i) for i in range(1, len(anlagen) + 1)]
        wahl = waehle(self.dialog, f"Welche Datei {wozu}? Nummer: ", nummern)
        return anlagen[int(wahl) - 1] if wahl else None

    def seiten_entfernen(self) -> None:
        pfad = self._waehle_datei("bearbeiten")
        if pfad is None:
            return
        anzahl = seiten(pfad)
        vorschau = seiten_vorschau(pfad)
        if all(z.endswith("(Scan, kein Text)") for z in vorschau):
            vorschau = ["   (gescannt – Seitenzahlen siehe Übersichtsbild)"]
        self.dialog.zeige(f"📄 {pfad.name} – {anzahl} Seiten:\n" + "\n".join(vorschau))
        bild = self.config.preview_ordner / f"Seiten_{pfad.stem}.png"
        bild.parent.mkdir(parents=True, exist_ok=True)
        self.dialog.zeige_dateien([uebersichtsbild(pfad, bild)])
        antwort = self.dialog.frage(
            "Welche Seiten entfernen? z.B. 3 oder 3-5 oder 2,7 (leer = keine): "
        )
        if not antwort:
            return
        nummern = lies_seitenangabe(antwort, anzahl)
        if nummern is None:
            self.dialog.zeige(f"❌ Seiten von 1 bis {anzahl} angeben, z.B. 3-5.")
            return
        if len(set(nummern)) >= anzahl:
            self.dialog.zeige("❌ Das wären alle Seiten – dafür [loeschen] nehmen.")
            return
        liste = ", ".join(map(str, sorted(set(nummern))))
        if (
            waehle(
                self.dialog, f"Seite(n) {liste} wirklich entfernen? [j/n]: ", ["j", "n"]
            )
            != "j"
        ):
            return
        rest = entferne_seiten(pfad, nummern)
        self.dialog.zeige(
            f"✅ Entfernt – {pfad.name} hat jetzt {rest} Seiten. "
            f"(Alte Fassung: {pfad.name}.bak)"
        )

    def loeschen(self) -> None:
        pfad = self._waehle_datei("löschen")
        if pfad is None:
            return
        if (
            waehle(self.dialog, f"{pfad.name} wirklich löschen? [j/n]: ", ["j", "n"])
            != "j"
        ):
            return
        sichere(pfad.resolve())
        pfad.unlink()
        self.dialog.zeige(f"🗑️ {pfad.name} gelöscht (Sicherung: {pfad.name}.bak).")
