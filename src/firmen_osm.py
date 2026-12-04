"""IT-Firmen in der Nähe aus OpenStreetMap – für Initiativbewerbungen.

Ohne Anmeldung und kostenlos: Nominatim macht aus der PLZ Koordinaten, die
Overpass-Schnittstelle liefert Einträge wie „IT-Firma“ (office=it),
Software- und Telekommunikationsfirmen und Computer-Service-Läden im Umkreis.
Die Abdeckung ist lückenhaft, aber Systemhäuser sind oft eingetragen."""

import math
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import requests

NOMINATIM = "https://nominatim.openstreetmap.org/search"
OVERPASS = "https://overpass-api.de/api/interpreter"
# Der Hauptserver ist oft überlastet (502/504) – dann der Reihe nach diese
OVERPASS_SPIEGEL = [
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
# Die Dienste verlangen eine Kennung – bewusst ohne persönliche Daten
KOPFZEILEN = {"User-Agent": "bewerbungs-agent (lokales Bewerbungswerkzeug)"}

ARTEN = {
    "it": "IT-Firma",
    "software": "Softwarefirma",
    "telecommunication": "Telekommunikation",
    "computer": "Computer-Service",
}
ABFRAGE = """[out:json][timeout:60];
(
  nwr["office"~"^(it|software|telecommunication)$"](around:{m},{lat},{lon});
  nwr["shop"="computer"](around:{m},{lat},{lon});
);
out center tags;"""


@dataclass
class Firma:
    name: str
    ort: str = ""
    km: Optional[int] = None
    webseite: str = ""
    email: str = ""
    hinweis: str = ""  # warum sie in Frage kommt
    quelle: str = "osm"


def entfernung_km(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    """Luftlinie zwischen zwei (Breite, Länge)-Punkten."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371 * 2 * math.asin(math.sqrt(h))


def _webseite(url: str) -> str:
    if url and not url.startswith(("http://", "https://")):
        return "https://" + url
    return url


class OsmFirmen:
    def __init__(self, hole: Optional[Callable[[str, dict], object]] = None):
        """hole(url, parameter): ersetzt in Tests die HTTP-Anfrage."""
        self._hole = hole or self._anfrage

    @staticmethod
    def _anfrage(url: str, parameter: dict):
        if url in (OVERPASS, *OVERPASS_SPIEGEL):  # Overpass möchte die Abfrage per POST
            antwort = requests.post(url, data=parameter, headers=KOPFZEILEN, timeout=90)
        else:
            antwort = requests.get(
                url, params=parameter, headers=KOPFZEILEN, timeout=30
            )
        antwort.raise_for_status()
        return antwort.json()

    def koordinaten(self, plz: str) -> Optional[Tuple[float, float]]:
        treffer = self._hole(
            NOMINATIM,
            {"postalcode": plz, "country": "de", "format": "json", "limit": 1},
        )
        if not treffer:
            return None
        return float(treffer[0]["lat"]), float(treffer[0]["lon"])

    def _overpass(self, abfrage: dict):
        """Fragt die Overpass-Server der Reihe nach, bis einer antwortet."""
        fehler: Exception = requests.RequestException("kein Server")
        for url in (OVERPASS, *OVERPASS_SPIEGEL):
            try:
                return self._hole(url, abfrage)
            except (requests.RequestException, ValueError) as e:
                fehler = e
        raise fehler

    def suche(self, plz: str, km: int) -> List[Firma]:
        """IT-Firmen im Umkreis von `km` um die PLZ, nächste zuerst.
        Wirft requests.RequestException, wenn OpenStreetMap nicht antwortet."""
        mitte = self.koordinaten(plz)
        if not mitte:
            return []
        abfrage = {"data": ABFRAGE.format(m=km * 1000, lat=mitte[0], lon=mitte[1])}
        daten = self._overpass(abfrage)
        firmen = {}
        for e in daten.get("elements", []):
            tags = e.get("tags", {})
            name = tags.get("name", "").strip()
            punkt = e.get("center") or e
            if not name or "lat" not in punkt:
                continue
            art = tags.get("office") or tags.get("shop", "")
            firma = Firma(
                name=name,
                ort=tags.get("addr:city", ""),
                km=round(entfernung_km(mitte, (punkt["lat"], punkt["lon"]))),
                webseite=_webseite(
                    tags.get("website") or tags.get("contact:website") or ""
                ),
                email=tags.get("email") or tags.get("contact:email") or "",
                hinweis=f"OpenStreetMap: {ARTEN.get(art, art)}",
            )
            firmen.setdefault(name.lower(), firma)  # Gebäude + Punkt doppelt
        return sorted(firmen.values(), key=lambda f: f.km)
