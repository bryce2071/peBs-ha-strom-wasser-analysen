"""peBs-Verbund (ab 1.20.0): Hinweise für die Zentrale – erfundene Daten."""

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from custom_components.pebs_strom_wasser import verbund

ERG = {
    "strom": {"aktuell": {"lieferant": "Stadtwerke  Musterstadt"}},
    "hinweise": [
        {"id": "strom_abschlag:stadtwerke", "bereich": "strom", "titel": "Abschlag zu niedrig", "text": "…",
         "schwere": "mittel", "frist": "2027-01-15"},
        {"id": "ordnung_doppelt", "bereich": "ordnung", "titel": "Paperless: Doppelte Tags (2)", "text": "…",
         "schwere": "mittel", "beispiele": [{"id": 41, "titel": "Muster"}, {"id": "x"}],
         "antwort": {"art": "erledigt", "zeit": "2026-12-20T10:00:00"}},
    ],
}


def test_eintraege():
    e = verbund.eintraege(ERG)
    assert e[0]["thema"] == "sw_strom" and e[0]["status"] == "offen" and e[0]["datum"] == "2027-01-15"
    assert e[0]["bezuege"] == ["haendler:stadtwerke musterstadt"]
    assert e[0]["link"] == {"karte": "custom:pebs-strom-wasser-karte", "parameter": {"pebs_hinweis": e[0]["id"]}}
    assert e[1]["bezuege"] == ["paperless:41"] and e[1]["status"] == "erledigt"
    assert e[1]["link"]["karte"] == "custom:pebs-paperless-ordnung-karte"
    assert e[1]["schluessel"] == verbund.wg_schluessel(verbund.QUELLE_NAME, "hinweis:ordnung_doppelt")
    assert verbund.status({"art": "ignorieren"}) == "ignoriert" and verbund.status({"art": "notiz"}) == "offen"


def test_dokument_orte():
    from custom_components.pebs_strom_wasser import auslesen

    assert set(auslesen.ARTEN) <= set(verbund.BEREICHE)
    belege = {"paperless:5": {"relevant": True, "beleg": {"arten": ["strom", "vertrag"], "lieferant": "Geheim"}},
              "paperless:6": {"relevant": True, "beleg": {"arten": ["vorsorge"]}},
              "paperless:7": {"relevant": False, "beleg": None}}
    t = verbund.dokument_orte(belege, ["paperless:5", "paperless:6", "paperless:7", "paperless:8", "dokument:d1"])
    assert [x["titel"] for x in t] == ["Strom · Rechnung", "Strom · Vertrag", "Erbe & Vorsorge"]
    assert t[0]["link"] == {"karte": "custom:pebs-strom-wasser-karte", "parameter": {"pebs_tab": "strom"}}
    assert t[2]["link"]["karte"] == "custom:pebs-vorsorge-karte" and "Geheim" not in str(t)


def _methode(name):
    """Eine Methode des Koordinators ohne Home Assistant (nur sie wird übersetzt)."""
    pfad = Path(verbund.__file__).with_name("koordinator.py")
    baum = ast.parse(pfad.read_text(encoding="utf-8"))
    knoten = next(n for n in ast.walk(baum) if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
    raum = {"verbund": verbund, "Any": Any}
    exec(compile(ast.Module([knoten], []), str(pfad), "exec"), raum)  # noqa: S102 – eigener Quelltext
    return raum[name]


def test_korrektur():
    """Ab 1.24.0: im peBs Assistenten zurücknehmen und wieder zählen."""
    from custom_components.pebs_strom_wasser import gesamt

    async def rechnen(_grund, holen=True):
        assert not holen

    daten = {"belege": {"paperless:5": {"relevant": True, "beleg": {"arten": ["strom"]}}}, "eingaben": {}}
    u = SimpleNamespace(daten=daten, async_aktualisieren=rechnen)
    los = lambda **d: asyncio.run(_methode("async_verbund_korrektur")(u, d))  # noqa: E731
    assert los(paperless_id=5)["posten"][0]["weg"] is False and los(paperless_id=6)["posten"] == []
    assert len(gesamt.belege_aus(daten)) == 1
    assert los(paperless_id=5, aktion="weg")["ok"] and gesamt.belege_aus(daten) == []
    assert los(paperless_id=5)["posten"][0]["weg"]
    assert los(paperless_id=5, aktion="zurueck")["ok"] and len(gesamt.belege_aus(daten)) == 1
    assert not los(paperless_id=6, aktion="weg")["ok"]
