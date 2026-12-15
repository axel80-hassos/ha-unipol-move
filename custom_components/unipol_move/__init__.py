"""Integrazione Unipol Move (non ufficiale) per Home Assistant."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import aiohttp
import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import UnipolMoveApi
from .const import CONF_CONTRACT_ID, DOMAIN, SERVICE_RESEND_INVOICES, SERVICE_RESEND_MOVEMENTS
from .coordinator import UnipolMoveConfigEntry, UnipolMoveCoordinator
from .pdf_view import UnipolMoveInvoiceView, UnipolMoveReportView

PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

RESEND_SCHEMA = vol.Schema(
    {
        vol.Required("dal"): cv.date,
        vol.Optional("al"): cv.date,
        vol.Optional("targa"): cv.string,
    }
)

CARD_URL = "/unipol_move/unipol-move-card.js"
CARD_FILE = Path(__file__).parent / "www" / "unipol-move-card.js"


def new_session(hass: HomeAssistant) -> aiohttp.ClientSession:
    """Sessione dedicata: i cookie di login non devono finire nella sessione condivisa di HA."""
    return async_create_clientsession(hass, cookie_jar=aiohttp.CookieJar(quote_cookie=False))


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Registra una sola volta la vista dei PDF e la card della plancia."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("frontend_registered"):
        return
    hass.http.register_view(UnipolMoveReportView())
    hass.http.register_view(UnipolMoveInvoiceView())
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    version = (await hass.async_add_executor_job(CARD_FILE.stat)).st_mtime_ns
    add_extra_js_url(hass, f"{CARD_URL}?v={version}")
    data["frontend_registered"] = True


def _coordinators(hass: HomeAssistant) -> list[UnipolMoveCoordinator]:
    return [
        e.runtime_data
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED and e.runtime_data.data
    ]


def _in_range(day: date | None, call: ServiceCall) -> bool:
    if day is None or day < call.data["dal"]:
        return False
    return "al" not in call.data or day <= call.data["al"]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Azioni per rimandare gli eventi di movimenti e fatture già visti (recupero dello storico)."""

    async def resend_movements(call: ServiceCall) -> ServiceResponse:
        plate = (call.data.get("targa") or "").upper().replace(" ", "")
        sent = 0
        for coord in _coordinators(hass):
            for mov in sorted(coord.data.movements, key=lambda m: m["data"] or date.min):
                day = mov["data"].date() if mov.get("data") else None
                if _in_range(day, call) and (not plate or mov.get("targa") == plate):
                    coord.fire_movement(mov)
                    sent += 1
        return {"inviati": sent}

    async def resend_invoices(call: ServiceCall) -> ServiceResponse:
        sent = 0
        for coord in _coordinators(hass):
            for inv in sorted(coord.data.invoices(), key=lambda i: i.get("competenza") or ""):
                if _in_range(inv.get("data"), call):
                    coord.fire_invoice(inv)
                    sent += 1
        return {"inviate": sent}

    hass.services.async_register(
        DOMAIN, SERVICE_RESEND_MOVEMENTS, resend_movements, RESEND_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, SERVICE_RESEND_INVOICES, resend_invoices, RESEND_SCHEMA, SupportsResponse.OPTIONAL
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UnipolMoveConfigEntry) -> bool:
    api = UnipolMoveApi(
        new_session(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_CONTRACT_ID],
    )
    # La card si registra subito: funziona anche se il portale è giù all'avvio
    await _async_register_frontend(hass)
    coordinator = UnipolMoveCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: UnipolMoveConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: UnipolMoveConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
