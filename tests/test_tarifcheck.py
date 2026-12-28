"""Tarif-Check (ab 1.30.0): Wechselfenster, Festpreis-Angebote, dynamischer Tarif, Hinweise (erfundene Daten)."""

import datetime as dt
import json

import pytest

from custom_components.pebs_strom_wasser import tarifcheck as tc
from custom_components.pebs_strom_wasser import wissen

UTC = dt.timezone.utc
HEUTE = "2026-12-28"


def strom(**aenderung):
    akt = {"lieferant": "Musterstrom AG", "tarif": "Fix 12", "beginn": "2026-11-01", "von": "2026-11-01",
           "ap_ct_brutto": 36.0, "gp_monat_brutto": 14.0, "kuendigungsfrist_monate": 1, "laufzeit_monate": 12,
           "preisgarantie_bis": "2027-10-31", "mindestlaufzeit_bis": "2027-10-31", "naechstes_ende": "2027-10-31",
           "kuendigen_bis": "2027-09-30", "bonus_eur": 300.0, "bonus_datum": "2026-12-31", "status": "aktiv"}
    akt.update(aenderung)
    return {"aktuell": akt, "kwh_jahr": 8760, "kwh_jahr_quelle": "zaehler", "preise": [], "vergleich": {}}


# Örtliche Werte einer erfundenen Gemeinde (Musterdorf) – nur im Test, nie im Code
RAHMEN = {"netzbetreiber": "Gemeindewerke Musterdorf",
          "jahre": {"2026": {"netz_ap_ct": 10.0, "netz_gp_jahr": 60.0, "konzession_ct": 1.32, "messstelle_jahr": 8.0,
                             "quelle": "https://gw-musterdorf.example/netz.pdf", "stand": "2025-12"}},
          "grundversorgung": {"name": "Grundversorgung GWM", "ap_ct": 40.0, "gp_monat": 15.0, "stand": "07/2026"}}


def stunden_jahr(heute=HEUTE, verbrauch=lambda t: 1.0, preis=lambda t: 100.0, ohne=()):
    """365 Tage Stundenwerte (UTC) bis gestern: Verbrauch und Börsenpreis (€/MWh) je Stunde."""
    ende = dt.datetime.combine(dt.date.fromisoformat(heute), dt.time(), UTC)
    start = ende - dt.timedelta(days=365)
    st, sp = {}, {}
    t = start
    while t < ende:
        h = int(t.timestamp())
        sp[h] = preis(t)
        if t.date() not in ohne:
            st[h] = verbrauch(t)
        t += dt.timedelta(hours=1)
    return st, sp


# ---------------------------------------------------------------- Vertrag und Wechselfenster

@pytest.mark.parametrize(("heute", "status"), [
    ("2026-12-28", "vor_fenster"), ("2027-08-01", "im_fenster"), ("2027-09-20", "knapp"), ("2027-10-05", "verpasst")])
def test_wechselfenster(heute, status):
    f = tc.wechselfenster(strom()["aktuell"], dt.date.fromisoformat(heute))
    assert f["status"] == status
    assert f["wechsel_ab"] == "2027-11-01" and f["kuendigen_bis"] == "2027-09-30"
    assert f["fenster_von"] == "2027-07-01" and f["fenster_bis"] == "2027-09-16"
    assert "2027" in f["text"]


def test_wechselfenster_monatlich_und_unbekannt():
    f = tc.wechselfenster({"monatlich_kuendbar": True, "kuendigungsfrist_monate": 1}, dt.date(2026, 12, 28))
    assert f["status"] == "monatlich" and f["wechsel_ab"] == "2027-01-28"
    assert tc.wechselfenster({}, dt.date(2026, 12, 28))["status"] == "unbekannt"


def test_vertrag_zieht_stromsteuer_2027_ab():
    v = tc.vertrag(strom(), dt.date(2026, 12, 28))
    senkung = round((2.05 - 0.10) * 1.19, 4)
    assert v["steuer2027"]["senkung_ct"] == senkung
    assert v["ap_vergleich_ct"] == round(36.0 - senkung, 4)
    assert v["kosten_jahr"] == round(8760 * (36.0 - senkung) / 100 + 12 * 14.0, 2)
    assert v["kosten_jahr_heute"] == round(8760 * 0.36 + 168, 2)
    # Vertrag ab 2027 oder schon eine Preisstufe ab 2027: nichts abziehen
    assert tc.vertrag(strom(beginn="2027-01-01", von="2027-01-01"), dt.date(2027, 1, 5))["steuer2027"] is None
    s = strom()
    s["preise"] = [{"lieferant": "Musterstrom AG", "von": "2027-01-01", "ap_ct": 33.7}]
    assert tc.vertrag(s, dt.date(2026, 12, 28))["steuer2027"] is None
    assert tc.vertrag({"aktuell": None, "kwh_jahr": 1000}, dt.date(2026, 12, 28)) is None


def test_bestandteile_oertlich_und_bundesweit():
    b26 = tc.bestandteile(RAHMEN, 2026)
    umlagen26 = wissen.TARIF["umlagen_ct"][2026]
    assert b26["summe_netto_ct"] == round(10.0 + 1.32 + umlagen26 + 2.05, 4)
    assert b26["summe_brutto_ct"] == round(b26["summe_netto_ct"] * 1.19, 4)
    b27 = tc.bestandteile(RAHMEN, 2027)  # örtlich noch der Stand 2026, bundesweit schon 2027
    assert b27["aus_jahr"] == 2026 and b27["stromsteuer_ct"] == 0.10
    assert b27["umlagen_ct"] == wissen.TARIF["umlagen_ct"][2027]
    assert tc.bestandteile({}, 2026) is None


# ---------------------------------------------------------------- Festpreis-Angebote

def angebote():
    return [
        {"id": "a", "art": "fest", "anbieter": "Günstig GmbH", "tarif": "Fix 12", "ap_ct": 29.0, "gp_monat": 12.0,
         "bonus_eur": 100.0, "preisgarantie_monate": 12, "plz_geprueft": True},
        {"id": "b", "art": "fest", "anbieter": "Teuer AG", "tarif": "Classic", "ap_ct": 38.0, "gp_monat": 10.0,
         "plz_geprueft": True},
        {"id": "c", "art": "variabel", "anbieter": "Flex AG", "ap_ct": 22.0, "gp_monat": 10.0},
        {"id": "d", "art": "fest", "anbieter": "Paket AG", "ap_ct": 20.0, "gp_monat": 5.0, "vorkasse": True},
        {"id": "e", "art": "fest", "anbieter": "Klein AG", "ap_ct": 21.0, "gp_monat": 5.0, "max_kwh": 5000},
    ]


def test_festpreis_reihenfolge_und_warnungen():
    v = tc.vertrag(strom(), dt.date(2026, 12, 28))
    f = tc.festpreis(angebote(), v, None, 50.0)
    ids = [z["id"] for z in f["angebote"]]
    assert ids[:2] == ["a", "b"]  # geeignete zuerst, nach Kosten im 1. Jahr
    a = f["angebote"][0]
    assert a["jahr2"] == round(8760 * 0.29 + 144, 2) and a["jahr1"] == round(a["jahr2"] - 100, 2)
    assert a["ersparnis1"] == round(v["kosten_jahr"] - a["jahr1"], 2) and a["warnungen"] == []
    rest = {z["id"]: z for z in f["angebote"]}
    assert not rest["c"]["geeignet"] and any("Festpreis" in w for w in rest["c"]["warnungen"])
    assert not rest["d"]["geeignet"] and any("Vorkasse" in w for w in rest["d"]["warnungen"])
    assert not rest["e"]["geeignet"] and any("5.000 kWh" in w for w in rest["e"]["warnungen"])
    assert any("Postleitzahl" in w for w in rest["c"]["warnungen"])
    assert f["status"] == "lohnt_spaeter" and f["bestes"]["id"] == "a" and f["guenstiger"] == 1
    assert "01.11.2027" in f["text"]


def test_festpreis_jetzt_nicht_und_ohne_angebote():
    v = tc.vertrag(strom(), dt.date(2027, 8, 1))
    assert tc.festpreis(angebote(), v, None, 50.0)["status"] == "lohnt_jetzt"
    nur_teuer = [x for x in angebote() if x["id"] == "b"]
    f = tc.festpreis(nur_teuer, v, None, 50.0)
    assert f["status"] == "lohnt_nicht" and "Teuer AG" in f["text"]
    assert tc.festpreis([], v, None, 50.0)["status"] == "keine_angebote"


def test_festpreis_wirkt_zu_guenstig():
    """Ab 1.31.0: Was für den Strom selbst bleibt, gegen den Terminmarkt – unter zwei Dritteln wirkt ein Angebot zu
    günstig und zählt nicht als bestes, solange der Preis nicht für die Postleitzahl geprüft ist."""
    v = tc.vertrag(strom(), dt.date(2026, 12, 28))  # 8.760 kWh
    rahmen = {**RAHMEN, "terminmarkt": {"base_eur_mwh": 120.0, "jahr": 2027, "stand": "2026-12-18"}}
    b = tc.bestandteile(rahmen, 2027)
    assert b["summe_netto_ct"] == pytest.approx(
        10 + 1.32 + wissen.TARIF["umlagen_ct"][2027] + wissen.TARIF["stromsteuer_ct"][2027])
    billig = {"id": "billig", "art": "fest", "anbieter": "Billig AG", "ap_ct": 24.0, "gp_monat": 10.0}
    normal = {"id": "normal", "art": "fest", "anbieter": "Normal AG", "ap_ct": 30.0, "gp_monat": 10.0}
    f = tc.festpreis([billig, normal], v, None, 50.0, rahmen)
    z = {x["id"]: x for x in f["angebote"]}
    # von Hand: Jahreskosten ohne MwSt − feste Bestandteile je kWh − Netz-Grundpreis − Messstelle, je kWh
    jahr = 8760 * 0.24 + 120
    erwartet = (jahr / 1.19 - 8760 * b["summe_netto_ct"] / 100 - 60 - 8) / 8760 * 100
    assert z["billig"]["strom_anteil_ct"] == pytest.approx(erwartet, abs=0.001)
    assert z["billig"]["strom_anteil_quote"] == pytest.approx(erwartet / 12.0, abs=0.001)
    assert z["billig"]["zu_guenstig"] and not z["billig"]["geeignet"]
    assert any("Wirkt zu günstig" in w for w in z["billig"]["warnungen"])
    assert "Für den Strom selbst" in z["billig"]["anteil_weg"] and "wirkt zu günstig" in z["billig"]["anteil_weg"]
    assert not z["normal"]["zu_guenstig"] and z["normal"]["geeignet"]
    assert f["bestes"]["id"] == "normal" and f["zu_guenstig"] == 1 and "zu günstig" in f["text"]
    assert f["pruefung"]["jahr"] == 2027 and f["pruefung"]["terminmarkt_ct"] == 12.0
    # Für die Postleitzahl geprüft: zählt mit, aber mit Hinweis
    f2 = tc.festpreis([{**billig, "plz_geprueft": True}, normal], v, None, 50.0, rahmen)
    z2 = {x["id"]: x for x in f2["angebote"]}
    assert z2["billig"]["geeignet"] and f2["bestes"]["id"] == "billig" and f2["zu_guenstig"] == 0
    assert any("Auffällig günstig" in w for w in z2["billig"]["warnungen"])
    # Ohne Terminmarkt keine Prüfung
    f3 = tc.festpreis([billig, normal], v, None, 50.0, RAHMEN)
    assert f3["pruefung"] is None and not any(x["zu_guenstig"] for x in f3["angebote"])
    # Anbieter nicht doppelt im Namen
    assert tc.angebot_name({"anbieter": "Musterstrom", "tarif": "Musterstrom Start"}) == "Musterstrom Start"
    assert tc.angebot_name({"anbieter": "Muster AG", "tarif": "Klassik"}) == "Muster AG Klassik"


# ---------------------------------------------------------------- Dynamischer Tarif

def dyn_angebot(**x):
    return {"id": "dyn", "art": "dynamisch", "anbieter": "Börse AG", "tarif": "Stunde", "gp_monat": 6.0,
            "aufschlag_ct": 1.0, **x}


def bewerte_dyn(stunden, spot, rahmen=RAHMEN, angebote_=None, wallbox=None, einstellungen=None, s=None, heute=HEUTE):
    v = tc.vertrag(s or strom(), dt.date.fromisoformat(heute))
    return tc.dynamisch(stunden, wallbox, spot, v, angebote_ if angebote_ is not None else [dyn_angebot()], rahmen,
                        einstellungen or {}, {"aufschlag": 19.0, "grundpreis": 12.0}, dt.date.fromisoformat(heute),
                        UTC, None, None, 50.0, {"pv": True, "wp": True, "wallbox": True}), v


def test_dynamisch_nachgerechnet_bei_gleichem_preis():
    """1 kWh je Stunde, Börse immer 10 ct netto: Die Rechnung lässt sich von Hand nachvollziehen."""
    st, sp = stunden_jahr()
    dy, _ = bewerte_dyn(st, sp, einstellungen={"smart_meter": "ja"})
    b = dy["bestes"]
    kwh = 8760
    regel25 = tc.bestandteile(RAHMEN, 2025)["summe_brutto_ct"]  # 28.–31.12.2025: Umlagen von 2025
    regel26 = tc.bestandteile(RAHMEN, 2026)["summe_brutto_ct"]
    assert dy["kwh_gemessen"] == kwh and dy["kwh_geschaetzt"] == 0 and dy["tage"] == 365
    assert b["spot_kosten"] == pytest.approx(kwh * 10 * 1.19 / 100, abs=0.01)
    assert b["fester_anteil_kosten"] == pytest.approx((96 * (1.0 + regel25) + 8664 * (1.0 + regel26)) / 100, abs=0.01)
    assert b["grund"] == pytest.approx(72 + (60 + 8) * 1.19, abs=0.01)
    assert b["smart_meter_mehr"] == 0
    assert b["dyn"] == pytest.approx(b["spot_kosten"] + b["fester_anteil_kosten"] + b["grund"], abs=0.02)
    assert b["fix"] == pytest.approx(kwh * 0.36 + 168, abs=0.01)
    assert b["differenz"] == pytest.approx(b["dyn"] - b["fix"], abs=0.01)
    assert dy["profilfaktor"] == 1.0 and dy["tagesprofil_faktor"] == 1.0
    # Gleichstand: so hoch dürfte der feste Anteil sein, damit beide gleich viel kosten
    gleich = (b["fix"] - b["spot_kosten"] - b["grund"]) / kwh * 100
    assert b["gleichstand_ct"] == pytest.approx(gleich, abs=0.001)
    assert [r["schritt"] for r in dy["rechenweg"]][:3] == ["Stundenwerte", "Börsenpreis", "Fester Anteil"]
    json.dumps(dy)


def test_dynamisch_teuer_wenn_abends_verbraucht_wird():
    st, sp = stunden_jahr(verbrauch=lambda t: 3.0 if 17 <= t.hour < 21 else 0.3,
                          preis=lambda t: 250.0 if 17 <= t.hour < 21 else 60.0)
    dy, _ = bewerte_dyn(st, sp)
    assert dy["status"] == "lohnt_nicht" and dy["profilfaktor"] > 1.3
    assert dy["bestes"]["differenz"] > 0 and dy["abend_anteil"] > 50
    assert "immer noch nicht rentieren" in dy["text"]
    assert any(g["icon"] == "mdi:weather-night" for g in dy["gruende"])
    assert dy["smart_meter_mehr"] == pytest.approx(50.0 - 8 * 1.19, abs=0.01)


def test_dynamisch_lohnt_wenn_nachts_verbraucht_wird():
    st, sp = stunden_jahr(verbrauch=lambda t: 3.0 if t.hour < 5 else 0.3,
                          preis=lambda t: 20.0 if t.hour < 5 else 120.0)
    dy, _ = bewerte_dyn(st, sp, angebote_=[dyn_angebot(aufschlag_ct=0.5, gp_monat=3.0)])
    assert dy["status"] == "lohnt" and dy["bestes"]["differenz"] < -50
    assert dy["text"].startswith("Würde sich jetzt rentieren")


def test_fehlende_tage_und_ausfall_des_lesekopfs():
    ende = dt.date(2026, 12, 28)
    fehlt = {ende - dt.timedelta(days=i) for i in range(300, 330)}  # 30 Tage ohne Stundenwerte
    ausfall = {dt.date(2026, 11, 10), dt.date(2026, 11, 11)}
    st, sp = stunden_jahr(verbrauch=lambda t: 0.0 if t.date() in ausfall else 1.0, ohne=fehlt)
    s = strom()
    s["kwh_jahr"] = 8760
    dy, _ = bewerte_dyn(st, sp, s=s)
    assert dy["ausfalltage"] == 2 and dy["tage"] == 365 - 30 - 2
    assert dy["kwh_gemessen"] == (365 - 32) * 24
    assert dy["kwh_geschaetzt"] == 8760 - (365 - 32) * 24 and dy["tage_fehlend"] == 32
    assert sum(m["kwh"] for m in dy["monate"]) == pytest.approx(8760, abs=1)
    assert any(r["schritt"] == "Fehlende Tage" for r in dy["rechenweg"])
    assert any("Lesekopf" in r["text"] for r in dy["rechenweg"])


def test_zu_wenig_stundenwerte():
    st, sp = stunden_jahr()
    kurz = {h: w for h, w in st.items() if h >= max(st) - 5 * 86400}
    dy, _ = bewerte_dyn(kurz, sp)
    assert dy["status"] == "keine_daten" and "zu wenig" in dy["text"]


def test_auto_nachts_in_den_guenstigsten_stunden():
    def preis(t):
        return 300.0 if 18 <= t.hour < 21 else 50.0 if 1 <= t.hour < 5 else 120.0

    def verbrauch(t):
        return 8.0 if 18 <= t.hour < 20 else 0.5

    st, sp = stunden_jahr(verbrauch=verbrauch, preis=preis)
    wallbox = {h: (7.5 if 18 <= dt.datetime.fromtimestamp(h, UTC).hour < 20 else 0.0) for h in st}
    dy, _ = bewerte_dyn(st, sp, wallbox=wallbox)
    auto = dy["auto"]
    assert auto["kwh_auto"] == pytest.approx(15 * 365, abs=1)
    # 15 kWh je Nacht von 300 € auf 50 €/MWh: (300 − 50) / 10 × 1,19 / 100 × 15 kWh je Nacht
    assert auto["gespart"] == pytest.approx(365 * 15 * (300 - 50) / 10 * 1.19 / 100, rel=0.01)
    assert dy["bestes"]["differenz_auto"] == pytest.approx(dy["bestes"]["differenz"] - auto["jahr"], abs=0.02)
    assert any(r["schritt"] == "Mit dem Auto" for r in dy["rechenweg"])


def test_terminmarkt_und_muster_ohne_angebote():
    st, sp = stunden_jahr()
    rahmen = {**RAHMEN, "terminmarkt": {"base_eur_mwh": 90.0, "jahr": 2027, "quelle": "https://example.org"}}
    dy, v = bewerte_dyn(st, sp, rahmen=rahmen, angebote_=[])
    assert dy["muster"] and dy["bestes"]["muster"]
    t = dy["terminmarkt"]
    a27 = wissen.TARIF["muster_dynamisch"]["aufschlag_ct"] + tc.bestandteile(rahmen, 2027)["summe_brutto_ct"]
    erwartet = 8760 * (9.0 * 1.19 + a27) / 100 + dy["bestes"]["grund"] + dy["bestes"]["smart_meter_mehr"]
    assert t["dyn"] == pytest.approx(erwartet, abs=0.02) and t["fix"] == v["kosten_jahr"]
    assert t["differenz"] == pytest.approx(t["dyn"] - t["fix"], abs=0.01)


def test_pauschale_ohne_oertliche_werte():
    st, sp = stunden_jahr()
    dy, _ = bewerte_dyn(st, sp, rahmen={})
    b = dy["bestes"]
    assert dy["pauschal"] and b["a_jetzt_ct"] == 19.0 and b["grund"] == 144.0
    assert any("pauschal" in g["text"] for g in dy["gruende"])


def test_festpreis_ab_2027_mit_gesenkter_stromsteuer():
    st, sp = stunden_jahr(heute="2027-02-01")
    dy, v = bewerte_dyn(st, sp, heute="2027-02-01", einstellungen={"smart_meter": "ja"})
    kwh27 = 31 * 24
    erwartet = (8760 - kwh27) * 0.36 + kwh27 * v["ap_vergleich_ct"] / 100 + 168
    assert dy["bestes"]["fix"] == pytest.approx(erwartet, abs=0.02)
    assert any("Stromsteuer gesenkt" in r["text"] for r in dy["rechenweg"])
    assert set(dy["bestes"]["a_je_jahr"]) == {"2026", "2027"}


# ---------------------------------------------------------------- Gesamt, Hinweise, Verlauf

def test_bewerten_gesamt_und_json():
    st, sp = stunden_jahr()
    markt = {"angebote": angebote() + [dyn_angebot()], "rahmen": RAHMEN, "stand": "2026-12-27",
             "notiz": "Märkte teuer.", "quellen": [{"titel": "Beispiel", "url": "https://example.org"}]}
    erg = tc.bewerten(strom(), st, None, sp, {"markt": markt, "einstellungen": {"schwelle_eur": 50}},
                      {"dyn_aufschlag": 19.0, "dyn_grundpreis": 12.0}, HEUTE, UTC, None, {"pv": True})
    json.dumps(erg)
    assert erg["woche"] == "2026-W53" and erg["recherche"]["alter_tage"] == 1 and not erg["recherche"]["veraltet"]
    assert erg["fest"]["status"] == "lohnt_spaeter" and erg["dynamisch"]["status"] in ("lohnt", "knapp", "lohnt_nicht")
    assert erg["fest"]["grundversorgung"]["kosten_jahr"] == round(8760 * 0.40 + 180, 2)
    assert erg["kurz"]["bestes"] == "Günstig GmbH Fix 12" and erg["text"]
    titel = [p["titel"] for p in erg["beruecksichtigt"]]
    assert "PV-Anlage und Einspeisung" in titel and "Stromsteuer 2027" in titel and "Smart Meter" in titel
    assert tc.hinweise(erg, HEUTE) == []  # vor dem Wechselfenster: nichts zu tun, nichts zählt


def test_hinweise_im_wechselfenster():
    st, sp = stunden_jahr(heute="2027-09-01", verbrauch=lambda t: 3.0 if t.hour < 5 else 0.3,
                          preis=lambda t: 20.0 if t.hour < 5 else 120.0)
    markt = {"angebote": angebote() + [dyn_angebot(aufschlag_ct=0.5, gp_monat=3.0)], "rahmen": RAHMEN,
             "stand": "2027-08-30"}
    erg = tc.bewerten(strom(), st, None, sp, {"markt": markt}, {}, "2027-09-01", UTC)
    hs = {h["id"]: h for h in tc.hinweise(erg, "2027-09-01")}
    assert set(hs) == {"tarif_wechsel_20271101", "tarif_frist_20270930", "tarif_dynamisch_lohnt"}
    assert all(h["bereich"] == "tarif" and h["titel"] and h["text"] for h in hs.values())
    assert hs["tarif_frist_20270930"]["schwere"] == "hoch" and hs["tarif_wechsel_20271101"]["ersparnis"] > 50
    # passt der Vertrag, kommt keine Erinnerung an die Kündigungsfrist (der Tag steht im Fristenkalender)
    nur_teuer = {"angebote": [a for a in angebote() if a["id"] == "b"], "rahmen": RAHMEN, "stand": "2027-08-30"}
    erg2 = tc.bewerten(strom(), st, None, sp, {"markt": nur_teuer}, {}, "2027-09-01", UTC)
    assert erg2["fest"]["status"] == "lohnt_nicht"
    assert not any(h["id"].startswith("tarif_frist") for h in tc.hinweise(erg2, "2027-09-01"))


def test_berichte_je_woche():
    alt = [{"woche": "2026-W51", "dyn_differenz": 300}, {"woche": "2026-W52", "dyn_differenz": 280}]
    neu = tc.berichte_aktualisieren(alt, {"woche": "2026-W52", "dyn_differenz": 270})
    assert [x["woche"] for x in neu] == ["2026-W51", "2026-W52"] and neu[-1]["dyn_differenz"] == 270
    viele = [{"woche": f"2025-W{i:02d}"} for i in range(1, 53)] + [{"woche": f"2026-W{i:02d}"} for i in range(1, 20)]
    assert len(tc.berichte_aktualisieren(viele, None)) == tc.BERICHTE_MAX
    assert tc.woche(dt.date(2027, 1, 4)) == "2027-W01"


# ---------------------------------------------------------------- Eingaben

def test_markt_pruefen():
    eingabe = {"angebote": [
        {"art": "fest", "anbieter": "Günstig GmbH", "tarif": "Fix 12", "ap_ct": "29,0".replace(",", "."),
         "gp_monat": 12, "quelle": "https://example.org/tarif", "plz_geprueft": True},
        {"art": "fest", "anbieter": "Ohne Preis"},
        {"art": "dynamisch", "anbieter": "Börse AG", "gp_monat": 6, "aufschlag_netto_ct": 0.8},
        {"art": "egal", "anbieter": "X"},
        {"art": "fest", "anbieter": "Zu teuer", "ap_ct": 250},
        {"art": "fest", "anbieter": "Link", "ap_ct": 30, "quelle": "javascript:alert(1)"},
    ], "rahmen": {"jahre": {"2027": {"netz_ap_ct": 10.5, "netz_gp_jahr": 60}, "abc": {"netz_ap_ct": 1}},
                  "terminmarkt": {"base_eur_mwh": 95, "jahr": 2027}, "grundversorgung": {"ap_ct": 41, "gp_monat": 15}},
        "quellen": ["https://example.org", {"titel": "Ohne Link"}, {"url": "ftp://x"}], "notiz": "  Hallo  "}
    erg = tc.markt_pruefen(eingabe, {"rahmen": RAHMEN}, HEUTE)
    m = erg["markt"]
    assert erg["uebernommen"] == 3 and len(erg["verworfen"]) == 3
    assert {a["anbieter"] for a in m["angebote"]} == {"Günstig GmbH", "Börse AG", "Link"}
    assert "quelle" not in next(a for a in m["angebote"] if a["anbieter"] == "Link")
    assert set(m["rahmen"]["jahre"]) == {"2026", "2027"} and m["rahmen"]["terminmarkt"]["base_eur_mwh"] == 95
    assert m["rahmen"]["grundversorgung"]["ap_ct"] == 41 and m["stand"] == HEUTE and m["notiz"] == "Hallo"
    assert [q["titel"] for q in m["quellen"]] == ["https://example.org", "Ohne Link"]
    # ergänzen statt ersetzen: gleiche Kennung wird ersetzt, andere bleiben
    erg2 = tc.markt_pruefen({"ersetzen": False, "angebote": [{"art": "fest", "anbieter": "Neu", "ap_ct": 31}]}, m,
                            HEUTE)
    assert len(erg2["markt"]["angebote"]) == 4 and erg2["markt"]["notiz"] == "Hallo"
    # nur Rahmenwerte: Angebote und Stand der Recherche bleiben
    erg3 = tc.markt_pruefen({"rahmen": {"terminmarkt": {"base_eur_mwh": 88, "jahr": 2027}}}, erg2["markt"], "2026-12-30")
    assert len(erg3["markt"]["angebote"]) == 4 and erg3["markt"]["stand"] == HEUTE and erg3["uebernommen"] == 0
    assert erg3["markt"]["rahmen"]["terminmarkt"]["base_eur_mwh"] == 88


def test_einstellungen_pruefen():
    e = tc.einstellungen_pruefen({"smart_meter": "JA", "schwelle_eur": "80", "auto_kwh_h": 7}, {})
    assert e == {"smart_meter": "ja", "schwelle_eur": 80.0, "auto_kwh_h": 7.0}
    assert tc.einstellungen_pruefen({"schwelle_eur": None}, e) == {"smart_meter": "ja", "auto_kwh_h": 7.0}
    assert tc.einstellungen_pruefen({"smart_meter": "vielleicht"}, {})["smart_meter"] == "unbekannt"
    with pytest.raises(ValueError):
        tc.einstellungen_pruefen({"auto_kwh_h": 50}, {})
