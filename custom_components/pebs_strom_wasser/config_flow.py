"""Einrichtung und Optionen: Haushalt & Grundstück, Quellen (Paperless, Synology Drive, Mails), Energie."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_BEZUG,
    CONF_BODENRICHTWERT,
    CONF_DRIVE_ORDNER,
    CONF_DYN_AUFSCHLAG,
    CONF_DYN_GRUNDPREIS,
    CONF_EINSPEISUNG,
    CONF_GARTEN,
    CONF_GEMEINDE,
    CONF_GRUNDSTUECK,
    CONF_GV_AP,
    CONF_GV_GP,
    CONF_HEBESATZ,
    CONF_IMAP,
    CONF_INTERVALL,
    CONF_KINDER,
    CONF_MODUL1,
    CONF_NIEDERSCHLAG,
    CONF_ORDNUNG,
    CONF_PAPERLESS,
    CONF_PAPERLESS_SUCHE,
    CONF_PERSONEN,
    CONF_POOL,
    CONF_PREIS_HELFER,
    CONF_PREIS_SYNC,
    CONF_PREISSTAND,
    CONF_PV,
    CONF_SCHMUTZ,
    CONF_SPOT,
    CONF_VERSIEGELT,
    CONF_VERSORGER,
    CONF_VERSORGER_NAMEN,
    CONF_WALLBOX,
    CONF_WASSER_AB,
    CONF_WASSER_GRUND,
    CONF_WASSER_M3,
    CONF_WEBDAV,
    CONF_WOHNFLAECHE,
    CONF_WP_STROM,
    CONF_WP_WAERME,
    DOMAIN,
    IMAP_DOMAIN,
    KEIN,
    NAME,
    PAPERLESS_DOMAIN,
    STANDARD,
    WEBDAV_DOMAIN,
)

HAUSHALT = (CONF_PERSONEN, CONF_KINDER, CONF_WOHNFLAECHE, CONF_GRUNDSTUECK, CONF_BODENRICHTWERT, CONF_VERSIEGELT,
            CONF_POOL, CONF_GARTEN)
# ab 1.29.0: alles, was nur für den eigenen Ort gilt (vorher fest in wissen.py)
ORT = (CONF_GEMEINDE, CONF_VERSORGER, CONF_VERSORGER_NAMEN, CONF_HEBESATZ, CONF_GV_AP, CONF_GV_GP, CONF_MODUL1,
       CONF_PREISSTAND, CONF_WASSER_AB, CONF_WASSER_M3, CONF_WASSER_GRUND, CONF_SCHMUTZ, CONF_NIEDERSCHLAG)
QUELLEN = (CONF_PAPERLESS, CONF_PAPERLESS_SUCHE, CONF_WEBDAV, CONF_DRIVE_ORDNER, CONF_IMAP, CONF_INTERVALL,
           CONF_ORDNUNG)
ENERGIE = (CONF_BEZUG, CONF_EINSPEISUNG, CONF_PV, CONF_WP_STROM, CONF_WP_WAERME, CONF_WALLBOX, CONF_PREIS_HELFER,
           CONF_PREIS_SYNC, CONF_SPOT, CONF_DYN_AUFSCHLAG, CONF_DYN_GRUNDPREIS)
GANZ = {CONF_PERSONEN, CONF_KINDER, CONF_INTERVALL}
KOMMA = {CONF_WOHNFLAECHE, CONF_GRUNDSTUECK, CONF_BODENRICHTWERT, CONF_HEBESATZ, CONF_VERSIEGELT, CONF_POOL,
         CONF_GARTEN, CONF_DYN_AUFSCHLAG, CONF_DYN_GRUNDPREIS, CONF_GV_AP, CONF_GV_GP, CONF_MODUL1, CONF_WASSER_M3,
         CONF_WASSER_GRUND, CONF_SCHMUTZ, CONF_NIEDERSCHLAG}
JA_NEIN = {CONF_PREIS_SYNC, CONF_SPOT, CONF_ORDNUNG}
EINE_ENTITAET = {CONF_BEZUG, CONF_EINSPEISUNG, CONF_WALLBOX}
MEHRERE = {CONF_PV, CONF_WP_STROM, CONF_WP_WAERME}
EINHEIT = {CONF_WOHNFLAECHE: "m²", CONF_GRUNDSTUECK: "m²", CONF_BODENRICHTWERT: "€/m²", CONF_HEBESATZ: "%",
           CONF_VERSIEGELT: "m²", CONF_POOL: "m³", CONF_GARTEN: "m³", CONF_DYN_AUFSCHLAG: "ct/kWh",
           CONF_DYN_GRUNDPREIS: "€/Monat", CONF_INTERVALL: "h", CONF_GV_AP: "ct/kWh", CONF_GV_GP: "€/Monat",
           CONF_MODUL1: "€/Jahr", CONF_WASSER_M3: "€/m³", CONF_WASSER_GRUND: "€/Monat", CONF_SCHMUTZ: "€/m³",
           CONF_NIEDERSCHLAG: "€/m²"}
GRENZE = {CONF_PERSONEN: 20, CONF_KINDER: 12, CONF_WOHNFLAECHE: 2000, CONF_GRUNDSTUECK: 100000,
          CONF_BODENRICHTWERT: 20000, CONF_HEBESATZ: 3000, CONF_VERSIEGELT: 20000, CONF_POOL: 500, CONF_GARTEN: 2000,
          CONF_DYN_AUFSCHLAG: 60, CONF_DYN_GRUNDPREIS: 60, CONF_INTERVALL: 168, CONF_GV_AP: 200, CONF_GV_GP: 200,
          CONF_MODUL1: 5000, CONF_WASSER_M3: 50, CONF_WASSER_GRUND: 500, CONF_SCHMUTZ: 50, CONF_NIEDERSCHLAG: 50}


def _eintraege(hass: HomeAssistant, domain: str) -> list[selector.SelectOptionDict]:
    optionen = [selector.SelectOptionDict(value=e.entry_id, label=e.title or domain)
                for e in hass.config_entries.async_entries(domain)]
    return [selector.SelectOptionDict(value="", label="automatisch"), *optionen,
            selector.SelectOptionDict(value=KEIN, label="nicht verwenden")]


def vorschlaege(hass: HomeAssistant) -> dict[str, Any]:
    """Personen zählen; Energie-Zähler kommen automatisch aus dem Energie-Dashboard."""
    v: dict[str, Any] = {}
    personen = hass.states.async_entity_ids("person")
    if personen:
        v[CONF_PERSONEN] = len(personen)
    return v


def _schema(hass: HomeAssistant, felder: tuple[str, ...], werte: dict[str, Any]) -> vol.Schema:
    s: dict[Any, Any] = {}
    for f in felder:
        standard = werte.get(f, STANDARD.get(f))
        if f in GANZ or f in KOMMA:
            # unit_of_measurement nur mitgeben, wenn es eine gibt – None lehnt der Selektor ab
            konfig = selector.NumberSelectorConfig(min=1 if f == CONF_INTERVALL else 0, max=GRENZE.get(f, 100000),
                                                   step=1 if f in GANZ else 0.01,
                                                   mode=selector.NumberSelectorMode.BOX)
            if EINHEIT.get(f):
                konfig["unit_of_measurement"] = EINHEIT[f]
            sel = selector.NumberSelector(konfig)
        elif f in JA_NEIN:
            sel = selector.BooleanSelector()
        elif f in (CONF_PAPERLESS, CONF_WEBDAV, CONF_IMAP):
            domain = {CONF_PAPERLESS: PAPERLESS_DOMAIN, CONF_WEBDAV: WEBDAV_DOMAIN, CONF_IMAP: IMAP_DOMAIN}[f]
            sel = selector.SelectSelector(selector.SelectSelectorConfig(options=_eintraege(hass, domain),
                                                                        mode=selector.SelectSelectorMode.DROPDOWN))
        elif f in EINE_ENTITAET:
            sel = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
        elif f in MEHRERE:
            sel = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor", multiple=True))
        elif f == CONF_PREIS_HELFER:
            sel = selector.EntitySelector(selector.EntitySelectorConfig(domain=["input_number", "number"]))
        else:
            sel = selector.TextSelector(selector.TextSelectorConfig(multiline=f in (CONF_PAPERLESS_SUCHE,
                                                                                     CONF_DRIVE_ORDNER,
                                                                                     CONF_VERSORGER_NAMEN)))
        if (f in EINE_ENTITAET or f == CONF_PREIS_HELFER) and not standard:
            s[vol.Optional(f)] = sel
        elif f in MEHRERE:
            s[vol.Optional(f, default=list(standard or []))] = sel
        else:
            s[vol.Optional(f, default=standard if standard is not None else "")] = sel
    return vol.Schema(s)


def _bereinigen(felder: tuple[str, ...], eingabe: dict[str, Any], alt: dict[str, Any]) -> dict[str, Any]:
    aus = dict(alt)
    for f in felder:
        wert = eingabe.get(f)
        if f in GANZ:
            aus[f] = int(wert or STANDARD[f])
        elif f in KOMMA:
            aus[f] = float(wert) if wert not in (None, "") else float(STANDARD[f])
        elif f in JA_NEIN:
            aus[f] = bool(wert)
        elif f in MEHRERE:
            aus[f] = list(wert or [])
        else:
            aus[f] = wert or ""
    return aus


class StromWasserConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._daten: dict[str, Any] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        werte = {**STANDARD, **vorschlaege(self.hass)}
        if user_input is not None:
            self._daten = _bereinigen(HAUSHALT, user_input, werte)
            return await self.async_step_ort()
        return self.async_show_form(step_id="user", data_schema=_schema(self.hass, HAUSHALT, werte))

    async def async_step_ort(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._daten = _bereinigen(ORT, user_input, self._daten)
            return await self.async_step_quellen()
        return self.async_show_form(step_id="ort", data_schema=_schema(self.hass, ORT, self._daten))

    async def async_step_quellen(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._daten = _bereinigen(QUELLEN, user_input, self._daten)
            return await self.async_step_energie()
        return self.async_show_form(step_id="quellen", data_schema=_schema(self.hass, QUELLEN, self._daten))

    async def async_step_energie(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            daten = _bereinigen(ENERGIE, user_input, self._daten)
            return self.async_create_entry(title=NAME, data={}, options=daten)
        return self.async_show_form(step_id="energie", data_schema=_schema(self.hass, ENERGIE, self._daten))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return StromWasserOptionsFlow()


class StromWasserOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="init", menu_options=["haushalt", "ort", "quellen", "energie"])

    async def _abschnitt(self, name: str, felder: tuple[str, ...], user_input: dict[str, Any] | None
                         ) -> ConfigFlowResult:
        alt = {**STANDARD, **(self.config_entry.options or {})}
        if user_input is not None:
            return self.async_create_entry(data=_bereinigen(felder, user_input, alt))
        return self.async_show_form(step_id=name, data_schema=_schema(self.hass, felder, alt))

    async def async_step_haushalt(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._abschnitt("haushalt", HAUSHALT, user_input)

    async def async_step_ort(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._abschnitt("ort", ORT, user_input)

    async def async_step_quellen(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._abschnitt("quellen", QUELLEN, user_input)

    async def async_step_energie(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._abschnitt("energie", ENERGIE, user_input)
