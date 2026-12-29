"""Börsenpreis-Simulation und die Gesamtauswertung (erfundene Daten)."""

import datetime as dt
import json
import math

import pytest
from conftest import (
    EINSPEISUNG,
    FINANZGURU,
    HEUTE,
    JAHRESRECHNUNG,
    KFW,
    SCHLUSSRECHNUNG,
    VERTRAG,
    WASSER_JAHR,
    ZAEHLER_PORTAL,
)

from custom_components.pebs_strom_wasser import auslesen, gesamt, markt

UTC = dt.timezone.utc


# ---------------------------------------------------------------- Börsenpreise

def test_stunden_aus_api_mittelt_viertelstunden():
    start = 1_767_225_600  # 01.01.2026 00:00 UTC
    unix = [start + i * 900 for i in range(8)]
    preise = [100, 100, 120, 120, 50, 50, None, 70]
    assert markt.stunden_aus_api(unix, preise) == {start: 110.0, start + 3600: 56.667}


def test_dynamisch_lohnt_wenn_nachts_verbraucht_wird():
    start = int(dt.datetime(2026, 10, 1, tzinfo=UTC).timestamp())
    verbrauch, spot = {}, {}
    for i in range(24 * 30):
        h = start + i * 3600
        stunde = (i % 24)
        spot[h] = 40.0 if stunde < 6 else 120.0          # nachts billig
        verbrauch[h] = 2.0 if stunde < 6 else 0.2        # Laden und Heizen nachts
    sim = markt.simulieren(verbrauch, spot, 19.0, 12.0, 35.0, 13.0, UTC)
    assert sim["profilfaktor"] < 1 and sim["differenz"] < 0
    assert sorted(sim["guenstigste_stunden"]) == [0, 1, 2, 3]
    assert sim["tage"] == 30 and len(sim["je_stunde"]) == 24
    assert markt.simulieren(verbrauch, spot, 19.0, 12.0, None, None) is None  # ohne festen Preis kein Vergleich


def test_fehlende_tage_in_bloecken():
    heute = dt.date(2026, 12, 5)
    bloecke = markt.fehlende_tage({}, heute, 60)
    assert bloecke[0][0] == heute - dt.timedelta(days=60) and all((b - a).days <= 31 for a, b in bloecke)


# ---------------------------------------------------------------- Gesamtauswertung

def eintrag(text, titel, datum, quelle="paperless"):
    b = auslesen.beleg_lesen({"id": titel, "titel": titel, "datum": datum, "text": text})
    return {"relevant": auslesen.relevant(b), "beleg": b,
            "meta": {"quelle": quelle, "id": titel, "titel": titel, "datum": datum, "url": None}}


@pytest.fixture
def ergebnis():
    texte = [(SCHLUSSRECHNUNG, "Schlussrechnung", "2025-04-14"), (JAHRESRECHNUNG, "Stromrechnung", "2026-05-15"),
             (VERTRAG, "Vertrag", "2026-08-10"), (ZAEHLER_PORTAL, "Zählerstand", "2026-11-15"),
             (WASSER_JAHR, "Wasser 2023", "2024-02-01"), (EINSPEISUNG, "Einspeisung 2025", "2026-02-01"),
             (KFW, "Zusage KfW", "2026-03-19"), (FINANZGURU, "Deine Vorschau", "2026-11-28")]
    daten = {"belege": {f"paperless:{t}": eintrag(x, t, d) for x, t, d in texte},
             "eingaben": {"tarife": [], "zaehler": [], "abrechnungen": [], "grundsteuer": [], "checkliste": {}},
             "antworten": {"vorsorge_testament": {"art": "ignorieren", "notiz": "", "zeit": "2026-12-01T10:00:00"}},
             }
    start = int(dt.datetime(2025, 12, 1, tzinfo=UTC).timestamp())
    stunden = {start + i * 3600: 0.6 + 0.4 * math.sin(i / 24 * 2 * math.pi) for i in range(24 * 369)}
    spot = {h: 90.0 + 30 * math.cos(((h // 3600) % 24) / 24 * 2 * math.pi) for h in stunden}
    monate = {f"{j}-{m:02d}": {"bezug": 600.0, "pv": 500.0, "einspeisung": 300.0, "wp_strom": 250.0,
                               "wp_waerme": 900.0, "wallbox": 150.0}
              for j in (2024, 2025, 2026) for m in range(1, 13) if f"{j}-{m:02d}" < "2026-12"}
    ha = {"monate": monate, "stunden_bezug": stunden, "zaehler_strom": None, "quellen": {"bezug": ["sensor.bezug"]}}
    k = {"heute": HEUTE, "krypto": True, "versicherungen_haus": 1000.0, "preis_helfer": 0.30, "tz": UTC,
         "opt": {"personen": 4, "kinder": 2, "wohnflaeche": 150.0, "grundstueck": 600.0, "bodenrichtwert": 300.0,
                 "hebesatz": 380.0, "versiegelt": 120.0, "pool": 0.0, "garten": 0.0, "dyn_aufschlag": 19.0,
                 "dyn_grundpreis": 12.0, "gemeinde": "Musterdorf", "versorger": "GWM Musterdorf",
                 "grundversorgung": {"ap_ct": 40.0, "gp_monat": 12.0}, "modul1_netto_jahr": 120.0,
                 "preisstand": "07/2026", "wasser_tarif": {"ab": "2024-01-01", "wasser_m3_netto": 2.62, "grund_monat_netto": 3.8, "schmutz_m3": 2.15, "niederschlag_m2_jahr": 0.27}}}
    return gesamt.berechnen(k, daten, ha, spot, "1.0.0", "2026-12-05T12:00:00")


def test_ergebnis_ist_json(ergebnis):
    json.dumps(ergebnis)  # die Karte bekommt das Ergebnis als Dienstantwort


def test_hinweise_vollstaendig_und_eindeutig(ergebnis):
    hs = ergebnis["hinweise"]
    assert len({h["id"] for h in hs}) == len(hs)
    for h in hs:
        assert h["bereich"] in {"strom", "energie", "wasser", "abgaben", "tarif", "vorsorge"}
        assert h["schwere"] in {"hoch", "mittel", "niedrig", "info"} and h["titel"] and h["text"]
    ids = {h["id"] for h in hs}
    assert "vorsorge_digital" in ids
    assert any(i.startswith("strom_steuer2027_") for i in ids) and any(i.startswith("strom_schluss_") for i in ids)
    ignoriert = next(h for h in hs if h["id"] == "vorsorge_testament")
    assert ignoriert["offen"] is False and ignoriert["antwort"]["status"] == "ignoriert"  # ab 1.26.0: Zustände wie „Zu tun“
    # offene Hinweise zuerst, wichtige vor Tipps
    offen = [h["offen"] for h in hs]
    assert offen == sorted(offen, reverse=True)


def test_fristen_sortiert_und_mit_schlussrechnung(ergebnis):
    fr = ergebnis["fristen"]
    assert [f["datum"] for f in fr] == sorted(f["datum"] for f in fr)
    assert fr[0]["datum"] == "2026-10-12"  # überfällige Schlussrechnung bleibt sichtbar
    titel = " | ".join(f["titel"] for f in fr)
    assert "Schlussrechnung Ostrom überfällig" in titel and "Grundsteuer" in titel and "KfW" in titel


def test_kennzahlen_passen_zusammen(ergebnis):
    kz = ergebnis["kennzahlen"]
    assert kz["lieferant"] == "Octopus Energy" and kz["strompreis_ct"] == 33.5
    assert kz["strom_kosten_jahr"] == ergebnis["strom"]["prognose"]["kosten_jahr"]
    assert kz["wasser_kosten_jahr"] == ergebnis["wasser"]["prognose"]["kosten_jahr"]
    assert kz["grundsteuer_jahr"] == ergebnis["abgaben"]["grundsteuer"]["summe_jahr"] == 283.36
    assert kz["hauskosten_monat"] == ergebnis["abgaben"]["hauskosten"]["summe_monat"]
    haus = {"strom", "energie", "wasser", "abgaben", "tarif"}  # „tarif“ ab 1.30.0 (Reiter Tarif-Check)
    assert kz["hinweise_offen"] == sum(1 for h in ergebnis["hinweise"] if h["offen"] and h["bereich"] in haus)
    assert kz["naechste_frist"]["datum"] >= HEUTE
    assert ergebnis["dynamisch"]["monate"] and "ordnung" not in ergebnis


def test_erbe_zaehlt_getrennt_vom_haus(ergebnis):
    """Erbe & Vorsorge hat eine eigene Karte: Ihre Hinweise zählen nicht bei denen des Hauses mit."""
    kz = ergebnis["kennzahlen"]
    offen = [h for h in ergebnis["hinweise"] if h["offen"]]
    vorsorge = [h for h in offen if h["bereich"] == "vorsorge"]
    assert vorsorge and kz["vorsorge"]["hinweise_offen"] == len(vorsorge)
    assert kz["vorsorge"]["hinweise_hoch"] == sum(1 for h in vorsorge if h["schwere"] == "hoch")
    assert kz["hinweise_offen"] + len(vorsorge) == len(offen)
    assert kz["vorsorge"]["erfuellt"] == ergebnis["vorsorge"]["erfuellt"]


def test_einspeisung_und_waermepumpe(ergebnis):
    en = ergebnis["energie"]
    j25 = next(j for j in en["einspeisung"]["jahre"] if j["jahr"] == 2025)
    assert j25["betrag"] == 313.6 and j25["quelle"] == "abrechnung"
    assert en["einspeisung"]["eeg_ende"] == "2044-12-31"
    assert en["waermepumpe"]["jaz_12m"] == pytest.approx(900 / 250, abs=0.01)
    assert en["kfw"]["frist_rechnungen"] == "2027-06-30"


def test_tabellen_fuer_die_rechner_der_karte(ergebnis):
    t = ergebnis["tabellen"]
    assert t["erbschaftsteuer"]["freibetraege"]["kind"] == 400_000
    assert t["grundsteuer"]["messzahl_promille"] == 1.3 and t["grundsteuer"]["hebesatz_b"] == 380
    assert "(Musterdorf: 380 %)" in ergebnis["texte"]["grundsteuer_schritte"][2]["text"]
    gv = ergebnis["strom"]["vergleich"]["grundversorgung"]
    assert gv["name"] == "Grundversorgung GWM Musterdorf" and gv["stand"] == "07/2026"
    assert all(q["titel"] and (not q["url"] or q["url"].startswith("https://")) for q in ergebnis["quellen"].values())
