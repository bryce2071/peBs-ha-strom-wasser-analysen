"""Dokumente aus Synology Drive im peBs Assistenten zeigen (ab 2.7.0) – Vorlage: peBs Versicherungen & Verträge.

Erlaubt sind nur Administratoren und nur Dateien, die die Integration selbst gelesen hat.
"""

from __future__ import annotations

import base64
import mimetypes
from urllib.parse import quote

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS

from . import quellen
from .const import CONF_WEBDAV, DATEI_URL, DOMAIN


class DateiAnsicht(HomeAssistantView):
    """GET /api/pebs_strom_wasser/datei/<Kurzform des Dokumentschlüssels>."""

    url = DATEI_URL + "/{dok_id}"
    name = "api:pebs_strom_wasser:datei"
    requires_auth = True

    async def get(self, request: web.Request, dok_id: str) -> web.Response:
        hass = request.app[KEY_HASS]
        benutzer = request.get("hass_user")
        if benutzer is None or not benutzer.is_admin:
            raise web.HTTPForbidden(text="Nur für Administratoren.")
        eintrag = next((e for e in hass.config_entries.async_entries(DOMAIN) if e.state is ConfigEntryState.LOADED), None)
        u = eintrag.runtime_data if eintrag is not None else None
        try:
            schluessel = base64.urlsafe_b64decode(dok_id + "=" * (-len(dok_id) % 4)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            schluessel = ""
        if u is None or not schluessel.startswith("drive:") or schluessel not in u.daten["belege"]:
            raise web.HTTPNotFound(text="Dokument unbekannt.")
        zugang = quellen.webdav_zugang(hass, u.opt.get(CONF_WEBDAV))
        if not zugang:
            raise web.HTTPServiceUnavailable(text="Synology Drive (WebDAV) ist nicht eingerichtet.")
        pfad = schluessel.split(":", 1)[1]
        try:
            inhalt = await quellen.webdav_datei(hass, zugang, pfad)
        except Exception as err:  # noqa: BLE001 – NAS nicht erreichbar: als Meldung in der Vorschau
            raise web.HTTPBadGateway(text=f"Synology Drive nicht erreichbar: {err}"[:200]) from err
        name = pfad.rsplit("/", 1)[-1]
        return web.Response(body=inhalt, content_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
                            headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}",
                                     "Cache-Control": "private, no-store"})
