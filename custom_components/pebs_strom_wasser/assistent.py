"""Hinweise und Vorsorge-Checkliste für „Zu entscheiden“ im peBs Assistenten (ab 2.3.0).

Wunsch des Nutzers vom 31.12.2026: Fragen und Entscheidungen stehen nur noch im Persönlichen Berater (peBs
Assistent). Diese Integration liefert sie über ``assistent_offen`` und nimmt die Antwort über
``assistent_entscheiden`` an; in der eigenen Karte bleibt je Hinweis eine Zeile mit Sprung direkt zum Eintrag.

Reine Logik ohne Home Assistant (testbar mit ``python -m pytest tests``). Der Aufbau der Antworten steht in der
README des peBs Assistenten („Für andere peBs-Karten“). Für andere peBs-Integrationen mit ``hinweise.py`` lässt sich
der Teil ``hinweis_eintrag`` / ``hinweis_antwort`` unverändert übernehmen.
"""

from __future__ import annotations

from typing import Any

from . import hinweise as hinw

GRUPPE_HINWEISE = "hinweise"
GRUPPE_VORSORGE = "vorsorge"

BEREICH_NAME = {"strom": "Strom", "tarif": "Tarif-Check", "energie": "Energie", "wasser": "Wasser",
                "abgaben": "Abgaben", "vorsorge": "Vorsorge"}
SCHWERE_NAME = {"hoch": "Wichtig", "mittel": "Prüfen", "niedrig": "Tipp", "info": "Info"}

# Zustände, die das Formular „Anders beantworten …“ anbietet (Reihenfolge wie in der Karte)
FORM_ZUSTAND = ("zu_pruefen", "zu_klaeren", "wartet", "spaeter", "falsch", "abgelehnt", "ignoriert")

AKTION_ERLEDIGT = {"key": "erledigt", "name": "Erledigt", "icon": "mdi:check", "haupt": True}
AKTION_NICHTS = {"key": "hat_sich_erledigt", "name": "Nichts zu tun", "icon": "mdi:check-circle-outline"}
AKTION_ANDERS = {"key": "anders", "name": "Anders beantworten …", "icon": "mdi:dots-horizontal-circle-outline",
                 "formular": True}
AKTION_OFFEN = {"key": "offen", "name": "Wieder öffnen", "icon": "mdi:restore"}


def _eur(wert: Any) -> str:
    try:
        return f"{float(wert):,.0f} €".replace(",", ".")
    except (TypeError, ValueError):
        return ""


def _datum(iso: Any) -> str:
    s = str(iso or "")[:10]
    return f"{s[8:10]}.{s[5:7]}.{s[0:4]}" if len(s) == 10 else ""


def _quellen(quellen: Any) -> str:
    teile = []
    for q in quellen or []:
        if isinstance(q, dict):
            titel, url = str(q.get("titel") or "").strip(), str(q.get("url") or "").strip()
            if titel or url:
                teile.append(f"{titel} ({url})" if titel and url else titel or url)
        elif q:
            teile.append(str(q))
    return "Quellen: " + " · ".join(teile) if teile else ""


def _felder(status: str, spaeter: str, notiz: str) -> list[dict[str, Any]]:
    return [
        {"key": "zustand", "name": "Zustand", "typ": "auswahl", "pflicht": True,
         "wert": status if status in FORM_ZUSTAND else "",
         "optionen": [{"wert": k, "name": hinw.STATUS_TEXT[k]} for k in FORM_ZUSTAND]},
        {"key": "wieder_am", "name": "Bei „später“: wieder zeigen ab", "typ": "datum", "wert": spaeter or "",
         "hinweis": "Leer lassen = in 30 Tagen."},
        {"key": "notiz", "name": "Notiz", "typ": "text", "wert": notiz or ""},
        {"key": "eigene_antwort", "name": "Eigene Antwort (statt Zustand)", "typ": "text", "wert": "",
         "hinweis": "Freier Text, z. B. „ist längst bezahlt“. Er wird gedeutet (erledigt, stimmt nicht …); "
                    "gelingt das nicht, steht der Hinweis auf „zu klären“."},
    ]


def hinweis_eintrag(h: dict[str, Any], heute: str) -> tuple[dict[str, Any], bool]:
    """Ein Hinweis als Eintrag für „Zu entscheiden“ – (eintrag, offen)."""
    a = h.get("antwort") or {}
    st = str(a.get("status") or "offen")
    unter = [BEREICH_NAME.get(h.get("bereich"), ""), SCHWERE_NAME.get(h.get("schwere"), "")]
    if h.get("ersparnis"):
        unter.append(f"bis {_eur(h['ersparnis'])}/Jahr")
    if h.get("frist"):
        unter.append(f"Frist {_datum(h['frist'])}")
    if st != "offen":
        unter.append(hinw.STATUS_TEXT.get(st, st) + (f" bis {_datum(a.get('spaeter'))}" if st == "spaeter" else ""))
    text = [str(h.get("text") or "").strip(), _quellen(h.get("quellen"))]
    if a.get("notiz"):
        text.append(f"Notiz: {a['notiz']}")
    offen = bool(h.get("offen", True))
    e: dict[str, Any] = {
        "id": str(h["id"]), "datum": str(h.get("erstmals") or heute)[:10], "titel": str(h.get("titel") or ""),
        "unter": " · ".join(x for x in unter if x), "hinweis": "\n".join(x for x in text if x),
    }
    if h.get("betrag"):
        e["betrag"] = h["betrag"]
    if offen:
        e["aktionen"] = [dict(AKTION_ERLEDIGT), dict(AKTION_NICHTS), dict(AKTION_ANDERS)]
        e["felder"] = _felder(st, str(a.get("spaeter") or ""), str(a.get("notiz") or ""))
    else:
        e["aktionen"] = [dict(AKTION_OFFEN)]
    return e, offen


def hinweis_antwort(aktion: str, werte: dict[str, Any] | None) -> dict[str, Any]:
    """Aktion aus „Zu entscheiden“ → {antwort, spaeter, notiz} für ``async_beantworten`` – ValueError mit Text für
    den Nutzer, wenn etwas fehlt."""
    werte = werte or {}
    notiz = str(werte.get("notiz") or "").strip() or None
    if aktion in ("erledigt", "hat_sich_erledigt", "offen"):
        return {"antwort": aktion, "spaeter": None, "notiz": None}
    if aktion != "anders":
        raise ValueError(f"Unbekannte Aktion „{aktion}“.")
    zustand = str(werte.get("zustand") or "").strip()
    eigen = " ".join(str(werte.get("eigene_antwort") or "").split())[:60]
    if eigen:  # eigene Antwort geht vor dem Zustand
        return {"antwort": "eigen:" + eigen, "spaeter": str(werte.get("wieder_am") or "").strip()[:10] or None,
                "notiz": str(werte.get("notiz") or "").strip() or None}
    if zustand not in FORM_ZUSTAND:
        raise ValueError("Bitte einen Zustand wählen.")
    spaeter = str(werte.get("wieder_am") or "").strip()[:10] or None
    return {"antwort": zustand, "spaeter": spaeter if zustand == "spaeter" else None, "notiz": notiz}


def vorsorge_eintrag(p: dict[str, Any], heute: str) -> tuple[dict[str, Any], bool] | None:
    """Ein Punkt der Vorsorge-Checkliste – offen, solange nichts gefunden und nichts beantwortet ist. Punkte, zu
    denen ein Dokument gefunden wurde, sind keine Entscheidung und kommen nicht vor."""
    status = str(p.get("status") or "offen")
    if status == "gefunden":
        return None
    text = [f"Warum: {p['warum']}" if p.get("warum") else "", f"Wie: {p['wie']}" if p.get("wie") else "",
            _quellen(p.get("quellen")), f"Notiz: {p['notiz']}" if p.get("notiz") else ""]
    offen = status == "offen"
    unter = ["Erbe & Vorsorge", "wichtig" if p.get("wichtig") else ""]
    if not offen:
        unter.append({"erledigt": "erledigt", "nicht_relevant": "nicht relevant"}.get(status, status))
    e: dict[str, Any] = {"id": str(p["id"]), "datum": heute[:10], "titel": str(p.get("titel") or ""),
                         "unter": " · ".join(x for x in unter if x), "hinweis": "\n".join(x for x in text if x)}
    if offen:
        e["aktionen"] = [
            {"key": "erledigt", "name": "Erledigt", "icon": "mdi:check", "haupt": True},
            {"key": "nicht_relevant", "name": "Nicht relevant", "icon": "mdi:cancel"},
            {"key": "notiz", "name": "Mit Notiz erledigen …", "icon": "mdi:note-edit-outline", "formular": True},
        ]
        e["felder"] = [{"key": "notiz", "name": "Notiz (z. B. wo es liegt)", "typ": "text", "pflicht": True,
                        "wert": str(p.get("notiz") or "")}]
    else:
        e["aktionen"] = [dict(AKTION_OFFEN)]
    return e, offen


def vorsorge_antwort(aktion: str, werte: dict[str, Any] | None) -> dict[str, Any]:
    """Aktion → {status, notiz} für ``async_checkliste``."""
    werte = werte or {}
    if aktion in ("erledigt", "nicht_relevant"):
        return {"status": aktion, "notiz": None}
    if aktion == "offen":
        return {"status": "zuruecksetzen", "notiz": None}
    if aktion == "notiz":
        notiz = str(werte.get("notiz") or "").strip()
        if not notiz:
            raise ValueError("Bitte eine Notiz eintragen.")
        return {"status": "erledigt", "notiz": notiz[:500]}
    raise ValueError(f"Unbekannte Aktion „{aktion}“.")


def vorsorge_doppelt(ergebnis: dict[str, Any] | None) -> dict[str, str]:
    """Jedes Thema nur einmal (ab 2.3.1, Wunsch des Nutzers vom 1.1.2027): Zu einem offenen Punkt der Checkliste
    gibt es oft auch den Hinweis „… nicht gefunden“ (Kennung ``vorsorge_`` + Punkt). Solche Hinweise stehen nicht
    eigens unter den Hinweisen – die Antwort am Punkt erledigt beide, denn der Hinweis entsteht nur, solange der
    Punkt offen ist. Antwort {Hinweis-Kennung: Punkt-Kennung}."""
    offen = {str(p["id"]) for p in ((ergebnis or {}).get("vorsorge") or {}).get("punkte") or []
             if p.get("id") and str(p.get("status") or "offen") == "offen"}
    return {f"vorsorge_{pid}": pid for pid in offen}


def gruppen(ergebnis: dict[str, Any] | None, heute: str, mit_verworfen: bool = False) -> list[dict[str, Any]]:
    """Gruppen für ``assistent_offen``: Hinweise rund ums Haus und die Vorsorge-Checkliste."""
    ergebnis = ergebnis or {}
    doppelt = vorsorge_doppelt(ergebnis)
    offen_h: list[dict[str, Any]] = []
    zu_h: list[dict[str, Any]] = []
    for h in ergebnis.get("hinweise") or []:
        if not h.get("id") or h["id"] in doppelt:
            continue
        e, offen = hinweis_eintrag(h, heute)
        (offen_h if offen else zu_h).append(e)
    offen_v: list[dict[str, Any]] = []
    zu_v: list[dict[str, Any]] = []
    for p in (ergebnis.get("vorsorge") or {}).get("punkte") or []:
        paar = vorsorge_eintrag(p, heute) if p.get("id") else None
        if paar:
            (offen_v if paar[1] else zu_v).append(paar[0])
    return [
        {"key": GRUPPE_HINWEISE, "titel": "Strom & Wasser: Hinweise", "icon": "mdi:home-lightning-bolt-outline",
         "text": "Hinweise aus peBs Strom & Wasser (Verträge, Rechnungen, Zähler, Abgaben).\n"
                 "„Erledigt“ und „Nichts zu tun“ schließen ab; „Anders beantworten …“ bietet zu prüfen, zu klären, "
                 "wartet auf Antwort, später, nein – mache ich nicht und ignoriert.\n"
                 "Abgeschlossenes verschwindet hier und in der Karte; „Wieder öffnen“ holt es zurück.",
         "leer": "Keine offenen Hinweise.", "eintraege": offen_h, "verworfen": zu_h if mit_verworfen else []},
        {"key": GRUPPE_VORSORGE, "titel": "Erbe & Vorsorge: Checkliste", "icon": "mdi:shield-home-outline",
         "text": "Punkte der Vorsorge-Checkliste, zu denen kein Dokument gefunden wurde.\n"
                 "Liegt etwas im Ordner statt digital: „Mit Notiz erledigen …“ und eintragen, wo es liegt.\n"
                 "Jedes Thema steht nur einmal da: Der Hinweis „… nicht gefunden“ dazu ist mit der Antwort erledigt.\n"
                 "„Nicht relevant“ nimmt einen Punkt aus der Zählung.",
         "leer": "Alles beantwortet.", "eintraege": offen_v, "verworfen": zu_v if mit_verworfen else []},
    ]
