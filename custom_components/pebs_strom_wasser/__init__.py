"""peBs Strom & Wasser – Strom- und Wasserkosten, Verträge, Grundsteuer, Erbe & Vorsorge.

Liest Rechnungen, Verträge und Bescheide aus Paperless-ngx und Synology Drive (WebDAV), Versorger-Mails und die
Finanzguru-Vorschau per IMAP, Verbrauch und Erzeugung aus den Statistiken des Energie-Dashboards und
Börsenstrompreise für die Simulation eines dynamischen Tarifs. Daraus entstehen Verträge mit Fristen, Kosten je
Jahr, Prognosen, Hinweise mit Ersparnis und ein Kalender. Die Karte ``custom:pebs-strom-wasser-karte`` wird
automatisch auf allen Dashboards geladen.
In Paperless wird nichts geändert; die Paperless-Ordnung gehört seit 2.0.0 zum peBs Assistenten.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    ANTWORTEN,
    DIENST_VERBUND_DOKUMENTE,
    DIENST_VERBUND_KORREKTUR,
    DIENST_VERBUND_EINTRAEGE,
    DIENST_VERBUND_STATUS,
    DIENST_EINTRAG_ERLEDIGT,
    DIENST_ASSISTENT_OFFEN,
    DIENST_ASSISTENT_ENTSCHEIDEN,
    VERBUND_STATUS,
    CHECKLISTE_STATUS,
    DIENST_ABRECHNUNG,
    DIENST_AKTUALISIEREN,
    DIENST_ANTWORT,
    DIENST_CHECKLISTE,
    DIENST_DATEN,
    DIENST_GRUNDSTEUER,
    DIENST_PROBELAUF,
    DIENST_TARIF,
    DIENST_TARIFCHECK_EINSTELLEN,
    DIENST_TARIFCHECK_EINTRAGEN,
    DIENST_ZAEHLER,
    DOMAIN,
    KARTE_URL,
    SPARTEN,
    STATIC_URL,
)
from .datei import DateiAnsicht
from .koordinator import Uebersicht

PLATFORMS = [Platform.SENSOR, Platform.BUTTON, Platform.CALENDAR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type StromWasserConfigEntry = ConfigEntry[Uebersicht]

_ZAHL = vol.Any(None, vol.Coerce(float))
_TEXT = vol.Any(None, cv.string)
SCHEMA_TARIF = vol.Schema({
    vol.Optional("id"): cv.string, vol.Optional("loeschen"): cv.string,
    vol.Optional("sparte", default="strom"): vol.In(SPARTEN), vol.Optional("lieferant"): _TEXT,
    vol.Optional("tarif"): _TEXT, vol.Optional("beginn"): _TEXT, vol.Optional("ende"): _TEXT,
    vol.Optional("ap_ct_brutto"): _ZAHL, vol.Optional("gp_monat_brutto"): _ZAHL, vol.Optional("bonus_eur"): _ZAHL,
    vol.Optional("bonus_datum"): _TEXT, vol.Optional("preisgarantie_bis"): _TEXT,
    vol.Optional("laufzeit_monate"): _ZAHL, vol.Optional("kuendigungsfrist_monate"): _ZAHL,
    vol.Optional("abschlag_eur"): _ZAHL, vol.Optional("notiz"): _TEXT,
})
SCHEMA_ZAEHLER = vol.Schema({
    vol.Optional("id"): cv.string, vol.Optional("loeschen"): cv.string,
    vol.Optional("sparte", default="strom"): vol.In(SPARTEN), vol.Optional("datum"): _TEXT,
    vol.Optional("stand"): _ZAHL, vol.Optional("zaehler"): _TEXT, vol.Optional("notiz"): _TEXT,
})
SCHEMA_ABRECHNUNG = vol.Schema({
    vol.Optional("id"): cv.string, vol.Optional("loeschen"): cv.string,
    vol.Optional("sparte", default="wasser"): vol.In(SPARTEN), vol.Optional("von"): _TEXT, vol.Optional("bis"): _TEXT,
    vol.Optional("menge"): _ZAHL, vol.Optional("kosten"): _ZAHL, vol.Optional("abschlag_neu"): _ZAHL,
    vol.Optional("lieferant"): _TEXT, vol.Optional("notiz"): _TEXT,
})
SCHEMA_GRUNDSTEUER = vol.Schema({
    vol.Optional("id"): cv.string, vol.Optional("loeschen"): cv.string, vol.Optional("objekt"): _TEXT,
    vol.Optional("abbuchung"): _TEXT, vol.Optional("jahresbetrag"): _ZAHL, vol.Optional("flaeche"): _ZAHL,
    vol.Optional("bodenrichtwert"): _ZAHL, vol.Optional("hebesatz"): _ZAHL, vol.Optional("messbetrag"): _ZAHL,
    vol.Optional("grundsteuerwert"): _ZAHL, vol.Optional("anteil"): _ZAHL, vol.Optional("notiz"): _TEXT,
})
SCHEMA_ANTWORT = vol.Schema({vol.Required("hinweis_id"): cv.string, vol.Required("antwort"): vol.Any(vol.In(ANTWORTEN), vol.Match(r"^eigen:\S.{0,79}$")),
                             vol.Optional("notiz"): cv.string, vol.Optional("spaeter"): cv.string})
SCHEMA_CHECKLISTE = vol.Schema({vol.Required("punkt"): cv.string, vol.Required("status"): vol.In(CHECKLISTE_STATUS),
                                vol.Optional("notiz"): cv.string})
SCHEMA_PROBE = vol.Schema({vol.Required("text"): cv.string, vol.Optional("titel", default=""): cv.string})
# bereich: nur diesen Teil des Ergebnisses (z. B. „tarifcheck“ für Claude) – leer = alles für die Karte
SCHEMA_DATEN = vol.Schema({vol.Optional("bereich"): cv.string})
# Tarif-Check (ab 1.30.0): Recherche der Woche von Claude; geprüft wird in tarifcheck.markt_pruefen
SCHEMA_TARIFCHECK = vol.Schema({
    vol.Optional("angebote", default=list): vol.All(cv.ensure_list, vol.Length(max=60), [dict]),
    vol.Optional("rahmen"): vol.Any(None, dict),
    vol.Optional("notiz"): vol.Any(None, vol.All(cv.string, vol.Length(max=2000))),
    vol.Optional("quellen", default=list): vol.All(cv.ensure_list, vol.Length(max=40), [vol.Any(cv.string, dict)]),
    vol.Optional("stand"): vol.Any(None, cv.string),
    vol.Optional("ersetzen", default=True): cv.boolean,
    vol.Optional("von"): vol.Any(None, vol.All(cv.string, vol.Length(max=40))),
})
SCHEMA_TARIFCHECK_EIN = vol.Schema({
    vol.Optional("smart_meter"): vol.Any(None, vol.In(["ja", "nein", "unbekannt"])),
    vol.Optional("schwelle_eur"): _ZAHL,
    vol.Optional("auto_kwh_h"): _ZAHL,
})


def _uebersicht(hass: HomeAssistant) -> Uebersicht:
    for eintrag in hass.config_entries.async_entries(DOMAIN):
        if eintrag.state is ConfigEntryState.LOADED:
            return eintrag.runtime_data
    raise ServiceValidationError("peBs Strom & Wasser ist nicht eingerichtet oder noch nicht geladen.")


def _datum_pruefen(d: dict[str, Any], *felder: str) -> None:
    import datetime as dt  # noqa: PLC0415

    for f in felder:
        if d.get(f):
            try:
                dt.date.fromisoformat(str(d[f])[:10])
            except ValueError as err:
                raise ServiceValidationError(f"„{f}“ bitte als Datum JJJJ-MM-TT angeben.") from err


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Dienste einmalig anmelden (sie greifen auf den geladenen Eintrag zu)."""

    async def _aktualisieren(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).async_aktualisieren("Dienst", holen=True)

    async def _daten(call: ServiceCall) -> ServiceResponse:
        u = _uebersicht(hass)
        ergebnis = u.ergebnis or {}
        if bereich := str(call.data.get("bereich") or "").strip():
            if bereich not in ergebnis:
                raise ServiceValidationError(f"Bereich „{bereich}“ gibt es nicht – vorhanden: "
                                             f"{', '.join(sorted(k for k in ergebnis if k != 'status'))}.")
            return {bereich: ergebnis[bereich], "stand": ergebnis.get("stand"), "status": u.status}
        return {**ergebnis, "status": u.status}

    async def _tarif(call: ServiceCall) -> ServiceResponse:
        d = dict(call.data)
        loeschen = d.pop("loeschen", None)
        if not loeschen and not d.get("id") and (not d.get("lieferant") or not d.get("beginn")):
            raise ServiceValidationError("Für einen neuen Tarif bitte mindestens Lieferant und Beginn angeben.")
        _datum_pruefen(d, "beginn", "ende", "bonus_datum", "preisgarantie_bis")
        return await _uebersicht(hass).async_liste("tarife", d, loeschen)

    async def _zaehler(call: ServiceCall) -> ServiceResponse:
        d = dict(call.data)
        loeschen = d.pop("loeschen", None)
        if not loeschen and (not d.get("datum") or d.get("stand") is None):
            raise ServiceValidationError("Bitte Datum und Zählerstand angeben.")
        _datum_pruefen(d, "datum")
        return await _uebersicht(hass).async_liste("zaehler", d, loeschen)

    async def _abrechnung(call: ServiceCall) -> ServiceResponse:
        d = dict(call.data)
        loeschen = d.pop("loeschen", None)
        if not loeschen and (not d.get("von") or not d.get("bis") or d.get("menge") is None):
            raise ServiceValidationError("Bitte Zeitraum (von, bis) und Menge angeben.")
        _datum_pruefen(d, "von", "bis")
        kosten = d.pop("kosten", None)
        if kosten is not None:
            d[{"wasser": "gesamt", "einspeisung": "betrag"}.get(d.get("sparte", "wasser"), "brutto")] = kosten
        return await _uebersicht(hass).async_liste("abrechnungen", d, loeschen)

    async def _grundsteuer(call: ServiceCall) -> ServiceResponse:
        d = dict(call.data)
        loeschen = d.pop("loeschen", None)
        if not loeschen and not d.get("objekt"):
            raise ServiceValidationError("Bitte das Objekt (z. B. Straße und Hausnummer) angeben.")
        return await _uebersicht(hass).async_liste("grundsteuer", d, loeschen)

    async def _verbund_eintraege(call: ServiceCall) -> ServiceResponse:
        return _uebersicht(hass).verbund_eintraege()

    async def _verbund_dokumente(call: ServiceCall) -> ServiceResponse:
        return _uebersicht(hass).verbund_dokumente(call.data["bezuege"])

    async def _verbund_status(call: ServiceCall) -> ServiceResponse:
        d = call.data
        return await _uebersicht(hass).async_verbund_status(d["id"], d["status"], d.get("von") or "",
                                                            d.get("von_name"))

    async def _eintrag_erledigt(call: ServiceCall) -> ServiceResponse:
        d = call.data
        return await _uebersicht(hass).async_eintrag_erledigt(d["ziel"], d["auftrag"], d["grund"], d["antwort"],
                                                              d["rueckgaengig"], d["ziele"])

    async def _assistent_offen(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).assistent_offen(bool(call.data.get("mit_verworfen")))

    async def _assistent_entscheiden(call: ServiceCall) -> ServiceResponse:
        d = call.data
        return await _uebersicht(hass).async_assistent_entscheiden(d["gruppe"], d["id"], d["aktion"], d.get("werte"))

    async def _antwort(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).async_beantworten(call.data["hinweis_id"], call.data["antwort"],
                                                        call.data.get("notiz"), spaeter=call.data.get("spaeter"))

    async def _checkliste(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).async_checkliste(call.data["punkt"], call.data["status"],
                                                       call.data.get("notiz"))

    async def _probelauf(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).async_probelauf(call.data["text"], call.data.get("titel") or "")

    async def _nur_admin(call: ServiceCall) -> None:
        if call.context.user_id:
            benutzer = await hass.auth.async_get_user(call.context.user_id)
            if benutzer is None or not benutzer.is_admin:
                raise Unauthorized(context=call.context)

    async def _verbund_korrektur(call: ServiceCall) -> ServiceResponse:
        return await _uebersicht(hass).async_verbund_korrektur(dict(call.data))

    async def _tarifcheck_eintragen(call: ServiceCall) -> ServiceResponse:
        """Tarif-Check (ab 1.30.0): Claude trägt die Recherche der Woche ein – nur Administratoren."""
        await _nur_admin(call)
        _datum_pruefen(call.data, "stand")
        return await _uebersicht(hass).async_tarifcheck_eintragen(dict(call.data))

    async def _tarifcheck_einstellen(call: ServiceCall) -> ServiceResponse:
        try:
            return await _uebersicht(hass).async_tarifcheck_einstellen(dict(call.data))
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    def anmelden(name: str, funktion: Any, schema: vol.Schema | None, antwort: SupportsResponse) -> None:
        hass.services.async_register(DOMAIN, name, funktion, schema=schema, supports_response=antwort)

    optional = SupportsResponse.OPTIONAL
    anmelden(DIENST_AKTUALISIEREN, _aktualisieren, None, optional)
    anmelden(DIENST_DATEN, _daten, SCHEMA_DATEN, SupportsResponse.ONLY)
    anmelden(DIENST_TARIF, _tarif, SCHEMA_TARIF, optional)
    anmelden(DIENST_ZAEHLER, _zaehler, SCHEMA_ZAEHLER, optional)
    anmelden(DIENST_ABRECHNUNG, _abrechnung, SCHEMA_ABRECHNUNG, optional)
    anmelden(DIENST_GRUNDSTEUER, _grundsteuer, SCHEMA_GRUNDSTEUER, optional)
    anmelden(DIENST_ANTWORT, _antwort, SCHEMA_ANTWORT, optional)
    anmelden(DIENST_VERBUND_EINTRAEGE, _verbund_eintraege, vol.Schema({}), SupportsResponse.ONLY)
    anmelden(DIENST_VERBUND_DOKUMENTE, _verbund_dokumente,
             vol.Schema({vol.Required("bezuege"): vol.All(cv.ensure_list, [cv.string])}), SupportsResponse.ONLY)
    anmelden(DIENST_VERBUND_KORREKTUR, _verbund_korrektur, vol.Schema({vol.Optional("aktion", default="stand"): cv.string, vol.Optional("dokument"): vol.Any(None, cv.string),
                         vol.Optional("paperless_id"): vol.Any(None, vol.Coerce(int)), vol.Optional("id"): vol.Any(None, cv.string),
                         vol.Optional("wert"): vol.Any(None, cv.string), vol.Optional("angaben"): dict}), optional)
    anmelden(DIENST_VERBUND_STATUS, _verbund_status, vol.Schema({
        vol.Required("id"): cv.string, vol.Required("status"): vol.In(VERBUND_STATUS),
        vol.Optional("von", default=""): cv.string, vol.Optional("von_name"): cv.string,
        vol.Optional("notiz"): cv.string}), optional)
    anmelden(DIENST_EINTRAG_ERLEDIGT, _eintrag_erledigt, vol.Schema({  # ab 1.27.0, ruft der peBs Assistent auf
        vol.Required("ziel"): vol.All(cv.string, vol.Length(min=1, max=160)),
        vol.Optional("auftrag", default=""): vol.All(cv.string, vol.Length(max=40)),
        vol.Optional("grund", default=""): vol.All(cv.string, vol.Length(max=500)),
        vol.Optional("antwort", default=""): vol.All(cv.string, vol.Length(max=1000)),
        vol.Optional("rueckgaengig", default=False): cv.boolean,
        vol.Optional("ziele", default=list): vol.All(cv.ensure_list, vol.Length(max=20),
                                                     [vol.All(cv.string, vol.Length(max=160))]),
    }, extra=vol.REMOVE_EXTRA), optional)
    # ab 2.3.0: Hinweise und Vorsorge-Checkliste stehen im peBs Assistenten unter „Zu entscheiden“
    anmelden(DIENST_ASSISTENT_OFFEN, _assistent_offen,
             vol.Schema({vol.Optional("mit_verworfen", default=False): cv.boolean}, extra=vol.REMOVE_EXTRA),
             SupportsResponse.ONLY)
    anmelden(DIENST_ASSISTENT_ENTSCHEIDEN, _assistent_entscheiden, vol.Schema({
        vol.Required("gruppe"): vol.All(cv.string, vol.Length(max=40)),
        vol.Required("id"): vol.All(cv.string, vol.Length(max=160)),
        vol.Required("aktion"): vol.All(cv.string, vol.Length(max=40)),
        vol.Optional("werte"): vol.Any(None, dict),
        vol.Optional("trotzdem", default=False): cv.boolean,
    }, extra=vol.REMOVE_EXTRA), optional)
    anmelden(DIENST_CHECKLISTE, _checkliste, SCHEMA_CHECKLISTE, optional)
    anmelden(DIENST_PROBELAUF, _probelauf, SCHEMA_PROBE, SupportsResponse.ONLY)
    anmelden(DIENST_TARIFCHECK_EINTRAGEN, _tarifcheck_eintragen, SCHEMA_TARIFCHECK, optional)
    anmelden(DIENST_TARIFCHECK_EINSTELLEN, _tarifcheck_einstellen, SCHEMA_TARIFCHECK_EIN, optional)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: StromWasserConfigEntry) -> bool:
    u = Uebersicht(hass, entry)
    entry.runtime_data = u
    await u.async_laden()
    entry.async_on_unload(u.async_stop)
    await _karte_anmelden(hass)
    entry.async_on_unload(lambda: _karte_abmelden(hass))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await u.async_start()
    entry.async_on_unload(entry.add_update_listener(_optionen_geaendert))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: StromWasserConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _optionen_geaendert(hass: HomeAssistant, entry: StromWasserConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def _karte_anmelden(hass: HomeAssistant) -> None:
    """Karte ausliefern und auf allen Dashboards laden (keine Dashboard-Ressource nötig)."""
    merker = hass.data.setdefault(DOMAIN, {})
    if not merker.get("statisch"):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), True)]
        )
        merker["statisch"] = True
        hass.http.register_view(DateiAnsicht())
    frontend.add_extra_js_url(hass, KARTE_URL)
    merker["karte"] = True


def _karte_abmelden(hass: HomeAssistant) -> None:
    merker = hass.data.setdefault(DOMAIN, {})
    if merker.pop("karte", False):
        frontend.remove_extra_js_url(hass, KARTE_URL)
