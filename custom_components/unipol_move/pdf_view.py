"""Vista HTTP autenticata che restituisce il rendiconto PDF di una fattura.

URL: /api/unipol_move/rendiconto/<numero fattura | da_addebitare>[?download=1]
Serve solo a utenti già autenticati su Home Assistant (requires_auth = True).
Il PDF viene generato dal sito ("stampa movimenti") con i transiti di quella fattura.
I rendiconti delle fatture già emesse restano in cache in /config/unipol_move/rendiconti/.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_HASS
from homeassistant.helpers import entity_registry as er

from .api import UnipolMoveApiError
from .const import CONF_HOLDER, DOMAIN

_LOGGER = logging.getLogger(__name__)
_SAFE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
PENDING = "da_addebitare"


def cache_dir(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(DOMAIN, "rendiconti"))


class UnipolMoveReportView(HomeAssistantView):
    url = "/api/unipol_move/rendiconto/{number}"
    name = "api:unipol_move:rendiconto"
    requires_auth = True

    async def get(self, request: web.Request, number: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app[KEY_HASS]
        if not _SAFE.match(number):
            return web.Response(status=400, text="Numero fattura non valido")

        # Cerca la fattura tra i contratti configurati
        found = None
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is not ConfigEntryState.LOADED or not entry.runtime_data.data:
                continue
            raw = entry.runtime_data.data.raw_for_invoice(number)
            if raw:
                found = (entry, raw)
                break
        if not found:
            return web.Response(status=404, text="Fattura non trovata o nessun movimento")
        entry, raw = found
        coordinator = entry.runtime_data
        invoice = next((i for i in coordinator.data.invoices() if i["numero"] == number), None)

        year = (invoice["competenza"][:4] if invoice else "") or "altro"
        path = cache_dir(hass) / year / f"{number}.pdf"
        cacheable = number != PENDING  # i movimenti da addebitare cambiano ancora

        def _read() -> bytes | None:
            return path.read_bytes() if cacheable and path.is_file() else None

        def _write(data: bytes) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        pdf = await hass.async_add_executor_job(_read)
        if pdf is None:
            try:
                pdf = await coordinator.api.get_report_pdf(raw, entry.options.get(CONF_HOLDER, ""))
            except UnipolMoveApiError as err:
                _LOGGER.warning("Rendiconto %s non disponibile: %s", number, err)
                return web.Response(status=502, text=f"PDF non disponibile: {err}")
            if cacheable:
                await hass.async_add_executor_job(_write, pdf)

        label = f"{invoice['competenza']}_{number}" if invoice and invoice["competenza"] else number
        filename = re.sub(r"[^A-Za-z0-9_.-]", "", f"UnipolMove_{label}") + ".pdf"
        disposition = "attachment" if request.query.get("download") == "1" else "inline"
        return web.Response(
            body=pdf,
            content_type="application/pdf",
            headers={
                "Content-Disposition": f'{disposition}; filename="{filename}"',
                "Cache-Control": "private, max-age=600",
            },
        )


class UnipolMoveInvoiceView(HomeAssistantView):
    """Fattura originale del contratto associato al sensore selezionato."""

    url = "/api/unipol_move/fattura/{entity_id}/{number}"
    name = "api:unipol_move:fattura"
    requires_auth = True

    async def get(self, request: web.Request, entity_id: str, number: str) -> web.Response:
        hass: HomeAssistant = request.app[KEY_HASS]
        if not _SAFE.fullmatch(number):
            return web.Response(status=400)
        user = request.get(KEY_HASS_USER)
        if user is None or not user.is_active or not user.permissions.check_entity(entity_id, POLICY_READ):
            return web.Response(status=403)
        registered = er.async_get(hass).async_get(entity_id)
        if registered is None or registered.platform != DOMAIN or not registered.config_entry_id:
            return web.Response(status=404)
        entry = hass.config_entries.async_get_entry(registered.config_entry_id)
        if (
            entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED
            or registered.unique_id != f"{entry.unique_id}_storico_fatture"
            or not entry.runtime_data.data
        ):
            return web.Response(status=404)
        coordinator = entry.runtime_data
        matches = [invoice for invoice in coordinator.data.official if invoice["numero"] == number]
        if len(matches) != 1 or not matches[0].get("id_documento"):
            return web.Response(status=404)
        try:
            pdf = await coordinator.api.get_invoice_pdf(matches[0]["id_documento"])
        except UnipolMoveApiError:
            return web.Response(status=502, text="Fattura originale non disponibile")
        return web.Response(
            body=pdf,
            content_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="UnipolMove_Fattura_{number}.pdf"',
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
