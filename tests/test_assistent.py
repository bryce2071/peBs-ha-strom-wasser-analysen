"""Hinweise und Vorsorge-Checkliste für „Zu entscheiden“ im peBs Assistenten (ab 2.3.0) – erfundene Einträge."""

from __future__ import annotations

import pytest

from custom_components.pebs_strom_wasser import assistent as assi
from custom_components.pebs_strom_wasser import auswertung
from custom_components.pebs_strom_wasser import hinweise as hs

HEUTE = "2027-01-01"
ZEIT = "2027-01-01T10:00:00+01:00"


def _ergebnis(antworten: dict | None = None) -> dict:
    hinweise = [
        {"id": "h1", "bereich": "strom", "titel": "Muster-Gutschrift prüfen", "schwere": "mittel", "text": "Text eins.",
         "ersparnis": 171, "erstmals": "2026-12-06",
         "quellen": [{"titel": "Musterquelle", "url": "https://example.org/a"}]},
        {"id": "h2", "bereich": "abgaben", "titel": "Musterbescheid fehlt", "schwere": "hoch", "text": "Text zwei.",
         "frist": "2027-01-14"},
    ]
    auswertung.antworten_anwenden(hinweise, antworten or {}, HEUTE)
    return {"hinweise": hinweise, "vorsorge": {"punkte": [
        {"id": "testament", "titel": "Testament", "status": "offen", "warum": "Darum.", "wie": "So.", "wichtig": True},
        {"id": "vollmacht", "titel": "Vorsorgevollmacht", "status": "gefunden", "warum": "", "wie": ""},
        {"id": "nachlass", "titel": "Digitaler Nachlass", "status": "nicht_relevant", "warum": "", "wie": ""},
    ]}}


def test_gruppen_offen_und_abgeschlossen():
    g = {x["key"]: x for x in assi.gruppen(_ergebnis(), HEUTE, True)}
    h = g["hinweise"]
    assert [e["id"] for e in h["eintraege"]] == ["h2", "h1"] and h["verworfen"] == []  # wichtig zuerst
    e = next(x for x in h["eintraege"] if x["id"] == "h1")
    assert e["datum"] == "2026-12-06" and "bis 171 €/Jahr" in e["unter"] and "Strom" in e["unter"]
    assert "Text eins." in e["hinweis"] and e["quellen"] == [{"titel": "Musterquelle", "url": "https://example.org/a"}]
    assert [a["key"] for a in e["aktionen"]] == ["erledigt", "hat_sich_erledigt", "anders"]
    assert [f["key"] for f in e["felder"]] == ["zustand", "wieder_am", "notiz", "eigene_antwort"]
    v = g["vorsorge"]
    assert [e["id"] for e in v["eintraege"]] == ["testament"]  # gefunden ist keine Entscheidung
    assert [e["id"] for e in v["verworfen"]] == ["nachlass"] and v["verworfen"][0]["aktionen"][0]["key"] == "offen"


def test_abgeschlossene_hinweise_stehen_unter_verworfen():
    antworten = {"h1": hs.antwort_neu("erledigt", None, HEUTE, ZEIT), "h2": hs.antwort_neu("spaeter", "2027-02-01", HEUTE, ZEIT)}
    g = {x["key"]: x for x in assi.gruppen(_ergebnis(antworten), HEUTE, True)}["hinweise"]
    assert g["eintraege"] == [] and sorted(e["id"] for e in g["verworfen"]) == ["h1", "h2"]
    spaeter = next(e for e in g["verworfen"] if e["id"] == "h2")
    assert "später bis 01.02.2027" in spaeter["unter"] and spaeter["aktionen"][0]["key"] == "offen"
    ohne = {x["key"]: x for x in assi.gruppen(_ergebnis(antworten), HEUTE, False)}["hinweise"]
    assert ohne["verworfen"] == []
    # „zu prüfen“ bleibt offen und zeigt den Zustand
    offen = {x["key"]: x for x in assi.gruppen(_ergebnis({"h1": hs.antwort_neu("zu_pruefen", None, HEUTE, ZEIT)}), HEUTE)}["hinweise"]
    e = next(x for x in offen["eintraege"] if x["id"] == "h1")
    assert "zu prüfen" in e["unter"] and e["felder"][0]["wert"] == "zu_pruefen"


def test_antworten_aus_dem_assistenten():
    assert assi.hinweis_antwort("erledigt", None) == {"antwort": "erledigt", "spaeter": None, "notiz": None}
    assert assi.hinweis_antwort("anders", {"zustand": "spaeter", "wieder_am": "2027-03-01", "notiz": " später "}) == {
        "antwort": "spaeter", "spaeter": "2027-03-01", "notiz": "später"}
    assert assi.hinweis_antwort("anders", {"zustand": "ignoriert", "wieder_am": "2027-03-01"})["spaeter"] is None
    with pytest.raises(ValueError):
        assi.hinweis_antwort("anders", {"zustand": ""})
    with pytest.raises(ValueError):
        assi.hinweis_antwort("loeschen", None)
    # „später“ ohne Tag nimmt der Baustein hinweise mit seinem Standard an
    assert hs.antwort_neu("spaeter", None, HEUTE, ZEIT)["spaeter"] == hs.spaeter_standard(HEUTE)
    assert assi.vorsorge_antwort("nicht_relevant", None) == {"status": "nicht_relevant", "notiz": None}
    assert assi.vorsorge_antwort("offen", None)["status"] == "zuruecksetzen"
    assert assi.vorsorge_antwort("notiz", {"notiz": "Ordner 3"}) == {"status": "erledigt", "notiz": "Ordner 3"}
    with pytest.raises(ValueError):
        assi.vorsorge_antwort("notiz", {"notiz": " "})


def test_jedes_vorsorge_thema_nur_einmal():
    erg = _ergebnis()
    erg["hinweise"].append({"id": "vorsorge_testament", "bereich": "vorsorge", "titel": "Testament: nicht gefunden",
                            "schwere": "hoch", "text": "…", "offen": True})
    erg["hinweise"].append({"id": "vorsorge_erbfall", "bereich": "vorsorge", "titel": "Unterlagen zu einem Erbfall",
                            "schwere": "info", "text": "…", "offen": True})
    assert assi.vorsorge_doppelt(erg) == {"vorsorge_testament": "testament"}
    g = {x["key"]: x for x in assi.gruppen(erg, HEUTE, True)}
    ids = [e["id"] for e in g["hinweise"]["eintraege"]]
    assert "vorsorge_testament" not in ids and "vorsorge_erbfall" in ids
    assert [e["id"] for e in g["vorsorge"]["eintraege"]] == ["testament"]


def test_belege_in_der_frage():
    """Ab 2.7.0: Vertrag, Dokumente und Buchungen stehen in der Frage; der Bonus wird im Konto nachgesehen."""
    erg = {"strom": {"aktuell": {"lieferant": "Musterstrom", "bonus_eur": 100, "bonus_datum": "2026-12-31", "ap_ct_brutto": 30}},
           "dokumente": [{"quelle": "paperless", "id": 5, "titel": "Vertrag", "arten": ["strom"], "lieferant": "Musterstrom"},
                         {"quelle": "drive", "id": "/x.pdf", "titel": "Wasser 2023", "arten": ["wasser"]}],
           "hinweise": [{"id": "strom_bonus_musterstrom_20261231", "bereich": "strom", "titel": "Bonus", "text": "T"},
                        {"id": "wasser_luecken_2024", "bereich": "wasser", "titel": "fehlt", "text": "T"}]}
    f = assi.konto_abfrage(erg["hinweise"][0], erg)
    assert f == {"suche": "Musterstrom", "richtung": "ein", "von": "2026-12-01"}
    e, w = assi.gruppen(erg, HEUTE, False, {erg["hinweise"][0]["id"]: []})[0]["eintraege"]
    assert e["paperless_id"] == 5 and "bisher kein Eingang" in e["hinweis"] and any(r["wert"] == 30 for r in e["tabelle"])
    assert w["datei"].startswith("/api/pebs_strom_wasser/datei/") and "hochladen" in [a["key"] for a in w["aktionen"]]


def test_checkliste_zeigt_was_gesucht_wurde():
    """Ab 2.7.1: auch die Punkte der Vorsorge-Checkliste bringen mit, was dazu bekannt ist."""
    from custom_components.pebs_strom_wasser import vorsorge, wissen

    punkte = vorsorge.checkliste([{"quelle": "paperless", "id": 7, "titel": "Muster", "vorsorge": ["testament"]}], {}, 0, False)
    erg = {"vorsorge": {"punkte": punkte}, "finanzguru": {"konten": ["Girokonto"]}}
    je = {e["id"]: e for e in assi.gruppen(erg, HEUTE)[1]["eintraege"]}
    k = je["konten"]
    tab = {z["name"]: z["wert"] for z in k["tabelle"]}
    assert tab["Gesucht nach"].startswith("Vollmacht über den tod") and tab["Konto 1"] == "Girokonto"
    assert k["details"][0]["paperless_id"] == 7 and all(e.get("tabelle") for e in je.values())
    assert all(vorsorge.suchworte(p["muster"]) for p in wissen.VORSORGE_PUNKTE)
