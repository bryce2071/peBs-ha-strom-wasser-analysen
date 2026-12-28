"""Tarif-Check (ab 1.30.0): Lohnt sich ein anderer Stromtarif – fest oder dynamisch? Jede Woche mit Rechenweg.

Ohne Home Assistant. Eingaben:

- ``strom``: Ergebnis von ``strom.auswerten`` – aktueller Vertrag mit Fristen, Verbrauch der letzten 365 Tage,
  Preisstufen und der Vergleich mit der Grundversorgung,
- ``stunden``: Netzbezug je Stunde aus der Langzeitstatistik (Unix-Sekunden UTC → kWh, schon bereinigt),
- ``wallbox``: geladene Energie der Wallbox je Stunde (gleiches Format, darf fehlen),
- ``spot``: Day-Ahead-Börsenpreis DE-LU je Stunde (Unix-Sekunden UTC → €/MWh netto, wie im Speicher),
- ``tc``: gespeicherte Tarif-Check-Daten: ``markt`` (von Claude recherchierte Angebote, örtliche Preisbestandteile,
  Terminmarkt, Quellen – Dienst ``tarifcheck_eintragen``) und ``einstellungen`` (Smart Meter, Schwelle).

Örtliche Werte (Netzentgelt, Konzessionsabgabe, Grundversorgung) stehen nie im Code: Sie kommen aus ``markt.rahmen``,
gespeichert in Home Assistant. Bundesweite Werte (Umlagen, Stromsteuer, Preisobergrenzen) stehen mit Quelle in
``wissen.TARIF``. Alles ist eine sachliche Rechnung – keine Energie- oder Finanzberatung.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import wissen
from .hilfen import d, iso, plus_monate

MWST = 0.19
SCHWELLE_EUR = 50.0          # ab so viel Ersparnis im Jahr heißt es „lohnt sich“
RECHERCHE_ALT_TAGE = 14      # ältere Recherche: Hinweis in der Karte, Angebote zählen trotzdem
FENSTER_MONATE = 4           # Wechselfenster öffnet vier Monate vor dem Vertragsende …
PUFFER_TAGE = 14             # … und schließt zwei Wochen vor dem letzten Kündigungstag
FRIST_WARNEN_TAGE = 42       # Hinweis „Kündigungsfrist naht“ sechs Wochen vorher
AUTO_VON, AUTO_BIS = 18, 7   # Nachtfenster fürs Auto: 18 bis 7 Uhr
AUTO_MAX_KWH_H = 10.0        # Wallbox 11 kW, das Auto lädt höchstens gut 10 kW
GRENZE_WALLBOX_H = 11.5      # mehr lädt keine Wallbox in einer Stunde – sonst Sprung in der Statistik
MIN_TAGE = 14                # weniger Tage mit Stundenwerten: keine Aussage zum dynamischen Tarif
WINTER = (11, 12, 1, 2)
HEIZMONATE = (10, 11, 12, 1, 2, 3)  # ganze Tage mit 0 kWh sind dann ein Ausfall des Lesekopfs, kein Verbrauch
MITTAG = range(10, 16)
ABEND = range(17, 21)
BERICHTE_MAX = 60
# ab 1.31.0: Bleiben für den Strom selbst weniger als zwei Drittel des Terminmarktpreises (Grundlast), wirkt ein
# Angebot zu günstig – vermutlich veraltet oder nicht für die eigene Postleitzahl. Die günstigsten Neukundentarife
# lagen Ende 2026 bei etwa 65–80 %, darunter geht es auch mit frühem Einkauf kaum auf.
ZU_GUENSTIG_ANTEIL = 2 / 3
MONATE_KURZ =("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")


# ---------------------------------------------------------------- kleine Helfer

def _z(x: Any) -> float | None:
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def _r(x: float | None, stellen: int = 2) -> float | None:
    return None if x is None else round(float(x), stellen)


def _de(tag: dt.date | str | None) -> str:
    t = d(tag)
    return t.strftime("%d.%m.%Y") if t else "?"


def _rund(x: float, stellen: int) -> Decimal:
    """Kaufmännisch runden (0,5 aufwärts) – wie die Zahlen in der Karte."""
    return Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-stellen), rounding=ROUND_HALF_UP)


def _zahl(x: float | None, stellen: int = 2) -> str:
    if x is None:
        return "?"
    return f"{_rund(x, stellen):,.{stellen}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _eur(x: float | None, stellen: int = 0) -> str:
    if x is None:
        return "?"
    s = _zahl(abs(x), stellen)
    return f"{'−' if x < 0 and s.strip('0,.') else ''}{s} €"


def _ct(x: float | None, stellen: int = 2) -> str:
    return "?" if x is None else f"{_zahl(x, stellen)} ct"


def _ct3(x: float | None) -> str:
    """ct mit drei Nachkommastellen, wo sie etwas sagen (Umlagen 2,946 ct), sonst zwei (19,69 ct)."""
    if x is None:
        return "?"
    return f"{_zahl(x, 3).removesuffix('0')} ct"


def _kwh(x: float | None) -> str:
    return "?" if x is None else f"{_zahl(x, 0)} kWh"


def _lokal(h: int, tz: dt.tzinfo | None) -> dt.datetime:
    return dt.datetime.fromtimestamp(int(h), tz or dt.UTC)


def _mitternacht(tag: dt.date, tz: dt.tzinfo | None) -> int:
    return int(dt.datetime.combine(tag, dt.time(), tz or dt.UTC).timestamp())


def _slug(*teile: Any) -> str:
    return "_".join(re.sub(r"[^a-z0-9]+", "", str(t).lower()) for t in teile if t not in (None, ""))[:60]


def woche(tag: dt.date) -> str:
    j, w, _ = tag.isocalendar()
    return f"{j}-W{w:02d}"


# ---------------------------------------------------------------- Preisbestandteile

def _jahre(rahmen: dict[str, Any] | None) -> dict[int, dict[str, Any]]:
    """Örtliche Bestandteile je Jahr aus der Recherche (Netzentgelt, Netz-Grundpreis, Konzessionsabgabe, Messstelle)."""
    aus: dict[int, dict[str, Any]] = {}
    for k, w in ((rahmen or {}).get("jahre") or {}).items():
        try:
            j = int(str(k)[:4])
        except ValueError:
            continue
        if isinstance(w, dict) and _z(w.get("netz_ap_ct")) is not None:
            aus[j] = w
    return aus


def _naechstes(werte: dict[int, Any], jahr: int) -> tuple[int | None, Any]:
    """Wert für das Jahr – fehlt es, der des nächstgelegenen Jahres (bei Gleichstand das spätere)."""
    if not werte:
        return None, None
    if jahr in werte:
        return jahr, werte[jahr]
    j = min(werte, key=lambda x: (abs(x - jahr), -x))
    return j, werte[j]


def bestandteile(rahmen: dict[str, Any] | None, jahr: int) -> dict[str, Any] | None:
    """Fester Anteil je kWh (netto) für ein Jahr: Netzentgelt + Konzessionsabgabe (örtlich, aus der Recherche) plus
    Umlagen und Stromsteuer (bundesweit, wissen.TARIF). None ohne örtliche Werte – dann rechnet der Check mit der
    Pauschale aus den Einstellungen."""
    ort_jahr, ort = _naechstes(_jahre(rahmen), jahr)
    if not ort:
        return None
    t = wissen.TARIF
    _, umlagen = _naechstes(t["umlagen_ct"], jahr)
    _, steuer = _naechstes(t["stromsteuer_ct"], jahr)
    netz = _z(ort.get("netz_ap_ct")) or 0.0
    konz = _z(ort.get("konzession_ct")) or 0.0
    summe = netz + konz + umlagen + steuer
    return {"jahr": jahr, "netz_ct": netz, "konzession_ct": konz, "umlagen_ct": umlagen, "stromsteuer_ct": steuer,
            "summe_netto_ct": round(summe, 4), "summe_brutto_ct": round(summe * (1 + MWST), 4),
            "netz_gp_jahr": _z(ort.get("netz_gp_jahr")) or 0.0, "messstelle_jahr": _z(ort.get("messstelle_jahr")) or 0.0,
            "aus_jahr": ort_jahr, "quelle": ort.get("quelle"), "stand": ort.get("stand")}


# ---------------------------------------------------------------- Vertrag und Wechselfenster

def wechselfenster(akt: dict[str, Any], heute: dt.date) -> dict[str, Any]:
    """Wann ein Wechsel geht: vor dem Fenster, im Fenster, knapp, verpasst oder monatlich kündbar."""
    frist = max(1, round(_z(akt.get("kuendigungsfrist_monate")) or 1))
    lieferant = akt.get("lieferant") or "deinem Lieferanten"
    if akt.get("monatlich_kuendbar"):
        ab = plus_monate(heute, frist)
        return {"status": "monatlich", "wechsel_ab": iso(ab), "kuendigen_bis": iso(heute), "frist_monate": frist,
                "text": f"Dein Vertrag ist mit {frist} Monat Frist kündbar – ein Wechsel geht jederzeit, frühestens "
                        f"zum {_de(ab)}. Der neue Anbieter kündigt für dich."}
    ende = d(akt.get("naechstes_ende")) or d(akt.get("mindestlaufzeit_bis"))
    if not ende:
        return {"status": "unbekannt", "text": "Vertragsende unbekannt – Laufzeit und Kündigungsfrist unter „Strom“ "
                                               "von Hand eintragen."}
    wechsel_ab = ende + dt.timedelta(days=1)
    kb = d(akt.get("kuendigen_bis")) or (plus_monate(wechsel_ab, -frist) - dt.timedelta(days=1))
    von = plus_monate(wechsel_ab, -FENSTER_MONATE)
    bis = kb - dt.timedelta(days=PUFFER_TAGE)
    f = {"wechsel_ab": iso(wechsel_ab), "vertragsende": iso(ende), "kuendigen_bis": iso(kb), "fenster_von": iso(von),
         "fenster_bis": iso(bis), "frist_monate": frist, "tage_bis_frist": (kb - heute).days,
         "tage_bis_fenster": max(0, (von - heute).days), "geschaetzt": bool(akt.get("laufzeit_geschaetzt"))}
    if heute < von:
        f.update(status="vor_fenster",
                 text=f"Wechseln kannst du zum {_de(wechsel_ab)}. Am besten zwischen {_de(von)} und {_de(bis)} einen "
                      f"neuen Vertrag mit Lieferbeginn {_de(wechsel_ab)} abschließen – der neue Anbieter kündigt dann "
                      f"für dich (letzter Kündigungstag {_de(kb)}).")
    elif heute <= bis:
        f.update(status="im_fenster",
                 text=f"Jetzt ist die richtige Zeit: neuen Vertrag mit Lieferbeginn {_de(wechsel_ab)} abschließen – "
                      f"spätestens bis {_de(bis)}, damit der neue Anbieter bis {_de(kb)} bei {lieferant} kündigen kann.")
    elif heute <= kb:
        f.update(status="knapp",
                 text=f"Knapp: Bis {_de(kb)} muss die Kündigung bei {lieferant} sein. Selbst kündigen (E-Mail reicht) "
                      f"oder sofort neu abschließen – sonst läuft der Vertrag über den {_de(ende)} hinaus weiter.")
    else:
        f.update(status="verpasst",
                 text=f"Der letzte Kündigungstag ({_de(kb)}) ist vorbei. Nach dem {_de(ende)} ist der Vertrag mit "
                      f"{frist} Monat Frist kündbar (§ 309 Nr. 9 BGB).")
    return f


def _ap_2027(ap: float, akt: dict[str, Any], strom: dict[str, Any], heute: dt.date) -> tuple[float, dict | None]:
    """Arbeitspreis auf dem Stand der Steuern von 2027: Die Stromsteuer sinkt 2027 auf 0,1 ct/kWh und Lieferanten
    müssen das weitergeben. Neue Angebote rechnen schon damit – damit der Vergleich fair ist, zieht der Check die
    Senkung beim eigenen Vertrag ab, solange keine neuere Preisstufe ab 2027 bekannt ist."""
    st = wissen.STROM["stromsteuer"]
    ab, bis = d(st["ab"]), d(st["befristet_bis"])
    if not ab or not bis or heute > bis:
        return ap, None
    beginn = d(akt.get("beginn") or akt.get("von"))
    if beginn and beginn >= ab:
        return ap, None
    stufen = [p for p in strom.get("preise") or [] if p.get("lieferant") == akt.get("lieferant") and p.get("von")]
    if any(d(p["von"]) and d(p["von"]) >= ab for p in stufen):
        return ap, None
    senkung = round((st["bis_2026_ct"] - st["ab_2027_ct"]) * (1 + st["mwst"]), 4)
    return round(ap - senkung, 4), {"senkung_ct": senkung, "ab": st["ab"], "bis": st["befristet_bis"],
                                    "ap_ct": ap, "ap_neu_ct": round(ap - senkung, 4)}


def vertrag(strom: dict[str, Any], heute: dt.date) -> dict[str, Any] | None:
    akt = strom.get("aktuell")
    kwh = _z(strom.get("kwh_jahr"))
    if not akt or not _z(akt.get("ap_ct_brutto")) or not kwh:
        return None
    ap = float(akt["ap_ct_brutto"])
    gp = _z(akt.get("gp_monat_brutto")) or 0.0
    ap_v, steuer = _ap_2027(ap, akt, strom, heute)
    arbeit, grund = kwh * ap_v / 100, 12 * gp
    rechenweg = [(f"{_kwh(kwh)} × {_ct(ap_v)} = {_eur(arbeit, 2)} Arbeitspreis + 12 × {_eur(gp, 2)} = "
                  f"{_eur(grund, 2)} Grundpreis → {_eur(arbeit + grund, 2)} im Jahr")]
    if steuer:
        rechenweg.insert(0, f"Arbeitspreis {_ct(ap)} − {_ct(steuer['senkung_ct'])} Stromsteuer-Senkung ab "
                            f"{_de(steuer['ab'])} = {_ct(ap_v)} (Lieferanten müssen die Senkung weitergeben; neue "
                            "Angebote rechnen schon damit)")
    bonus = _z(akt.get("bonus_eur")) or 0.0
    return {"lieferant": akt.get("lieferant"), "tarif": akt.get("tarif"), "beginn": akt.get("beginn") or akt.get("von"),
            "ap_ct": ap, "ap_vergleich_ct": ap_v, "gp_monat": gp, "bonus_eur": bonus or None,
            "bonus_datum": akt.get("bonus_datum"), "preisgarantie_bis": akt.get("preisgarantie_bis"),
            "laufzeit_geschaetzt": bool(akt.get("laufzeit_geschaetzt")), "kwh_jahr": round(kwh),
            "kwh_quelle": strom.get("kwh_jahr_quelle"), "kosten_jahr": round(arbeit + grund, 2),
            "kosten_jahr_heute": round(kwh * ap / 100 + grund, 2), "steuer2027": steuer, "rechenweg": rechenweg,
            "fenster": wechselfenster(akt, heute), "dokumente": (akt.get("dokumente") or [])[:4]}


# ---------------------------------------------------------------- Festpreis-Angebote

def _grundversorgung(rahmen: dict[str, Any] | None, strom: dict[str, Any], kwh: float) -> dict[str, Any] | None:
    gv = (rahmen or {}).get("grundversorgung") or {}
    if _z(gv.get("ap_ct")):
        ap, gp = float(gv["ap_ct"]), _z(gv.get("gp_monat")) or 0.0
        return {"name": gv.get("name") or "Grundversorgung", "ap_ct": ap, "gp_monat": gp,
                "kosten_jahr": round(kwh * ap / 100 + 12 * gp, 2), "stand": gv.get("stand") or "",
                "quelle": gv.get("quelle")}
    alt = (strom.get("vergleich") or {}).get("grundversorgung")
    if alt and alt.get("ap_ct"):
        return {**alt, "kosten_jahr": round(kwh * alt["ap_ct"] / 100 + 12 * (alt.get("gp_monat") or 0), 2)}
    return None


def angebot_name(a: dict[str, Any] | None) -> str:
    """„Anbieter Tarif“ – ohne den Anbieter doppelt, wenn der Tarifname schon mit ihm beginnt (ab 1.31.0)."""
    anb = str((a or {}).get("anbieter") or "").strip()
    tarif = str((a or {}).get("tarif") or "").strip()
    if anb and tarif.lower().startswith(anb.lower()):
        return tarif
    return f"{anb} {tarif}".strip()


def strom_anteil(jahr_brutto: float, kwh: float, b: dict[str, Any] | None) -> float | None:
    """Was von einem Angebot (Jahreskosten ohne Bonus) für den Strom selbst bleibt, netto in ct je kWh: Kosten ohne
    Mehrwertsteuer minus Netzentgelt, Konzessionsabgabe, Umlagen, Stromsteuer, Netz-Grundpreis und Messstelle, geteilt
    durch die Menge. Über die Jahreskosten, damit Tarife mit kleinem Grundpreis und höherem Arbeitspreis fair zählen."""
    if not b or not kwh:
        return None
    rest = jahr_brutto / (1 + MWST) - kwh * b["summe_netto_ct"] / 100 - b["netz_gp_jahr"] - b["messstelle_jahr"]
    return rest / kwh * 100


def _pruefung(rahmen: dict[str, Any] | None, v: dict[str, Any]) -> dict[str, Any] | None:
    """Vergleichsgrößen für „wirkt zu günstig“: Terminmarktpreis (Grundlast) und feste Bestandteile desselben Jahres."""
    tm = (rahmen or {}).get("terminmarkt") or {}
    base = _z(tm.get("base_eur_mwh"))
    wechsel = d((v.get("fenster") or {}).get("wechsel_ab"))
    jahr = int(_z(tm.get("jahr")) or 0) or (wechsel.year if wechsel else 0)
    b = bestandteile(rahmen, jahr) if base and jahr else None
    if not b:
        return None
    return {"jahr": jahr, "tm_ct": base / 10, "b": b, "stand": tm.get("stand")}


def festpreis(angebote: list[dict[str, Any]], v: dict[str, Any], gv: dict[str, Any] | None, schwelle: float,
              rahmen: dict[str, Any] | None = None) -> dict[str, Any]:
    kwh = v["kwh_jahr"]
    basis = v["kosten_jahr"]
    pruef = _pruefung(rahmen, v)
    zeilen = []
    nur_zu_guenstig = 0  # Angebote, die nur wegen „wirkt zu günstig“ nicht als bestes zählen
    for a in angebote:
        if a.get("art") not in ("fest", "variabel"):
            continue
        ap, gp, bonus = _z(a.get("ap_ct")), _z(a.get("gp_monat")) or 0.0, _z(a.get("bonus_eur")) or 0.0
        if not ap or not 5 <= ap <= 100:
            continue
        arbeit, grund = kwh * ap / 100, 12 * gp
        jahr2 = arbeit + grund
        jahr1 = jahr2 - bonus
        warn = []
        if a.get("art") == "variabel":
            warn.append("Kein Festpreis – der Preis kann sich jeden Monat ändern.")
        if a.get("vorkasse"):
            warn.append("Vorkasse oder Paket – das Geld liegt beim Anbieter, bei einer Pleite ist es weg.")
        mx = _z(a.get("max_kwh"))
        if mx and mx < kwh:
            warn.append(f"Laut Anbieter nur bis {_kwh(mx)} im Jahr – passt nicht zu deinem Verbrauch.")
        pg = _z(a.get("preisgarantie_monate"))
        if pg is not None and pg < 12:
            warn.append(f"Preisgarantie nur {pg:.0f} Monate.")
        if not a.get("plz_geprueft"):
            warn.append("Preis nicht für deine Postleitzahl und deinen Verbrauch geprüft – beim Anbieter nachrechnen.")
        # ab 1.31.0: Kann der Preis aufgehen? Was bleibt für den Strom selbst, verglichen mit dem Terminmarkt
        anteil = strom_anteil(jahr2, kwh, pruef["b"]) if pruef else None
        quote = anteil / pruef["tm_ct"] if anteil is not None and pruef["tm_ct"] > 0 else None
        zu_guenstig = quote is not None and quote < ZU_GUENSTIG_ANTEIL
        anteil_weg = None
        if anteil is not None:
            b = pruef["b"]
            anteil_weg = (f"Für den Strom selbst: {_eur(jahr2, 2)} ÷ 1,19 = {_eur(jahr2 / (1 + MWST), 2)} − "
                          f"{_kwh(kwh)} × {_ct3(b['summe_netto_ct'])} (Netz, Konzession, Umlagen, Stromsteuer "
                          f"{pruef['jahr']}) − {_eur(b['netz_gp_jahr'], 2)} Netz-Grundpreis − "
                          f"{_eur(b['messstelle_jahr'], 2)} Messstelle = {_ct(anteil)} netto je kWh; Terminmarkt "
                          f"{pruef['jahr']} (Grundlast): {_ct(pruef['tm_ct'])} → {quote * 100:.0f} %")
            if zu_guenstig:
                anteil_weg += " – weniger als zwei Drittel, wirkt zu günstig"
        if zu_guenstig and a.get("plz_geprueft"):
            warn.append(f"Auffällig günstig: Für den Strom selbst bleiben nur {_ct(anteil)} netto je kWh, am "
                        f"Terminmarkt kostet Grundlast-Strom für {pruef['jahr']} {_ct(pruef['tm_ct'])} – Preisgarantie "
                        "und Bedingungen genau lesen.")
        elif zu_guenstig:
            warn.append(f"Wirkt zu günstig: Für den Strom selbst blieben nur {_ct(anteil)} netto je kWh, am "
                        f"Terminmarkt kostet Grundlast-Strom für {pruef['jahr']} {_ct(pruef['tm_ct'])} "
                        f"({quote * 100:.0f} %). Vermutlich veraltet oder nicht für deine Postleitzahl – zählt "
                        "deshalb nicht als bestes Angebot.")
        sonst_geeignet = a.get("art") == "fest" and not a.get("vorkasse") and not (mx and mx < kwh)
        geeignet = sonst_geeignet and not (zu_guenstig and not a.get("plz_geprueft"))
        if sonst_geeignet and not geeignet:
            nur_zu_guenstig += 1
        weg = (f"{_kwh(kwh)} × {_ct(ap)} = {_eur(arbeit, 2)} + 12 × {_eur(gp, 2)} = {_eur(grund, 2)} → "
               f"{_eur(jahr2, 2)} im Jahr")
        if bonus:
            weg += f"; 1. Jahr mit Bonus: {_eur(jahr2, 2)} − {_eur(bonus, 2)} = {_eur(jahr1, 2)}"
        zeilen.append({
            "id": a.get("id") or _slug(a.get("anbieter"), a.get("tarif")), "anbieter": a.get("anbieter"),
            "tarif": a.get("tarif"), "art": a.get("art"), "ap_ct": ap, "gp_monat": gp, "bonus_eur": bonus or None,
            "bonus_text": a.get("bonus_text"), "preisgarantie_monate": pg, "preisgarantie_art": a.get("preisgarantie_art"),
            "laufzeit_monate": _z(a.get("laufzeit_monate")), "kuendigungsfrist": a.get("kuendigungsfrist"),
            "oeko": a.get("oeko"), "hinweis": a.get("hinweis"), "quelle": a.get("quelle"),
            "quelle_name": a.get("quelle_name"), "geprueft": a.get("geprueft"), "plz_geprueft": bool(a.get("plz_geprueft")),
            "jahr1": round(jahr1, 2), "jahr2": round(jahr2, 2), "ersparnis1": round(basis - jahr1, 2),
            "ersparnis2": round(basis - jahr2, 2), "ct_effektiv1": round(jahr1 / kwh * 100, 2),
            "warnungen": warn, "geeignet": geeignet, "rechenweg": weg,
            "strom_anteil_ct": _r(anteil, 3), "strom_anteil_quote": _r(quote, 3), "zu_guenstig": zu_guenstig,
            "anteil_weg": anteil_weg})
    zeilen.sort(key=lambda z: (not z["geeignet"], z["jahr1"]))
    geeignete = [z for z in zeilen if z["geeignet"]]
    bestes = geeignete[0] if geeignete else None
    guenstiger = [z for z in geeignete if z["ersparnis1"] >= schwelle]

    fenster = v["fenster"]
    if not zeilen:
        status = "keine_angebote"
    elif not guenstiger:
        status = "lohnt_nicht"
    elif fenster.get("status") in ("im_fenster", "knapp", "monatlich", "verpasst"):
        status = "lohnt_jetzt"
    else:
        status = "lohnt_spaeter"
    name = angebot_name(bestes) if bestes else ""
    if status == "lohnt_jetzt":
        text = (f"Würde sich jetzt rentieren: {name} – ≈ {_eur(bestes['ersparnis1'])} weniger im 1. Jahr als dein "
                f"Vertrag (ab dem 2. Jahr ≈ {_eur(bestes['ersparnis2'])}). {fenster.get('text', '')}")
    elif status == "lohnt_spaeter":
        text = (f"Würde sich rentieren: {'Ein Angebot ist' if len(guenstiger) == 1 else f'{len(guenstiger)} Angebote sind'} "
                f"mindestens {_eur(schwelle)} günstiger, am meisten spart {name} (≈ {_eur(bestes['ersparnis1'])} im "
                f"1. Jahr). Wechseln geht aber erst zum {_de(fenster.get('wechsel_ab'))} – Neukundenpreise ändern "
                f"sich bis dahin noch oft. Entscheidend ist, was zwischen {_de(fenster.get('fenster_von'))} und "
                f"{_de(fenster.get('fenster_bis'))} angeboten wird; ich schaue jede Woche nach.")
    elif status == "lohnt_nicht":
        text = (f"Lohnt sich nicht: Kein Festpreis-Angebot ist mindestens {_eur(schwelle)} im Jahr günstiger als dein "
                f"Vertrag ({_eur(basis)} im Jahr). Dein Vertrag passt.")
        if bestes:
            text += (f" Am nächsten dran: {name} mit {_eur(bestes['jahr1'])} im 1. Jahr "
                     f"({'+' if bestes['ersparnis1'] < 0 else '−'}{_eur(abs(bestes['ersparnis1']))} gegenüber deinem).")
    else:
        text = "Noch keine Angebote recherchiert – die wöchentliche Recherche trägt sie ein."
    if nur_zu_guenstig:
        n = nur_zu_guenstig
        text += (f" {'Ein Angebot wirkt' if n == 1 else f'{n} Angebote wirken'} zu günstig (weniger als zwei Drittel "
                 f"des Terminmarktpreises für den Strom selbst) und {'zählt' if n == 1 else 'zählen'} deshalb nicht "
                 "als bestes Angebot.")
    if gv:
        gv = {**gv, "differenz": round(gv["kosten_jahr"] - basis, 2)}
    return {"status": status, "text": text, "angebote": zeilen, "bestes": bestes, "guenstiger": len(guenstiger),
            "basis": basis, "grundversorgung": gv, "schwelle": schwelle, "zu_guenstig": nur_zu_guenstig,
            "pruefung": ({"jahr": pruef["jahr"], "terminmarkt_ct": round(pruef["tm_ct"], 3), "stand": pruef["stand"],
                          "grenze": round(ZU_GUENSTIG_ANTEIL, 3)} if pruef else None)}


# ---------------------------------------------------------------- Dynamischer Tarif

MUSTER_DYNAMISCH = wissen.TARIF["muster_dynamisch"]


def _dyn_angebote(angebote: list[dict[str, Any]]) -> list[dict[str, Any]]:
    aus = []
    for a in angebote:
        if a.get("art") != "dynamisch":
            continue
        gp = _z(a.get("gp_monat"))
        auf = _z(a.get("aufschlag_ct"))
        if auf is None and _z(a.get("aufschlag_netto_ct")) is not None:
            auf = float(a["aufschlag_netto_ct"]) * (1 + MWST)
        if gp is None or auf is None or not -5 <= auf <= 30 or not 0 <= gp <= 60:
            continue
        aus.append({**a, "gp_monat": gp, "aufschlag_ct": auf})
    return aus


def _wallbox_bereinigen(wallbox: dict[Any, float] | None) -> dict[int, float]:
    return {int(h): float(w) for h, w in (wallbox or {}).items() if w is not None and 0 <= float(w) <= GRENZE_WALLBOX_H}


def _auto_verschieben(stunden: dict[int, float], wallbox: dict[int, float], spot: dict[int, float],
                      gueltig: set[int], tz: dt.tzinfo | None, max_kwh: float) -> dict[str, Any] | None:
    """Was spart es, wenn das Auto nachts nur in den günstigsten Stunden lädt? Je Nacht (18 bis 7 Uhr) wird der
    Netzstrom fürs Auto (höchstens so viel, wie in der Stunde aus dem Netz kam) auf die billigsten Stunden derselben
    Nacht verteilt, höchstens ``max_kwh`` je Stunde. Gespart wird nur der Börsenpreis-Anteil."""
    if not wallbox:
        return None
    naechte: dict[dt.date, list[int]] = defaultdict(list)
    for h in gueltig:
        t = _lokal(h, tz)
        if t.hour >= AUTO_VON:
            naechte[t.date()].append(h)
        elif t.hour < AUTO_BIS:
            naechte[t.date() - dt.timedelta(days=1)].append(h)
    gespart = kwh_auto = 0.0
    monate: dict[str, float] = defaultdict(float)
    je_nacht: dict[str, float] = {}
    for tag, hs in naechte.items():
        auto = {h: min(wallbox.get(h, 0.0), stunden.get(h, 0.0)) for h in hs}
        menge = sum(auto.values())
        if menge < 0.5:
            continue
        vorher = sum(e * spot[h] for h, e in auto.items())
        rest, nachher = menge, 0.0
        for h in sorted(hs, key=lambda x: spot[x]):
            teil = min(max_kwh, rest)
            nachher += teil * spot[h]
            rest -= teil
            if rest <= 1e-9:
                break
        diff = (vorher - nachher) / 10 * (1 + MWST) / 100  # €/MWh → ct/kWh → €
        gespart += diff
        kwh_auto += menge
        monate[f"{tag.year:04d}-{tag.month:02d}"] += diff
        je_nacht[tag.isoformat()] = diff
    if kwh_auto < 1:
        return None
    return {"gespart": round(gespart, 2), "kwh_auto": round(kwh_auto, 1),
            "je_kwh_ct": round(gespart / kwh_auto * 100, 2), "monate": {m: round(x, 2) for m, x in monate.items()},
            "naechte": len(je_nacht), "_je_nacht": je_nacht}


def dynamisch(stunden: dict[int, float], wallbox: dict[Any, float] | None, spot: dict[int, float],
              v: dict[str, Any], angebote: list[dict[str, Any]], rahmen: dict[str, Any] | None,
              einstellungen: dict[str, Any], pauschale: dict[str, float], heute: dt.date, tz: dt.tzinfo | None,
              wallbox_12m_kwh: float | None, fest_bestes: dict[str, Any] | None, schwelle: float,
              ausstattung: dict[str, bool] | None = None) -> dict[str, Any]:
    """Hätte ein dynamischer Tarif in den letzten 12 Monaten weniger gekostet als dein Festpreis – und wie sieht es
    gerade aus? Rechnet je Stunde mit deinem Netzbezug und dem Börsenpreis; Tage ohne Stundenwerte werden aus dem
    Jahresverbrauch geschätzt (mittlerer Börsenpreis dieser Tage × dein Tagesprofil)."""
    aus_ = ausstattung or {}
    start_tag = heute - dt.timedelta(days=365)
    t0, t1 = _mitternacht(start_tag, tz), _mitternacht(heute, tz)
    roh = {h: w for h, w in stunden.items() if t0 <= h < t1 and h in spot}
    # ganze Tage mit 0 kWh in der Heizzeit: Ausfall des Lesekopfs, kein echter Verbrauch
    tage_summe: dict[dt.date, float] = defaultdict(float)
    for h, w in roh.items():
        tage_summe[_lokal(h, tz).date()] += w
    ausfall = {t for t, s in tage_summe.items() if s <= 0 and t.month in HEIZMONATE}
    gem = {h: w for h, w in roh.items() if _lokal(h, tz).date() not in ausfall}
    tag_von = {h: _lokal(h, tz) for h in gem}
    gemessen_tage = {t.date() for t in tag_von.values()}
    tage_mess = len(gemessen_tage)
    if tage_mess < MIN_TAGE:
        return {"status": "keine_daten", "tage": tage_mess,
                "text": f"Noch zu wenig Stundenwerte (an {tage_mess} Tagen) – nach {MIN_TAGE} Tagen gibt es eine "
                        "Aussage. Die Stundenwerte kommen aus dem Energie-Dashboard (Netzbezug)."}
    kwh_jahr = _z(v.get("kwh_jahr")) or 0.0
    ap, gp = v["ap_ct"], v["gp_monat"]
    # Dein Festpreis je Tag: ab 2027 mit gesenkter Stromsteuer (die Lieferanten müssen sie weitergeben)
    st27 = v.get("steuer2027") or {}
    ab27 = d(st27.get("ab")) if st27 else None

    def ap_am(tag: dt.date) -> float:
        return v["ap_vergleich_ct"] if ab27 and tag >= ab27 else ap

    # --- Verbrauchsmuster (gemessene Stunden)
    kwh_mess = sum(gem.values())
    je_monat: dict[str, dict[str, float]] = defaultdict(lambda: {"kwh": 0.0, "spot_kwh": 0.0, "spot": 0.0, "n": 0})
    je_stunde: dict[int, dict[str, float]] = defaultdict(lambda: {"kwh": 0.0, "spot": 0.0, "n": 0})
    tage_je_monat: dict[str, set] = defaultdict(set)
    kwh_je_jahr: dict[int, float] = defaultdict(float)
    for h, w in gem.items():
        t = tag_von[h]
        mk = f"{t.year:04d}-{t.month:02d}"
        m = je_monat[mk]
        m["kwh"] += w
        m["spot_kwh"] += w * spot[h] / 10
        m["spot"] += spot[h] / 10
        m["n"] += 1
        s = je_stunde[t.hour]
        s["kwh"] += w
        s["spot"] += spot[h] / 10
        s["n"] += 1
        tage_je_monat[mk].add(t.date())
        kwh_je_jahr[t.year] += w
    spot_mittel = sum(spot[h] for h in gem) / len(gem) / 10
    spot_gew = sum(w * spot[h] for h, w in gem.items()) / 10 / kwh_mess if kwh_mess else spot_mittel
    pf = spot_gew / spot_mittel if spot_mittel > 0 else None
    zaehler = sum(m["spot_kwh"] for m in je_monat.values() if m["kwh"] > 0)
    nenner = sum(m["kwh"] * (m["spot"] / m["n"]) for m in je_monat.values() if m["kwh"] > 0 and m["n"])
    f_tag = zaehler / nenner if nenner > 0 else 1.0  # Tagesprofil: teurere Stunden innerhalb eines Monats

    # --- Tage ohne Stundenwerte: Menge aus dem Jahresverbrauch, Preis aus dem Börsenpreis dieser Tage
    fehlend = [start_tag + dt.timedelta(days=i) for i in range(365)
               if start_tag + dt.timedelta(days=i) not in gemessen_tage]
    spot_tag: dict[dt.date, list[float]] = defaultdict(list)
    for h, p in spot.items():
        if t0 <= h < t1:
            spot_tag[_lokal(h, tz).date()].append(p / 10)
    fehl_preis = {t: sum(spot_tag[t]) / len(spot_tag[t]) for t in fehlend if spot_tag.get(t)}
    kwh_fehl = max(0.0, kwh_jahr - kwh_mess) if fehlend else 0.0
    kwh_tag_fehl = kwh_fehl / len(fehlend) if fehlend else 0.0
    spot_fehl = sum(fehl_preis.values()) / len(fehl_preis) if fehl_preis else spot_mittel
    kwh_gesamt = kwh_mess + kwh_fehl
    fehl_monate: dict[str, list[dt.date]] = defaultdict(list)
    for t in fehlend:
        fehl_monate[f"{t.year:04d}-{t.month:02d}"].append(t)
        kwh_je_jahr[t.year] += kwh_tag_fehl

    # --- Dein Festpreis auf genau diese Menge (für alle Angebote gleich)
    fix_mess = sum(w * ap_am(tag_von[h].date()) for h, w in gem.items()) / 100
    fix_fehl = sum(kwh_tag_fehl * ap_am(t) for t in fehlend) / 100
    fix = fix_mess + fix_fehl + 12 * gp
    kwh_ab27 = (sum(w for h, w in gem.items() if ab27 and tag_von[h].date() >= ab27)
                + sum(kwh_tag_fehl for t in fehlend if ab27 and t >= ab27))

    # --- fester Anteil je kWh: örtlich (Recherche) + bundesweit, sonst die Pauschale aus den Einstellungen
    jahr_jetzt = heute.year
    b_jetzt = bestandteile(rahmen, jahr_jetzt)
    pauschal = b_jetzt is None
    imsys = _z(einstellungen.get("imsys_jahr")) or _z((rahmen or {}).get("imsys_jahr_brutto")) \
        or wissen.TARIF["imsys_jahr_brutto"]
    konventionell = b_jetzt["messstelle_jahr"] * (1 + MWST) if b_jetzt and b_jetzt["messstelle_jahr"] else \
        wissen.TARIF["mme_jahr_brutto"]
    smart_meter = einstellungen.get("smart_meter") or "unbekannt"
    mehr_messung = 0.0 if smart_meter == "ja" else round(max(0.0, imsys - konventionell), 2)
    b_jahr: dict[int, dict[str, Any] | None] = {}

    def regel(j: int) -> dict[str, Any] | None:
        if j not in b_jahr:
            b_jahr[j] = bestandteile(rahmen, j)
        return b_jahr[j]

    def a_jahr(o: dict[str, Any], j: int) -> float:
        """Alles außer dem Börsenpreis, brutto je kWh, für ein Jahr."""
        if o.get("enthaelt_netz"):
            return float(o["aufschlag_ct"])
        if pauschal:
            return pauschale["aufschlag"]
        return float(o["aufschlag_ct"]) + ((regel(j) or {}).get("summe_brutto_ct") or 0.0)

    def grund_jahr(o: dict[str, Any]) -> float:
        if o.get("enthaelt_netz"):
            return 12 * o["gp_monat"]
        if pauschal:
            return 12 * pauschale["grundpreis"]
        return 12 * o["gp_monat"] + (b_jetzt["netz_gp_jahr"] + b_jetzt["messstelle_jahr"]) * (1 + MWST)

    auto = _auto_verschieben(gem, _wallbox_bereinigen(wallbox), spot, set(gem), tz,
                             _z(einstellungen.get("auto_kwh_h")) or AUTO_MAX_KWH_H)
    auto_jahr = None
    if auto:
        gemessen = auto["kwh_auto"]
        if wallbox_12m_kwh and wallbox_12m_kwh > gemessen:
            # Nächte ohne Stundenwerte mit derselben Ersparnis je kWh hochrechnen (höchstens das Dreifache)
            auto_jahr = round(auto["gespart"] / gemessen * min(wallbox_12m_kwh, gemessen * 3), 2)
        else:
            auto_jahr = auto["gespart"]
    vier = t1 - 28 * 86400
    vier_tag = (heute - dt.timedelta(days=28)).isoformat()
    auto_vier = sum(x for n, x in (auto or {}).get("_je_nacht", {}).items() if n >= vier_tag) if auto else 0.0

    def rechnen(o: dict[str, Any]) -> dict[str, Any]:
        mwst_spot = 1 + MWST if o.get("spot_mwst", True) else 1.0
        spot_kosten = fest_kosten = 0.0
        monate: dict[str, dict[str, float]] = defaultdict(lambda: {"kwh": 0.0, "dyn": 0.0, "fix": 0.0})
        vier_dyn = vier_fix = vier_kwh = vier_spot = 0.0
        for h, w in gem.items():
            t = tag_von[h]
            a_ct = a_jahr(o, t.year)
            sp = spot[h] / 10 * mwst_spot
            fp = ap_am(t.date())
            spot_kosten += w * sp / 100
            fest_kosten += w * a_ct / 100
            m = monate[f"{t.year:04d}-{t.month:02d}"]
            m["kwh"] += w
            m["dyn"] += w * (sp + a_ct) / 100
            m["fix"] += w * fp / 100
            if h >= vier:
                vier_dyn += w * (sp + a_ct) / 100
                vier_fix += w * fp / 100
                vier_kwh += w
                vier_spot += w * spot[h] / 10
        fehl_spot = kwh_fehl * spot_fehl * f_tag * mwst_spot / 100
        fehl_fest = sum(kwh_tag_fehl * a_jahr(o, t.year) for t in fehlend) / 100
        grund = grund_jahr(o)
        bonus = _z(o.get("bonus_eur")) or 0.0
        dyn = spot_kosten + fest_kosten + fehl_spot + fehl_fest + grund + mehr_messung
        a_eff = (fest_kosten + fehl_fest) / kwh_gesamt * 100 if kwh_gesamt else a_jahr(o, jahr_jetzt)
        # Gleichstand: so hoch dürfte der feste Anteil je kWh im Mittel sein, damit dynamisch so viel kostet wie fest
        # (mit Laden in den günstigsten Nachtstunden, wenn eine Wallbox misst – wie das Urteil)
        gleich_ct = (fix + bonus + (auto_jahr or 0.0) - (spot_kosten + fehl_spot) - grund - mehr_messung) \
            / kwh_gesamt * 100 if kwh_gesamt else None
        mon = []
        for mk in sorted(set(monate) | set(fehl_monate)):
            m = monate.get(mk) or {"kwh": 0.0, "dyn": 0.0, "fix": 0.0}
            ft = fehl_monate.get(mk, [])
            fk = kwh_tag_fehl * len(ft)
            fp = [fehl_preis[t] for t in ft if t in fehl_preis]
            fs = sum(fp) / len(fp) if fp else spot_fehl
            erster = dt.date(int(mk[:4]), int(mk[5:7]), 1)
            anteil_grund = (len(tage_je_monat.get(mk, ())) + len(ft)) / 365
            je = je_monat.get(mk)
            dyn_m = (m["dyn"] + fk * (fs * f_tag * mwst_spot + a_jahr(o, erster.year)) / 100
                     + (grund + mehr_messung) * anteil_grund)
            fix_m = m["fix"] + fk * ap_am(erster) / 100 + 12 * gp * anteil_grund
            mon.append({
                "monat": mk, "kwh": round(m["kwh"] + fk, 1), "gemessen_kwh": round(m["kwh"], 1),
                "geschaetzt_kwh": round(fk, 1), "fix": round(fix_m, 2), "dynamisch": round(dyn_m, 2),
                "differenz": round(dyn_m - fix_m, 2),
                "spot_mittel_ct": round(je["spot"] / je["n"], 2) if je and je["n"] else (round(fs, 2) if fp else None),
                "spot_gewichtet_ct": round(je["spot_kwh"] / je["kwh"], 2) if je and je["kwh"] else None,
                "auto_gespart": round(auto["monate"].get(mk, 0.0), 2) if auto else None,
                "geschaetzt": bool(fk) and fk >= m["kwh"]})
        letzte4 = None
        if vier_kwh > 0:
            teil = 28 / 365
            vd = vier_dyn + (grund + mehr_messung) * teil
            vf = vier_fix + 12 * gp * teil
            letzte4 = {"dyn": round(vd, 2), "fix": round(vf, 2), "differenz": round(vd - vf, 2),
                       "kwh": round(vier_kwh, 1), "spot_gewichtet_ct": round(vier_spot / vier_kwh, 2),
                       "differenz_auto": round(vd - vf - auto_vier, 2) if auto else None}
        return {"id": o.get("id") or _slug(o.get("anbieter"), o.get("tarif")), "anbieter": o.get("anbieter"),
                "tarif": o.get("tarif"), "muster": bool(o.get("muster")), "gp_monat": o["gp_monat"],
                "aufschlag_ct": round(float(o["aufschlag_ct"]), 3), "enthaelt_netz": bool(o.get("enthaelt_netz")),
                "quelle": o.get("quelle"), "quelle_name": o.get("quelle_name"), "geprueft": o.get("geprueft"),
                "plz_geprueft": bool(o.get("plz_geprueft")), "hinweis": o.get("hinweis"), "bonus_eur": bonus or None,
                "spot_kosten": round(spot_kosten + fehl_spot, 2),
                "fester_anteil_kosten": round(fest_kosten + fehl_fest, 2), "grund": round(grund, 2),
                "smart_meter_mehr": mehr_messung, "a_eff_ct": round(a_eff, 3),
                "a_jetzt_ct": round(a_jahr(o, jahr_jetzt), 3),
                "a_je_jahr": {str(j): round(a_jahr(o, j), 3) for j in sorted(kwh_je_jahr)},
                "dyn": round(dyn - bonus, 2), "dyn_ohne_bonus": round(dyn, 2), "fix": round(fix, 2),
                "differenz": round(dyn - bonus - fix, 2),
                "differenz_auto": round(dyn - bonus - fix - auto_jahr, 2) if auto_jahr is not None else None,
                "gleichstand_ct": _r(gleich_ct, 3),
                "fehlt_ct": _r(a_eff - gleich_ct, 3) if gleich_ct is not None else None,
                "monate": mon, "letzte4": letzte4, "_o": o}

    liste = _dyn_angebote(angebote)
    muster = not liste
    if muster:
        liste = [{**MUSTER_DYNAMISCH, "muster": True}]
    ergebnisse = sorted((rechnen(o) for o in liste),
                        key=lambda e: e["differenz_auto"] if e["differenz_auto"] is not None else e["differenz"])
    best = ergebnisse[0]
    best_o = best["_o"]
    for e in ergebnisse:
        e.pop("_o", None)

    # --- Terminmarkt: was, wenn die Börsenpreise so kommen, wie sie heute am Terminmarkt gehandelt werden?
    termin = None
    tm = (rahmen or {}).get("terminmarkt") or {}
    if _z(tm.get("base_eur_mwh")) and kwh_jahr and pf:
        j = int(_z(tm.get("jahr")) or jahr_jetzt + 1)
        sp = float(tm["base_eur_mwh"]) / 10 * pf
        mwst_spot = 1 + MWST if best_o.get("spot_mwst", True) else 1.0
        a_t = a_jahr(best_o, j)
        dyn_t = kwh_jahr * (sp * mwst_spot + a_t) / 100 + best["grund"] + best["smart_meter_mehr"]
        fix_t = v["kosten_jahr"]
        termin = {"jahr": j, "base_eur_mwh": float(tm["base_eur_mwh"]), "profilfaktor": round(pf, 3),
                  "spot_ct": round(sp, 2), "a_ct": round(a_t, 3), "dyn": round(dyn_t, 2), "fix": round(fix_t, 2),
                  "differenz": round(dyn_t - fix_t, 2),
                  "differenz_auto": round(dyn_t - fix_t - auto_jahr, 2) if auto_jahr is not None else None,
                  "quelle": tm.get("quelle"), "stand": tm.get("stand"),
                  "text": tm.get("text"),
                  "rechenweg": f"{_kwh(kwh_jahr)} × ({_zahl(float(tm['base_eur_mwh']), 2)} €/MWh ÷ 10 × "
                               f"{_zahl(pf, 3)} für dein Verbrauchsmuster = {_ct(sp)} netto × 1,19 + {_ct(a_t)} "
                               "fester Anteil) + "
                               f"{_eur(best['grund'] + best['smart_meter_mehr'], 2)} Grundgebühren = "
                               f"{_eur(dyn_t, 2)} – dein Festpreis {_eur(fix_t, 2)}"}

    # --- Urteil: mit Laden in den günstigsten Nachtstunden, wenn eine Wallbox misst (evcc kann das von selbst)
    def mit_auto(x: dict[str, Any] | None) -> float | None:
        if not x:
            return None
        return x["differenz_auto"] if x.get("differenz_auto") is not None else x["differenz"]

    diff = mit_auto(best)
    l4 = best["letzte4"]
    l4d, td = mit_auto(l4), mit_auto(termin)
    gegen = []
    if l4d is not None and l4d > 0:
        gegen.append("die letzten 4 Wochen")
    if td is not None and td > 0:
        gegen.append(f"die Terminmarktpreise für {termin['jahr']}")
    if diff <= -schwelle and not gegen:
        status = "lohnt"
    elif abs(diff) < schwelle and (l4d is None or l4d <= schwelle / 4) and (td is None or td < schwelle):
        status = "knapp"
    else:
        status = "lohnt_nicht"
    wer = ("dem günstigsten dynamischen Tarif laut Verivox (Muster, bis echte Angebote recherchiert sind)"
           if best["muster"] else angebot_name(best))

    def mehr_weniger(x: float) -> str:
        return f"≈ {_eur(abs(x))} {'mehr' if x > 0 else 'weniger'}"

    betrag = f"{mehr_weniger(diff)} bezahlt"
    if best["differenz_auto"] is not None:
        betrag += (f" (wenn das Auto nur in den günstigsten Nachtstunden lädt – evcc kann das; ohne Verschieben "
                   f"{mehr_weniger(best['differenz'])})")
    if status == "lohnt":
        text = f"Würde sich jetzt rentieren: Mit {wer} hättest du in den letzten 12 Monaten {betrag}"
    elif status == "knapp":
        text = (f"Kein klarer Vorteil: Mit {wer} hättest du in den letzten 12 Monaten {betrag} – zu wenig für das "
                "Risiko schwankender Preise")
    elif diff < 0:
        text = (f"Ein dynamischer Tarif würde sich jetzt noch nicht sicher rentieren: Mit {wer} hättest du in den "
                f"letzten 12 Monaten {betrag}, aber {' und '.join(gegen) or 'der Abstand'} "
                f"{'sprechen' if gegen else 'spricht'} dagegen")
    else:
        text = (f"Ein dynamischer Tarif würde sich jetzt immer noch nicht rentieren: Mit {wer} hättest du in den "
                f"letzten 12 Monaten {betrag}")
    if l4:
        text += (f". Letzte 4 Wochen: {'+' if l4d > 0 else '−'}{_eur(abs(l4d))} "
                 f"(Börse für deinen Verbrauch Ø {_ct(l4['spot_gewichtet_ct'], 1)} netto)")
    if termin:
        text += (f". Mit den Terminmarktpreisen für {termin['jahr']}: {'+' if td > 0 else '−'}{_eur(abs(td))} im Jahr")
    text += "."

    # --- Gründe (aus den gemessenen Stunden)
    gruende = []
    winter = [k for k in sorted(je_monat) if int(k[5:7]) in WINTER and je_monat[k]["kwh"] > 0]
    winter_kwh = sum(je_monat[k]["kwh"] for k in winter)
    mittag_kwh = sum(je_stunde[s]["kwh"] for s in MITTAG)
    abend_kwh = sum(je_stunde[s]["kwh"] for s in ABEND)

    def mittel(stunden_: range) -> float:
        n = sum(je_stunde[s]["n"] for s in stunden_)
        return sum(je_stunde[s]["spot"] for s in stunden_) / n if n else 0.0

    teuer = max(je_monat.items(), key=lambda kv: kv[1]["spot"] / kv[1]["n"] if kv[1]["n"] else 0)
    if winter and kwh_mess:
        namen = ", ".join(MONATE_KURZ[m - 1] for m in WINTER if any(int(k[5:7]) == m for k in winter))
        wofuer = ", ".join(x for x, ja in (("Wärmepumpe", aus_.get("wp")), ("Auto", aus_.get("wallbox"))) if ja) \
            or "Heizung und Licht"
        gruende.append({"icon": "mdi:snowflake", "text":
                        f"{winter_kwh / kwh_mess * 100:.0f} % deines gemessenen Netzstroms fallen in die Wintermonate "
                        f"({namen}) – {wofuer}, kurze Tage. Dann ist die Börse meist am teuersten: im "
                        f"{MONATE_KURZ[int(teuer[0][5:7]) - 1]} {teuer[0][:4]} im Mittel "
                        f"{_ct(teuer[1]['spot'] / teuer[1]['n'], 1)} netto je kWh."})
    if kwh_mess:
        pv_text = (" – den Bedarf deckt dann deine PV-Anlage. Den Vorteil der billigen Stunden hast du also schon"
                   if aus_.get("pv") else "")
        gruende.append({"icon": "mdi:white-balance-sunny", "text":
                        f"Mittags (10–16 Uhr), wenn die Börse am billigsten ist (Ø {_ct(mittel(MITTAG), 1)} netto), "
                        f"kaufst du nur {mittag_kwh / kwh_mess * 100:.0f} % deines Stroms{pv_text}."})
        gruende.append({"icon": "mdi:weather-night", "text":
                        f"{abend_kwh / kwh_mess * 100:.0f} % kaufst du zwischen 17 und 21 Uhr, in den teuersten "
                        f"Stunden des Tages (Ø {_ct(mittel(ABEND), 1)} netto)."})
        if pf:
            gruende.append({"icon": "mdi:chart-bell-curve", "text":
                            f"Dein Verbrauchsmuster zahlt {pf * 100:.0f} % des mittleren Börsenpreises "
                            f"({_ct(spot_gew)} statt {_ct(spot_mittel)} netto je kWh, gemessen "
                            f"{_de(min(gemessen_tage))} – {_de(max(gemessen_tage))})"
                            + (" – mehr als der Durchschnitt, weil du vor allem dann Strom brauchst, wenn er teuer "
                               "ist." if pf > 1.02 else " – weniger als der Durchschnitt." if pf < 0.98 else ".")})
    if pauschal and not best["enthaelt_netz"]:
        gruende.append({"icon": "mdi:receipt-text-outline", "text":
                        f"Ohne örtliche Netzentgelte gerechnet: pauschal {_ct(pauschale['aufschlag'])} je kWh und "
                        f"{_eur(pauschale['grundpreis'], 2)} im Monat (Einstellungen „Dynamischer Tarif“) – die "
                        "wöchentliche Recherche trägt die echten Werte ein."})
    else:
        gruende.append({"icon": "mdi:receipt-text-outline", "text":
                        f"Netzentgelt, Umlagen, Steuern und Aufschlag des Anbieters: {_ct(best['a_jetzt_ct'])} brutto je "
                        "kWh – diesen Teil zahlst du bei jedem Tarif; billiger oder teurer wird nur der Börsenpreis."})
    if mehr_messung:
        gruende.append({"icon": "mdi:meter-electric-outline", "text":
                        f"Ein dynamischer Tarif braucht ein intelligentes Messsystem (Smart Meter): ≈ "
                        f"{_eur(mehr_messung)} im Jahr mehr als dein jetziger Zähler – schon eingerechnet. Bei mehr als "
                        "6.000 kWh im Jahr baut der Messstellenbetreiber es ohnehin ein (dann unter Einstellungen "
                        "„Smart Meter: ja“ wählen, die Mehrkosten fallen dann weg)."})
    if auto:
        gruende.append({"icon": "mdi:car-electric-outline", "text":
                        f"Lädt das Auto nachts nur in den günstigsten Stunden, spart das ≈ {_eur(auto_jahr or 0)} im "
                        f"Jahr ({_ct(auto['je_kwh_ct'], 1)} je kWh fürs Auto aus dem Netz) – evcc könnte das mit "
                        "einem dynamischen Tarif von selbst."})
    if termin:
        gruende.append({"icon": "mdi:crystal-ball", "text":
                        f"Terminmarkt: Strom für {termin['jahr']} kostet dort {_zahl(termin['base_eur_mwh'], 0)} €/MWh "
                        f"(Grundlast). Mit deinem Muster ({termin['profilfaktor'] * 100:.0f} %) sind das "
                        f"{_ct(termin['spot_ct'], 1)} netto je kWh – dynamisch ≈ {_eur(termin['dyn'])} im Jahr, "
                        f"{_eur(abs(termin['differenz']))} {'mehr' if termin['differenz'] > 0 else 'weniger'} als "
                        "dein Festpreis"
                        + (f" (mit Laden in den günstigsten Nachtstunden {mehr_weniger(td)})."
                           if termin.get("differenz_auto") is not None else ".")})
    if best["fehlt_ct"] is not None and best["fehlt_ct"] > 0:
        gruende.append({"icon": "mdi:scale-balance", "text":
                        f"Rentieren würde es sich erst, wenn alles außer dem Börsenpreis {_ct(best['fehlt_ct'])} je kWh "
                        f"günstiger wäre (höchstens {_ct(best['gleichstand_ct'])} statt {_ct(best['a_eff_ct'])} im "
                        "Mittel) – oder wenn die Börsenpreise im Winter deutlich fallen."})
    if fest_bestes and (fest_bestes.get("ersparnis1") or 0) >= schwelle:
        gruende.append({"icon": "mdi:tag-outline", "text":
                        f"Es gibt sogar ein Festpreis-Angebot für {_eur(fest_bestes['jahr1'])} im 1. Jahr – "
                        f"{_eur(fest_bestes['ersparnis1'])} weniger als dein Vertrag. Gegen dieses Angebot sähe der "
                        "dynamische Tarif noch schlechter aus."})

    # --- Rechenweg (für das beste Angebot)
    von_mess, bis_mess = min(gemessen_tage), max(gemessen_tage)
    rw = [{"schritt": "Stundenwerte", "text":
           f"{_zahl(len(gem), 0)} Stunden an {tage_mess} Tagen ({_de(von_mess)} – {_de(bis_mess)}) aus dem "
           f"Energie-Dashboard (Netzbezug): {_kwh(kwh_mess)}."
           + (f" {len(ausfall)} Wintertage mit 0 kWh zählen als Ausfall des Lesekopfs." if ausfall else "")}]
    if kwh_jahr and abs(kwh_gesamt - kwh_jahr) > 0.05 * kwh_jahr:
        rw.append({"schritt": "Menge", "text":
                   f"Die Stundenwerte ergeben {_kwh(kwh_gesamt)}, die Zählerstände {_kwh(kwh_jahr)} im Jahr. "
                   "Verglichen wird mit den Stundenwerten – beide Tarife mit derselben Menge."})
    if kwh_fehl:
        rw.append({"schritt": "Fehlende Tage", "text":
                   f"{len(fehlend)} Tage ohne Stundenwerte: {_kwh(kwh_jahr)} Jahresverbrauch − {_kwh(kwh_mess)} "
                   f"gemessen = {_kwh(kwh_fehl)}, bewertet mit dem mittleren Börsenpreis dieser Tage "
                   f"({_ct(spot_fehl)} netto) × deinem Tagesprofil ({_zahl(f_tag, 3)})."})
    elif fehlend:
        rw.append({"schritt": "Fehlende Tage", "text":
                   f"{len(fehlend)} Tage ohne Stundenwerte – der Jahresverbrauch ({_kwh(kwh_jahr)}) ist mit den "
                   "gemessenen Stunden schon erreicht, geschätzt wird nichts dazu."})
    # ab 1.30.1: der Mittelwert der gemessenen Stunden ist nicht der des ganzen Jahres (fehlende Tage kommen dazu)
    mw_best = 1 + MWST if best_o.get("spot_mwst", True) else 1.0
    spot_jahr = best["spot_kosten"] / mw_best / kwh_gesamt * 100 if kwh_gesamt else None
    mittel_text = f"in den gemessenen Stunden im Mittel {_ct(spot_gew)} netto je kWh"
    if kwh_fehl and spot_jahr is not None:
        mittel_text += f", mit den geschätzten Tagen übers ganze Jahr {_ct(spot_jahr)}"
    rw.append({"schritt": "Börsenpreis", "text":
               f"Je Stunde kWh × Börsenpreis, zusammengezählt, plus 19 % Mehrwertsteuer = {_eur(best['spot_kosten'], 2)} "
               f"({mittel_text})."})
    if b_jetzt and not best["enthaelt_netz"]:
        rw.append({"schritt": "Fester Anteil", "text":
                   f"Netzentgelt {_ct3(b_jetzt['netz_ct'])} + Konzessionsabgabe {_ct3(b_jetzt['konzession_ct'])} + "
                   f"Umlagen {_ct3(b_jetzt['umlagen_ct'])} + Stromsteuer {_ct3(b_jetzt['stromsteuer_ct'])} = "
                   f"{_ct3(b_jetzt['summe_netto_ct'])} netto → × 1,19 = {_ct3(b_jetzt['summe_brutto_ct'])} "
                   f"({jahr_jetzt}); dazu der Anbieter {_ct3(best['aufschlag_ct'])} = {_ct3(best['a_jetzt_ct'])} "
                   "brutto je kWh."})
    je_jahr = " + ".join(f"{_kwh(kwh_je_jahr[j])} × {_ct3(best['a_je_jahr'][str(j)])} ({j})"
                         for j in sorted(kwh_je_jahr) if kwh_je_jahr[j] >= 0.5)
    rw.append({"schritt": "Fester Anteil × Menge", "text":
               f"{je_jahr} = {_eur(best['fester_anteil_kosten'], 2)}."
               + (" Die Stromsteuer ist von Jahr zu Jahr verschieden." if len(set(best["a_je_jahr"].values())) > 1
                  else "")})
    if b_jetzt and not best["enthaelt_netz"]:
        g = (f"Anbieter 12 × {_eur(best['gp_monat'], 2)} + Netz-Grundpreis "
             f"{_eur(b_jetzt['netz_gp_jahr'] * (1 + MWST), 2)} + Messstelle "
             f"{_eur(b_jetzt['messstelle_jahr'] * (1 + MWST), 2)} = {_eur(best['grund'], 2)}")
    elif pauschal and not best["enthaelt_netz"]:
        g = f"Pauschale 12 × {_eur(pauschale['grundpreis'], 2)} = {_eur(best['grund'], 2)}"
    else:
        g = f"12 × {_eur(best['gp_monat'], 2)} = {_eur(best['grund'], 2)}"
    if mehr_messung:
        g += f"; Smart Meter statt jetzigem Zähler + {_eur(mehr_messung, 2)}"
    rw.append({"schritt": "Grundgebühren", "text": g + "."})
    rw.append({"schritt": "Summe dynamisch", "text":
               f"{_eur(best['spot_kosten'], 2)} + {_eur(best['fester_anteil_kosten'], 2)} + "
               f"{_eur(best['grund'] + mehr_messung, 2)}"
               + (f" − Bonus {_eur(best['bonus_eur'], 2)}" if best["bonus_eur"] else "")
               + f" = {_eur(best['dyn'], 2)} im Jahr."})
    if kwh_ab27 >= 0.5 and v.get("ap_vergleich_ct") != ap:
        fest_text = (f"{_kwh(kwh_gesamt - kwh_ab27)} × {_ct(ap)} + {_kwh(kwh_ab27)} × {_ct(v['ap_vergleich_ct'])} "
                     f"(ab {_de(ab27)}, Stromsteuer gesenkt) + 12 × {_eur(gp, 2)}")
    else:
        fest_text = f"{_kwh(kwh_gesamt)} × {_ct(ap)} + 12 × {_eur(gp, 2)}"
    rw.append({"schritt": "Dein Festpreis", "text": f"{fest_text} = {_eur(best['fix'], 2)} im Jahr (gleiche Menge)."})
    rw.append({"schritt": "Ergebnis", "text":
               f"{_eur(best['dyn'], 2)} − {_eur(best['fix'], 2)} = {'+' if best['differenz'] > 0 else '−'}"
               f"{_eur(abs(best['differenz']), 2)} "
               f"({'dynamisch teurer' if best['differenz'] > 0 else 'dynamisch günstiger'})."})
    if auto:
        rw.append({"schritt": "Mit dem Auto", "text":
                   f"{_kwh(auto['kwh_auto'])} Netzstrom fürs Auto in den gemessenen Nächten (18–7 Uhr) auf die "
                   f"billigsten Stunden verteilt spart {_eur(auto['gespart'], 2)}; aufs Jahr ≈ "
                   f"{_eur(auto_jahr or 0, 2)} → {'+' if best['differenz_auto'] > 0 else '−'}"
                   f"{_eur(abs(best['differenz_auto']), 2)}."})
    if l4:
        rw.append({"schritt": "Letzte 4 Wochen", "text":
                   f"{_kwh(l4['kwh'])}: dynamisch {_eur(l4['dyn'], 2)} gegen fest {_eur(l4['fix'], 2)} (Grundgebühren "
                   f"anteilig 28/365) = {'+' if l4['differenz'] > 0 else '−'}{_eur(abs(l4['differenz']), 2)}"
                   + (f"; mit Laden in den günstigsten Nachtstunden {'+' if l4d > 0 else '−'}{_eur(abs(l4d), 2)}"
                      if l4.get("differenz_auto") is not None else "") + "."})
    if termin:
        rw.append({"schritt": f"Terminmarkt {termin['jahr']}", "text": termin["rechenweg"]
                   + (f" = {'+' if termin['differenz'] > 0 else '−'}{_eur(abs(termin['differenz']), 2)}"
                      + (f"; mit Laden in den günstigsten Nachtstunden − {_eur(auto_jahr, 2)} = "
                         f"{'+' if td > 0 else '−'}{_eur(abs(td), 2)}" if termin.get("differenz_auto") is not None
                         else "")) + "."})

    profil = [{"stunde": s, "anteil": round(je_stunde[s]["kwh"] / kwh_mess * 100, 2) if kwh_mess else 0.0,
               "spot_ct": round(je_stunde[s]["spot"] / je_stunde[s]["n"], 2) if je_stunde[s]["n"] else None}
              for s in range(24)]
    return {
        "status": status, "text": text, "gruende": gruende, "rechenweg": rw, "angebote": ergebnisse, "bestes": best,
        "muster": muster, "pauschal": pauschal, "monate": best["monate"], "profil": profil,
        "tage": tage_mess, "stunden": len(gem), "kwh_gemessen": round(kwh_mess), "kwh_geschaetzt": round(kwh_fehl),
        "tage_fehlend": len(fehlend), "ausfalltage": len(ausfall), "spot_mittel_ct": round(spot_mittel, 2),
        "spot_gewichtet_ct": round(spot_gew, 2), "profilfaktor": round(pf, 3) if pf else None,
        "tagesprofil_faktor": round(f_tag, 3),
        "winter_anteil": round(winter_kwh / kwh_mess * 100, 1) if kwh_mess and winter else None,
        "mittag_anteil": round(mittag_kwh / kwh_mess * 100, 1) if kwh_mess else None,
        "abend_anteil": round(abend_kwh / kwh_mess * 100, 1) if kwh_mess else None,
        "auto": {**{k: x for k, x in auto.items() if not k.startswith("_")}, "jahr": auto_jahr} if auto else None,
        "terminmarkt": termin,
        "smart_meter": smart_meter, "smart_meter_mehr": mehr_messung, "bestandteile": b_jetzt,
        "von": iso(von_mess), "bis": iso(bis_mess), "fix": round(fix, 2),
    }


# ---------------------------------------------------------------- Gesamt

def bewerten(strom: dict[str, Any], stunden: dict[int, float], wallbox: dict[Any, float] | None,
             spot: dict[int, float], tc: dict[str, Any] | None, opt: dict[str, Any], heute_iso: str,
             tz: dt.tzinfo | None = None, wallbox_12m_kwh: float | None = None,
             ausstattung: dict[str, bool] | None = None) -> dict[str, Any]:
    """Der ganze Tarif-Check: Vertrag und Wechselfenster, Festpreis-Angebote, dynamischer Tarif, Wochenbericht."""
    heute = d(heute_iso)
    tc = tc or {}
    markt = tc.get("markt") or {}
    ein = tc.get("einstellungen") or {}
    schwelle = _z(ein.get("schwelle_eur")) or SCHWELLE_EUR
    angebote = [a for a in markt.get("angebote") or [] if isinstance(a, dict)]
    rahmen = markt.get("rahmen") or {}
    stand = markt.get("stand")
    alter = (heute - d(stand)).days if d(stand) else None
    v = vertrag(strom, heute)
    aus: dict[str, Any] = {
        "heute": heute_iso, "woche": woche(heute), "recherche": {
            "stand": stand, "alter_tage": alter, "veraltet": alter is None or alter > RECHERCHE_ALT_TAGE,
            "notiz": markt.get("notiz"), "quellen": markt.get("quellen") or [], "von": markt.get("von"),
            "anzahl": len(angebote), "netzbetreiber": rahmen.get("netzbetreiber"),
            "plz_geprueft": sum(1 for a in angebote if a.get("plz_geprueft"))},
        "einstellungen": {"schwelle_eur": schwelle, "smart_meter": ein.get("smart_meter") or "unbekannt",
                          "auto_kwh_h": _z(ein.get("auto_kwh_h")) or AUTO_MAX_KWH_H},
        "vertrag": v, "fest": None, "dynamisch": None, "modul3": None, "quellen": [
            wissen.quelle(q) for q in ("umlagen", "stromsteuer_2027", "imsys_pog", "enwg_41a", "bgb_309", "spot",
                                       "verivox_dynamisch", "bnetza_14a", "eeg_19")],
    }
    if not v:
        aus["text"] = "Ohne laufenden Stromvertrag mit Arbeitspreis und Jahresverbrauch gibt es keinen Vergleich."
        aus["beruecksichtigt"] = beruecksichtigt(aus)
        return aus
    gv = _grundversorgung(rahmen, strom, v["kwh_jahr"])
    aus["fest"] = festpreis(angebote, v, gv, schwelle, rahmen)
    pauschale = {"aufschlag": float(opt.get("dyn_aufschlag") or 19.0),
                 "grundpreis": float(opt.get("dyn_grundpreis") or 12.0)}
    aus["dynamisch"] = dynamisch(stunden, wallbox, spot, v, angebote, rahmen, ein, pauschale, heute, tz,
                                 wallbox_12m_kwh, aus["fest"].get("bestes"), schwelle, ausstattung)
    fen = v["fenster"]
    dy = aus["dynamisch"]
    if dy.get("status") == "lohnt" and fen.get("status") in ("vor_fenster", "unbekannt"):
        dy["text"] += (f" Wechseln geht aber erst zum {_de(fen.get('wechsel_ab'))} – bis dahin rechne ich jede Woche "
                       "neu." if fen.get("wechsel_ab") else "")
    m3 = rahmen.get("modul3") or {}
    if _z(m3.get("nt_ct")) is not None and _z(m3.get("st_ct")) is not None:
        aus["modul3"] = {"nt_ct": float(m3["nt_ct"]), "st_ct": float(m3["st_ct"]), "ht_ct": _z(m3.get("ht_ct")),
                         "zeiten": m3.get("zeiten"), "quelle": m3.get("quelle"),
                         "vorteil_ct_brutto": round((float(m3["st_ct"]) - float(m3["nt_ct"])) * (1 + MWST), 2)}
    aus["text"] = " ".join(x for x in (aus["fest"].get("text"), dy.get("text")) if x)
    aus["beruecksichtigt"] = beruecksichtigt(aus)
    aus["kurz"] = kurzbericht(aus)
    return aus


def beruecksichtigt(tc: dict[str, Any]) -> list[dict[str, str]]:
    """Was der Check alles in Betracht zieht – mit den Zahlen dieser Woche, für die zugeklappte Liste in der Karte."""
    v = tc.get("vertrag") or {}
    dy = tc.get("dynamisch") or {}
    m3 = tc.get("modul3")
    ein = tc.get("einstellungen") or {}
    st = wissen.STROM["stromsteuer"]
    p = [
        {"titel": "Dein Verbrauch", "text":
         f"{_kwh(v.get('kwh_jahr'))} im Jahr ({'Zählerstände der letzten 365 Tage' if v.get('kwh_quelle') == 'zaehler' else 'Statistik von Home Assistant' if v.get('kwh_quelle') == 'home_assistant' else 'Angabe im Vertrag'}). "
         "Für den dynamischen Tarif zählt zusätzlich, wann du ihn brauchst – Stunde für Stunde aus dem Energie-Dashboard."
         if v else "Dein Jahresverbrauch aus Zählerständen bzw. dem Energie-Dashboard."},
        {"titel": "PV-Anlage und Einspeisung", "text":
         "Spielen beim Wechsel des Stromtarifs keine Rolle: Die Einspeisevergütung kommt vom Netzbetreiber nach EEG, "
         "nicht vom Lieferanten. Die PV wirkt nur über deinen Netzbezug – mittags kaufst du kaum Strom, also nützen dir "
         "die billigen Mittagsstunden eines dynamischen Tarifs wenig."},
        {"titel": "Laufzeit, Kündigung und Wechselfenster", "text":
         f"Vertrag seit {_de(v.get('beginn'))}, Preisgarantie bis {_de(v.get('preisgarantie_bis'))}, "
         f"Kündigung {v.get('fenster', {}).get('frist_monate', 1)} Monat vor Ende. Der neue Anbieter kündigt für dich; "
         "nach der Mindestlaufzeit gilt höchstens ein Monat Frist (§ 309 Nr. 9 BGB)."
         + (" Die Laufzeit ist aus dem Tarifnamen geschätzt – im Reiter „Strom“ korrigierbar."
            if v.get("laufzeit_geschaetzt") else "") if v else "Laufzeit und Kündigungsfrist aus dem Vertrag."},
        {"titel": "Bonus nur im 1. Jahr", "text":
         "Neukundenboni zählen nur fürs erste Jahr. Darum stehen bei jedem Angebot das 1. Jahr (mit Bonus) und die Jahre "
         "danach (ohne). Ein Angebot, das nur mit Bonus günstiger ist, lohnt sich nur, wenn du nach einem Jahr wieder "
         "wechselst."},
        {"titel": "Kann der Preis aufgehen?", "text":
         "Bei jedem Angebot rechne ich aus, was nach Netzentgelt, Konzessionsabgabe, Umlagen, Stromsteuer, "
         "Netz-Grundpreis und Messstelle für den Strom selbst übrig bleibt, und vergleiche das mit dem Terminmarktpreis. "
         "Bleiben weniger als zwei Drittel davon, wirkt das Angebot zu günstig – meist ist der Preis veraltet oder gilt "
         "nicht für deine Postleitzahl. Es bleibt sichtbar, zählt aber nicht als bestes Angebot, solange der Preis nicht "
         "für deine Postleitzahl geprüft ist."
         + (f" Diese Woche: {(tc.get('fest') or {}).get('zu_guenstig')} "
            f"{'Angebot' if (tc.get('fest') or {}).get('zu_guenstig') == 1 else 'Angebote'}."
            if (tc.get("fest") or {}).get("zu_guenstig") else "")},
        {"titel": "Stromsteuer 2027", "text":
         f"Sinkt vom {_de(st['ab'])} bis {_de(st['befristet_bis'])} auf {_zahl(st['ab_2027_ct'], 2)} ct je kWh netto "
         f"(vorher {_zahl(st['bis_2026_ct'], 2)} ct). Neue Angebote rechnen schon damit; damit der Vergleich fair ist, "
         "ziehe ich die Senkung auch bei deinem Vertrag ab (der Lieferant muss sie weitergeben). Ab 2028 gilt nach "
         "heutigem Recht wieder der alte Satz – für alle Tarife gleich."},
        {"titel": "Nur echte Festpreise zählen", "text":
         "Als „lohnt sich“ zählen nur Angebote mit Preisgarantie, ohne Vorkasse und ohne Höchstverbrauch unter deinem. "
         "Tarife, deren Preis monatlich schwanken kann, und Pakete mit Vorkasse stehen nur zum Vergleich da. Nicht für "
         "deine Postleitzahl geprüfte Preise sind markiert."},
        {"titel": "Grundversorgung meiden", "text":
         "Ohne neuen Vertrag fällst du nach dem Ende nicht in die Grundversorgung, der Vertrag läuft monatlich kündbar "
         "weiter – oft zu einem höheren Preis. Die Grundversorgung steht zum Vergleich in der Liste."},
    ]
    if dy.get("status") not in (None, "keine_daten"):
        b = dy.get("bestes") or {}
        p.append({"titel": "Dynamischer Tarif: was ich rechne", "text":
                  f"Börsenpreis Stunde für Stunde (Energy-Charts, DE-LU) × dein Netzbezug, dazu {_ct(b.get('a_jetzt_ct'))} "
                  "je kWh für Netzentgelt, Konzessionsabgabe, Umlagen, Stromsteuer und den Aufschlag des Anbieters, plus "
                  "Grundgebühren und 19 % Mehrwertsteuer. Tage ohne Stundenwerte schätze ich aus dem Jahresverbrauch. "
                  "Dazu die letzten 4 Wochen (wie es gerade läuft) und, wenn bekannt, die Terminmarktpreise fürs "
                  "nächste Jahr."})
        p.append({"titel": "Smart Meter", "text":
                  "Ein dynamischer Tarif geht nur mit intelligentem Messsystem (§ 41a EnWG). Bei mehr als 6.000 kWh im "
                  "Jahr ist der Einbau ohnehin Pflicht; die Preisobergrenze liegt bei bis zu 50 € im Jahr (mit "
                  "Wärmepumpe, Wallbox oder PV ab 7 kWp). Einbau auf Wunsch früher: einmalig bis zu 100 €. "
                  + ("Eingestellt: Smart Meter vorhanden – keine Mehrkosten." if ein.get("smart_meter") == "ja"
                     else f"Eingerechnet: {_eur(dy.get('smart_meter_mehr'))} im Jahr mehr als dein jetziger Zähler.")})
    p.append({"titel": "§ 14a Modul 1 bleibt", "text":
              "Die Netzentgelt-Pauschale für die Wärmepumpe (Modul 1) zahlt der Netzbetreiber – sie bleibt bei jedem "
              "Lieferanten, egal ob fest oder dynamisch."})
    if m3:
        p.append({"titel": "§ 14a Modul 3 (zeitvariables Netzentgelt)", "text":
                  f"Beim Netzbetreiber: Niedertarif {_ct(m3['nt_ct'])}, Standard {_ct(m3['st_ct'])}"
                  + (f", Hochtarif {_ct(m3['ht_ct'])}" if m3.get("ht_ct") is not None else "")
                  + f" netto je kWh – in den günstigen Stunden {_ct(m3['vorteil_ct_brutto'])} brutto weniger. Geht nur "
                  "mit Smart Meter und zusätzlich zu Modul 1; lohnt, wenn Auto und Wärmepumpe in die Niedertarif-Zeiten "
                  "fallen" + (f" ({m3['zeiten']})." if m3.get("zeiten") else " (die Zeiten nennt der Netzbetreiber).")})
    p.append({"titel": "Hausspeicher", "text":
              "Den Akku aus dem Netz laden, wenn Strom billig ist, kann sich mit einem dynamischen Tarif lohnen – bei "
              "einer PV-Anlage mit Einspeisevergütung aber nur mit Messkonzept und nach den Regeln für gemischt "
              "genutzte Speicher (§ 19 EEG). Nicht eingerechnet."})
    p.append({"titel": "Was ich nicht weiß", "text":
              "Wie sich die Preise bis zu deinem Wechseltermin entwickeln. Neukundenpreise ändern sich oft – "
              "entscheidend ist das Angebot im Wechselfenster. Vor einem Abschluss die Bedingungen beim Anbieter "
              "prüfen. Alles ist eine sachliche Rechnung, keine Energie- oder Finanzberatung."})
    return p


def kurzbericht(tc: dict[str, Any]) -> dict[str, Any]:
    """Das Wichtigste der Woche – für den Verlauf, den Sensor und die Hinweise."""
    v = tc.get("vertrag") or {}
    f = tc.get("fest") or {}
    dy = tc.get("dynamisch") or {}
    b = f.get("bestes") or {}
    db = dy.get("bestes") or {}
    return {
        "woche": tc.get("woche"), "datum": tc.get("heute"), "recherche": (tc.get("recherche") or {}).get("stand"),
        "angebote": (tc.get("recherche") or {}).get("anzahl"),
        "fest_status": f.get("status"), "fest_text": f.get("text"),
        "bestes": angebot_name(b) or None,
        "bestes_jahr1": b.get("jahr1"), "ersparnis1": b.get("ersparnis1"), "ersparnis2": b.get("ersparnis2"),
        "guenstiger": f.get("guenstiger"),
        "dyn_status": dy.get("status"), "dyn_text": dy.get("text"), "dyn_differenz": db.get("differenz"),
        "dyn_differenz_auto": db.get("differenz_auto"), "dyn_muster": dy.get("muster"),
        "dyn_letzte4": (db.get("letzte4") or {}).get("differenz"),
        "dyn_terminmarkt": (dy.get("terminmarkt") or {}).get("differenz"),
        "vertrag_kosten": v.get("kosten_jahr"), "wechsel_ab": (v.get("fenster") or {}).get("wechsel_ab"),
        "kuendigen_bis": (v.get("fenster") or {}).get("kuendigen_bis"),
        "fenster_status": (v.get("fenster") or {}).get("status"),
    }


def berichte_aktualisieren(alt: list[dict[str, Any]] | None, kurz: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Ein Eintrag je Kalenderwoche (der neueste Stand der Woche gilt), höchstens BERICHTE_MAX."""
    liste = [x for x in alt or [] if isinstance(x, dict) and x.get("woche")]
    if kurz and kurz.get("woche"):
        liste = [x for x in liste if x["woche"] != kurz["woche"]] + [dict(kurz)]
    liste.sort(key=lambda x: x["woche"])
    return liste[-BERICHTE_MAX:]


# ---------------------------------------------------------------- Eingaben von Claude und aus der Karte

ARTEN = ("fest", "variabel", "dynamisch")
ANGEBOTE_MAX = 40
_ZAHLEN = {"ap_ct": (5, 100), "gp_monat": (0, 100), "bonus_eur": (0, 2000), "preisgarantie_monate": (0, 48),
           "laufzeit_monate": (0, 48), "max_kwh": (0, 1_000_000), "aufschlag_ct": (-5, 30),
           "aufschlag_netto_ct": (-5, 30)}
_TEXTE = ("id", "anbieter", "tarif", "bonus_text", "preisgarantie_art", "kuendigungsfrist", "quelle", "quelle_name",
          "geprueft", "hinweis")
_JA_NEIN = ("oeko", "vorkasse", "plz_geprueft", "enthaelt_netz", "spot_mwst")
_JAHR_ZAHLEN = {"netz_ap_ct": (0, 50), "netz_gp_jahr": (0, 1000), "konzession_ct": (0, 5), "messstelle_jahr": (0, 200)}


def _text(x: Any, laenge: int = 300) -> str | None:
    if x is None:
        return None
    s = re.sub(r"\s+", " ", str(x)).strip()
    return s[:laenge] or None


def _quellen_pruefen(roh: Any) -> list[dict[str, str]]:
    aus = []
    for q in roh or []:
        if isinstance(q, str):
            q = {"titel": q, "url": q if q.startswith("http") else ""}
        if not isinstance(q, dict):
            continue
        url = _text(q.get("url"), 500) or ""
        if url and not url.startswith(("https://", "http://")):
            url = ""
        titel = _text(q.get("titel") or url, 200)
        if titel:
            aus.append({"titel": titel, "url": url, "stand": _text(q.get("stand"), 20) or ""})
    return aus[:30]


def angebot_pruefen(a: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Ein recherchiertes Angebot: Felder säubern, Zahlen in sinnvollen Grenzen – sonst (None, Grund)."""
    if not isinstance(a, dict):
        return None, "kein Eintrag"
    art = str(a.get("art") or "").strip().lower()
    if art not in ARTEN:
        return None, f"Art „{art}“ unbekannt (fest, variabel oder dynamisch)"
    o: dict[str, Any] = {"art": art}
    for k in _TEXTE:
        if (t := _text(a.get(k))) is not None:
            o[k] = t
    if not o.get("anbieter"):
        return None, "ohne Anbieter"
    for k, (lo, hi) in _ZAHLEN.items():
        z = _z(a.get(k))
        if z is None:
            continue
        if not lo <= z <= hi:
            return None, f"{o['anbieter']}: {k} = {z} liegt außerhalb von {lo} bis {hi}"
        o[k] = z
    for k in _JA_NEIN:
        if k in a and a[k] is not None:
            o[k] = bool(a[k])
    if o.get("quelle") and not str(o["quelle"]).startswith(("https://", "http://")):
        o.pop("quelle")
    if art in ("fest", "variabel") and o.get("ap_ct") is None:
        return None, f"{o['anbieter']}: Arbeitspreis (ap_ct) fehlt"
    if art == "dynamisch" and o.get("aufschlag_ct") is None and o.get("aufschlag_netto_ct") is None:
        return None, f"{o['anbieter']}: Aufschlag (aufschlag_ct) fehlt"
    if art == "dynamisch" and o.get("gp_monat") is None:
        return None, f"{o['anbieter']}: Grundgebühr (gp_monat) fehlt"
    o["id"] = o.get("id") or _slug(o["anbieter"], o.get("tarif"), art)
    return o, None


def rahmen_pruefen(r: dict[str, Any] | None) -> dict[str, Any]:
    """Örtliche Preisbestandteile, Grundversorgung, Terminmarkt und Modul 3 aus der Recherche."""
    r = r if isinstance(r, dict) else {}
    aus: dict[str, Any] = {}
    if t := _text(r.get("netzbetreiber"), 120):
        aus["netzbetreiber"] = t
    jahre = {}
    for k, w in (r.get("jahre") or {}).items():
        if not isinstance(w, dict) or not re.fullmatch(r"20\d\d", str(k)):
            continue
        j = {}
        for f, (lo, hi) in _JAHR_ZAHLEN.items():
            z = _z(w.get(f))
            if z is not None and lo <= z <= hi:
                j[f] = z
        if "netz_ap_ct" in j:
            j.update({x: _text(w.get(x), 500) for x in ("quelle", "stand") if w.get(x)})
            jahre[str(k)] = j
    if jahre:
        aus["jahre"] = jahre
    gv = r.get("grundversorgung") or {}
    if isinstance(gv, dict) and (ap := _z(gv.get("ap_ct"))) and 10 <= ap <= 100:
        aus["grundversorgung"] = {"ap_ct": ap, "gp_monat": _z(gv.get("gp_monat")) or 0.0,
                                  **{x: _text(gv.get(x), 300) for x in ("name", "stand", "quelle") if gv.get(x)}}
    tm = r.get("terminmarkt") or {}
    if isinstance(tm, dict) and (b := _z(tm.get("base_eur_mwh"))) and 0 < b < 1000:
        aus["terminmarkt"] = {"base_eur_mwh": b, "jahr": int(_z(tm.get("jahr")) or 0) or None,
                              **{x: _text(tm.get(x), 400) for x in ("quelle", "stand", "text") if tm.get(x)}}
    m3 = r.get("modul3") or {}
    if isinstance(m3, dict) and _z(m3.get("nt_ct")) is not None and _z(m3.get("st_ct")) is not None:
        aus["modul3"] = {"nt_ct": _z(m3["nt_ct"]), "st_ct": _z(m3["st_ct"]), "ht_ct": _z(m3.get("ht_ct")),
                         **{x: _text(m3.get(x), 300) for x in ("zeiten", "quelle") if m3.get(x)}}
    if (z := _z(r.get("imsys_jahr_brutto"))) is not None and 0 <= z <= 200:
        aus["imsys_jahr_brutto"] = z
    return aus


def markt_pruefen(eingabe: dict[str, Any], alt: dict[str, Any] | None, heute_iso: str) -> dict[str, Any]:
    """Dienst ``tarifcheck_eintragen``: neuer Stand der Recherche. ``ersetzen`` (Standard) ersetzt alle Angebote,
    sonst werden sie über ihre Kennung ergänzt. Rahmenwerte werden ergänzt (neue Jahre kommen dazu).
    Antwort: {markt, uebernommen, verworfen}."""
    alt = alt or {}
    angebote, verworfen = [], []
    for a in eingabe.get("angebote") or []:
        o, grund = angebot_pruefen(a)
        if o:
            angebote.append(o)
        else:
            verworfen.append(grund)
    neue = len(angebote)
    mit_angeboten = bool(eingabe.get("angebote"))
    if not mit_angeboten:
        angebote = list(alt.get("angebote") or [])  # nur Rahmen, Notiz oder Quellen: Angebote bleiben
    elif not eingabe.get("ersetzen", True):
        neu_ids = {o["id"] for o in angebote}
        angebote = [a for a in alt.get("angebote") or [] if a.get("id") not in neu_ids] + angebote
    rahmen = dict(alt.get("rahmen") or {})
    neu_r = rahmen_pruefen(eingabe.get("rahmen"))
    if "jahre" in neu_r:
        rahmen["jahre"] = {**(rahmen.get("jahre") or {}), **neu_r.pop("jahre")}
    rahmen.update(neu_r)
    stand = _text(eingabe.get("stand"), 10)
    if not d(stand):
        stand = heute_iso if mit_angeboten or not alt.get("stand") else alt.get("stand")
    markt = {"angebote": angebote[:ANGEBOTE_MAX], "rahmen": rahmen, "stand": stand,
             "notiz": _text(eingabe.get("notiz"), 1500) or alt.get("notiz"),
             "quellen": _quellen_pruefen(eingabe.get("quellen")) or (alt.get("quellen") or []),
             "von": _text(eingabe.get("von"), 40) or alt.get("von") or "claude"}
    return {"markt": markt, "uebernommen": min(neue, ANGEBOTE_MAX), "verworfen": verworfen}


SMART_METER = ("ja", "nein", "unbekannt")


def einstellungen_pruefen(eingabe: dict[str, Any], alt: dict[str, Any] | None) -> dict[str, Any]:
    """Dienst ``tarifcheck_einstellen`` (Karte): Smart Meter vorhanden?, ab wie viel Ersparnis „lohnt sich“, wie viel
    kWh das Auto je Stunde laden kann. Leere Werte stellen auf den Standard zurück."""
    aus = dict(alt or {})
    if "smart_meter" in eingabe:
        w = str(eingabe.get("smart_meter") or "unbekannt").lower()
        aus["smart_meter"] = w if w in SMART_METER else "unbekannt"
    for k, (lo, hi) in (("schwelle_eur", (0, 2000)), ("auto_kwh_h", (1, 22))):
        if k in eingabe:
            z = _z(eingabe.get(k))
            if z is None:
                aus.pop(k, None)
            elif lo <= z <= hi:
                aus[k] = z
            else:
                raise ValueError(f"{k} muss zwischen {lo} und {hi} liegen.")
    return aus


# ---------------------------------------------------------------- Hinweise (zählen orange im Reiter „Tarif-Check“)

JETZT = ("im_fenster", "knapp", "monatlich", "verpasst")


def hinweise(tc: dict[str, Any], heute_iso: str) -> list[dict[str, Any]]:
    """Nur, wenn etwas zu tun ist: Wechsel lohnt sich und geht jetzt, Kündigungsfrist naht, dynamisch lohnt sich und
    ein Wechsel geht jetzt. Alles andere steht im Reiter, ohne mitzuzählen."""
    heute = d(heute_iso)
    v = tc.get("vertrag") or {}
    f = tc.get("fest") or {}
    dy = tc.get("dynamisch") or {}
    fen = v.get("fenster") or {}
    h: list[dict[str, Any]] = []
    quellen = [wissen.quelle("bgb_309"), wissen.quelle("enwg_41")]
    b = f.get("bestes")
    if f.get("status") == "lohnt_jetzt" and b:
        h.append({"id": _slug("tarif", "wechsel", fen.get("wechsel_ab") or fen.get("status")), "bereich": "tarif",
                  "titel": f"Wechsel lohnt sich: {b['anbieter']} spart ≈ {_eur(b['ersparnis1'])} im 1. Jahr",
                  "text": f"{f.get('text')} Vor dem Abschluss die Bedingungen beim Anbieter prüfen (Preis für deine "
                          "Postleitzahl und deinen Verbrauch, Preisgarantie, Bonusbedingungen).",
                  "schwere": "hoch" if fen.get("status") == "knapp" else "mittel", "ersparnis": b["ersparnis1"],
                  "frist": fen.get("kuendigen_bis") if fen.get("status") in ("im_fenster", "knapp") else None,
                  "quellen": quellen})
    kb = d(fen.get("kuendigen_bis"))
    # Kündigungsfrist naht: nur, wenn ein Wechsel lohnt (wichtig) oder noch keine Angebote da sind (prüfen) – passt der
    # Vertrag, ist nichts zu tun; der Tag steht dann nur im Fristenkalender
    if kb and fen.get("status") in ("im_fenster", "knapp") and 0 <= (kb - heute).days <= FRIST_WARNEN_TAGE \
            and f.get("status") in ("lohnt_jetzt", "keine_angebote"):
        lohnt = f.get("status") == "lohnt_jetzt"
        h.append({"id": _slug("tarif", "frist", iso(kb)), "bereich": "tarif",
                  "titel": f"Kündigungsfrist in {(kb - heute).days} Tagen: bis {_de(kb)}",
                  "text": f"Bis {_de(kb)} muss die Kündigung bei {v.get('lieferant') or 'deinem Lieferanten'} sein – "
                          f"sonst läuft der Vertrag über den {_de(fen.get('vertragsende'))} hinaus weiter (danach "
                          "monatlich kündbar, oft zu einem höheren Preis). "
                          + ("Neuen Vertrag abschließen (der neue Anbieter kündigt) oder selbst kündigen."
                             if lohnt else "Noch sind keine Angebote recherchiert – jetzt vergleichen.")
                          + " Schon erledigt? Dann hier abhaken.", "schwere": "hoch" if lohnt else "mittel",
                  "frist": iso(kb), "quellen": quellen})
    if dy.get("status") == "lohnt" and fen.get("status") in JETZT:
        db = dy.get("bestes") or {}
        diff = db.get("differenz_auto") if db.get("differenz_auto") is not None else db.get("differenz")
        h.append({"id": "tarif_dynamisch_lohnt", "bereich": "tarif",
                  "titel": f"Dynamischer Tarif würde sich lohnen (≈ {_eur(abs(diff or 0))} im Jahr)",
                  "text": dy.get("text") or "", "schwere": "mittel", "ersparnis": abs(diff or 0),
                  "quellen": [wissen.quelle("spot"), wissen.quelle("enwg_41a")]})
    return h
