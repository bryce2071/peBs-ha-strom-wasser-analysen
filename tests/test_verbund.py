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


def test_claude_hakt_hinweis_ab():
    """Ab 1.27.0: Dienst eintrag_erledigt – Claude hakt einen nicht abgeschlossenen Hinweis ab (Zustand „erledigt“,
    von claude); „Rückgängig“ stellt ihn wie davor (auch „zu prüfen“ mit Notiz), nur solange er so steht. Jede
    Änderung geht an die Zentrale."""
    import functools

    from custom_components.pebs_strom_wasser import hinweise, ordnung

    gemeldet: list[str] = []

    async def rechnen(grund, holen=True):
        assert not holen

    async def melden(hid, status):
        return None

    erledigen = _methode("async_eintrag_erledigt")
    ersetzen = _methode("_antwort_ersetzen")
    for f in (erledigen, ersetzen):
        f.__globals__.update(hinweise=hinweise, ordnung=ordnung, dt_util=SimpleNamespace(
            now=lambda: __import__("datetime").datetime(2026, 12, 27, 18, 0)))
    erg = {"hinweise": [{"id": "strom_abschlag:x", "titel": "Abschlag zu niedrig"},
                        {"id": "wasser_zaehler", "titel": "Zähler ablesen"}]}
    u = SimpleNamespace(daten={"antworten": {"wasser_zaehler": {"status": "zu_pruefen", "notiz": "liegt im Keller",
                                                                "zeit": "2026-12-01T10:00:00", "von": "hand"}}},
                        ergebnis=erg, async_aktualisieren=rechnen, _verbund_melden=melden, _heute=lambda: "2026-12-27",
                        hass=SimpleNamespace(async_create_task=lambda c: (gemeldet.append("plan"), c.close())))
    u._antwort_ersetzen = functools.partial(ersetzen, u)
    los = lambda **d: asyncio.run(erledigen(u, **d))  # noqa: E731
    a = u.daten["antworten"]

    r = los(ziel="hinweis:strom_abschlag:x", auftrag="f1", grund="Passt so, ist ok")
    assert r["ok"] and r["ziele"] == ["hinweis:strom_abschlag:x"] and "erledigt" in r["text"]
    neu = a["strom_abschlag:x"]
    assert (neu["status"], neu["von"], neu["auftrag"]) == ("erledigt", "claude", "f1") and "frueher" not in neu
    assert neu["notiz"] == "Von Claude abgehakt – deine Antwort: Passt so, ist ok"
    assert hinweise.stand(neu, "2026-12-27")["von"] == "claude" and gemeldet == ["plan"]  # an die Zentrale
    assert los(ziel="hinweis:strom_abschlag:x", auftrag="f2")["ziele"] == []  # schon abgeschlossen
    assert not los(ziel="hinweis:gibts_nicht")["ok"] and not los(ziel="vertrag:1")["ok"]

    # „zu prüfen“ mit Notiz → abhaken, Rückgängig stellt genau das wieder her
    assert los(ziel="hinweis:wasser_zaehler", auftrag="f3", grund="erledigt")["ok"]
    assert a["wasser_zaehler"]["notiz"].startswith("liegt im Keller\nVon Claude abgehakt")
    assert not los(ziel="hinweis:wasser_zaehler", auftrag="anders", rueckgaengig=True)["ok"]
    r = los(ziel="hinweis:wasser_zaehler", auftrag="f3", rueckgaengig=True, ziele=["hinweis:wasser_zaehler"])
    assert r["ok"] and a["wasser_zaehler"] == {"status": "zu_pruefen", "notiz": "liegt im Keller",
                                               "zeit": "2026-12-01T10:00:00", "von": "hand"}
    # ohne Antwort davor: Rückgängig = wieder offen
    assert los(ziel="hinweis:strom_abschlag:x", auftrag="f1", rueckgaengig=True)["ok"] and "strom_abschlag:x" not in a
    # von Hand geändert → nichts zurücknehmen
    los(ziel="hinweis:strom_abschlag:x", auftrag="f4")
    a["strom_abschlag:x"] = {"status": "ignoriert", "zeit": "2026-12-27T19:00:00", "von": "hand"}
    assert not los(ziel="hinweis:strom_abschlag:x", auftrag="f4", rueckgaengig=True)["ok"]
