"""Hinweise abhaken wie „Zu tun“ im peBs Assistenten (ab 1.26.0) – erfundene Hinweise."""

from __future__ import annotations

import pytest

from custom_components.pebs_strom_wasser import auswertung, verbund
from custom_components.pebs_strom_wasser import hinweise as hs

HEUTE = "2026-12-27"
ZEIT = "2026-12-27T18:00:00+01:00"


def _h(hid: str, schwere: str = "mittel") -> dict:
    return {"id": hid, "bereich": "strom", "titel": f"Muster {hid}", "schwere": schwere, "text": "…"}


def test_zustaende_und_alte_antworten():
    assert hs.status_sauber("ignorieren") == "ignoriert" and hs.status_sauber("zuruecksetzen") == "offen"
    with pytest.raises(ValueError):
        hs.status_sauber("vielleicht")
    a = hs.antwort_neu("spaeter", "2027-01-10", HEUTE, ZEIT)
    assert a == {"status": "offen", "spaeter": "2027-01-10", "zeit": ZEIT, "von": "hand"}
    with pytest.raises(ValueError):
        hs.antwort_neu("spaeter", HEUTE, HEUTE, ZEIT)
    alt = {"a": {"art": "erledigt", "notiz": "", "zeit": ZEIT}, "b": {"art": "ignorieren", "notiz": "x", "zeit": ZEIT},
           "c": {"art": "notiz", "notiz": "nur Notiz", "zeit": ZEIT}}
    assert hs.umstellen(alt) == 3
    assert alt["a"]["status"] == "erledigt" and alt["b"]["status"] == "ignoriert" and alt["b"]["notiz"] == "x"
    assert hs.stand(alt["c"], HEUTE)["offen"] and hs.stand(alt["c"], HEUTE)["notiz"] == "nur Notiz"


def test_anwenden_und_verbund():
    hinweise = [_h("a"), _h("b"), _h("c"), _h("d"), _h("e")]
    antworten = {"a": {"status": "wartet", "zeit": ZEIT}, "b": {"status": "offen", "spaeter": "2027-02-01"},
                 "c": {"status": "hat_sich_erledigt", "zeit": ZEIT}, "d": {"status": "abgelehnt", "zeit": ZEIT}}
    auswertung.antworten_anwenden(hinweise, antworten, HEUTE)
    je = {h["id"]: h for h in hinweise}
    assert [h["id"] for h in hinweise if h["offen"]] == ["a", "e"]
    assert je["b"]["antwort"]["status"] == "spaeter" and je["e"]["antwort"] is None
    assert [verbund.status(je[k]["antwort"]) for k in "abcde"] == ["offen", "spaeter", "erledigt", "ignoriert",
                                                                  "offen"]
    # gespeicherte Antworten (ohne Stand) mit Tag; früher aus der Zentrale „erledigt“ als ignorieren gespeichert
    assert verbund.status({"status": "offen", "spaeter": "2027-02-01"}, HEUTE) == "spaeter"
    assert verbund.status({"status": "offen", "spaeter": "2026-12-01"}, HEUTE) == "offen"
    assert verbund.status({"art": "ignorieren", "verbund": {"status": "erledigt"}}, HEUTE) == "erledigt"
