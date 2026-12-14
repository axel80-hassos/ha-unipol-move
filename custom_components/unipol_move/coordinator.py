"""Coordinator: scarica i transiti a intervalli regolari e calcola i totali."""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    normalize_invoice,
    UnipolMoveApi,
    UnipolMoveApiError,
    UnipolMoveAuthError,
    movement_date,
    normalize_movement,
)
from .const import CONF_PLATES, DOMAIN, EVENT_INVOICE, EVENT_MOVEMENT, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type UnipolMoveConfigEntry = ConfigEntry[UnipolMoveCoordinator]


def _sum(movs: list[dict]) -> float:
    return round(sum(m["importo"] or 0 for m in movs), 2)


# Categorie di movimento che non sono pedaggi (vedi api._KIND_CATEGORIES)
PARKING_CATEGORIES = ("parcheggio", "area_c", "traghetto")


def is_parking(mov: dict) -> bool:
    return mov.get("categoria") in PARKING_CATEGORIES


def _split(movs: list[dict]) -> tuple[float, float]:
    """(pedaggi, parcheggi e altri servizi) di un gruppo di movimenti."""
    parking = [m for m in movs if is_parking(m)]
    return round(_sum(movs) - _sum(parking), 2), _sum(parking)


@dataclass
class UnipolMoveData:
    """Movimenti normalizzati (più recenti prima) e dati grezzi per la diagnostica."""

    movements: list[dict] = field(default_factory=list)
    to_be_charged: list[dict] = field(default_factory=list)
    devices: list[str] = field(default_factory=list)
    extra_plates: list[str] = field(default_factory=list)
    raw_sample: dict[str, Any] = field(default_factory=dict)
    today: date = field(default_factory=date.today)
    updated: datetime | None = None
    stale: bool = False
    official: list[dict] = field(default_factory=list)

    # ---- filtri ----
    def in_month(self, year: int, month: int) -> list[dict]:
        return [m for m in self.movements if (d := movement_date(m)) and d.year == year and d.month == month]

    def in_year(self, year: int) -> list[dict]:
        return [m for m in self.movements if (d := movement_date(m)) and d.year == year]

    @property
    def current_month(self) -> list[dict]:
        return self.in_month(self.today.year, self.today.month)

    @property
    def previous_month(self) -> list[dict]:
        y, m = (self.today.year, self.today.month - 1) if self.today.month > 1 else (self.today.year - 1, 12)
        return self.in_month(y, m)

    @property
    def current_year(self) -> list[dict]:
        return self.in_year(self.today.year)

    @property
    def last(self) -> dict | None:
        return self.movements[0] if self.movements else None

    @property
    def last_toll(self) -> dict | None:
        """Ultimo movimento con una tratta (esclude canoni e altri addebiti)."""
        return next((m for m in self.movements if m.get("da") or m.get("a")), None)

    @property
    def plates(self) -> list[str]:
        return sorted({m["targa"] for m in self.movements if m.get("targa")} | set(self.extra_plates))

    def for_plate(self, plate: str, period: str) -> list[dict]:
        movs = self.current_month if period == "mese" else self.current_year
        return [m for m in movs if m.get("targa") == plate]

    def plate_total(self, plate: str, period: str) -> float:
        return _sum(self.for_plate(plate, period))

    # ---- fatture (ricostruite dai movimenti con numeroFattura) ----
    def invoices(self) -> list[dict]:
        """Fatture ufficiali (se disponibili) con la parte pedaggi, parcheggi e costi fissi."""
        groups: dict[str, list[dict]] = defaultdict(list)
        for m in self.movements:
            if m.get("fattura"):
                groups[str(m["fattura"])].append(m)
        # I movimenti coprono circa l'ultimo anno: per i mesi precedenti al movimento più vecchio
        # i pedaggi non si conoscono (meglio "non disponibile" che attribuirli al canone)
        dates = [m["data"] for m in self.movements if m.get("data")]
        oldest = min(dates).date().replace(day=1) if dates else self.today - timedelta(days=330)
        covered_from = f"{oldest.year}-{oldest.month:02d}"
        out: list[dict] = []
        seen: set[str] = set()
        for inv in self.official:
            movs = groups.get(inv["numero"], [])
            seen.add(inv["numero"])
            if movs or (inv["competenza"] and inv["competenza"] >= covered_from):
                tolls, parking = _split(movs)
                fixed = round(inv["totale"] - tolls - parking, 2)
            else:
                tolls = parking = fixed = None
            out.append(inv | _movs_info(movs) | {
                "importo": inv["totale"], "pedaggi": tolls, "parcheggi": parking, "costi_fissi": fixed,
            })
        # Senza elenco ufficiale (o fatture non ancora presenti): ricostruzione dai soli movimenti
        for number, movs in groups.items():
            if number in seen:
                continue
            info = _movs_info(movs)
            al = info["al"]
            tolls, parking = _split(movs)
            out.append(info | {
                "numero": number, "importo": _sum(movs), "totale": None, "pedaggi": tolls, "parcheggi": parking,
                "costi_fissi": None,
                "data": None, "competenza": f"{al.year}-{al.month:02d}" if al else "", "stato": None,
                "tipologia": "FATTURA", "id_documento": None,
            })
        return sorted(out, key=lambda f: (f["competenza"], f["data"] or date.min), reverse=True)

    def invoices_in_year(self, year: int) -> list[dict]:
        return [i for i in self.invoices() if i["competenza"][:4] == str(year)]

    def raw_for_invoice(self, number: str) -> list[dict]:
        if number == "da_addebitare":
            return [m["_raw"] for m in self.to_be_charged]
        return [m["_raw"] for m in self.movements if str(m.get("fattura")) == number]

    # ---- totali ----
    @property
    def total_current_month(self) -> float:
        return _sum(self.current_month)

    @property
    def total_previous_month(self) -> float:
        return _sum(self.previous_month)

    @property
    def total_current_year(self) -> float:
        return _sum(self.current_year)

    @property
    def total_12_months(self) -> float:
        return _sum(self.movements)

    @property
    def total_to_be_charged(self) -> float:
        return _sum(self.to_be_charged)

    def monthly_totals(self) -> dict[str, float]:
        """Totale per mese 'AAAA-MM', dal più vecchio."""
        out: dict[str, float] = defaultdict(float)
        for m in self.movements:
            if d := movement_date(m):
                out[f"{d.year}-{d.month:02d}"] += m["importo"] or 0
        return {k: round(v, 2) for k, v in sorted(out.items())}

    def top_routes(self, limit: int = 10) -> list[dict]:
        routes: dict[str, dict] = {}
        for m in self.movements:
            if not (m.get("da") or m.get("a")):
                continue
            r = routes.setdefault(m["tratta"], {"tratta": m["tratta"], "transiti": 0, "totale": 0.0})
            r["transiti"] += 1
            r["totale"] = round(r["totale"] + (m["importo"] or 0), 2)
        return sorted(routes.values(), key=lambda r: r["transiti"], reverse=True)[:limit]


class UnipolMoveCoordinator(DataUpdateCoordinator[UnipolMoveData]):
    config_entry: UnipolMoveConfigEntry

    def __init__(self, hass: HomeAssistant, entry: UnipolMoveConfigEntry, api: UnipolMoveApi) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=UPDATE_INTERVAL
        )
        self.api = api
        # Ultimi dati scaricati, salvati su disco: servono quando il portale è giù
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self._raw_invoices: list[dict] | None = None
        # Movimenti e fatture già annunciati con un evento (None = mai inizializzato)
        self._seen_movements: set[str] | None = None
        self._seen_invoices: set[str] | None = None

    async def _async_update_data(self) -> UnipolMoveData:
        try:
            raw, first = await self.api.fetch_movements()
        except UnipolMoveAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except UnipolMoveApiError as err:
            return await self._stale_or_fail(err)

        # Le fatture sono un "di più": se non rispondono si tengono le ultime note
        invoices = await self._fetch_invoices()

        updated = dt_util.utcnow()
        data = self._build(raw, first, invoices, updated, stale=False)
        await self._announce_new(data)
        await self._store.async_save(
            {
                "raw": raw,
                "first": first,
                "invoices": invoices,
                "updated": updated.isoformat(),
                "visti_movimenti": sorted(self._seen_movements or []),
                "visti_fatture": sorted(self._seen_invoices or []),
            }
        )
        return data

    # ------------------------------------------------------------ eventi
    async def _announce_new(self, data: UnipolMoveData) -> None:
        """Lancia un evento per ogni movimento e ogni fattura mai visti prima.

        Al primo avvio non annuncia niente: segna come già visti i dati presenti,
        così le automazioni non ricevono in un colpo tutto lo storico.
        """
        if self._seen_movements is None:
            cached = await self._store.async_load() or {}
            if "visti_movimenti" in cached:
                self._seen_movements = set(cached["visti_movimenti"])
                self._seen_invoices = set(cached.get("visti_fatture") or [])
            else:
                self._seen_movements = {m["chiave"] for m in data.movements}
                self._seen_invoices = {i["numero"] for i in data.official}
                _LOGGER.debug("Primo avvio: %s movimenti segnati come già visti", len(self._seen_movements))
                return
        for mov in sorted(data.movements, key=lambda m: m["data"] or datetime.min):
            if mov["chiave"] not in self._seen_movements:
                self.fire_movement(mov)
                self._seen_movements.add(mov["chiave"])
        for inv in data.invoices():
            if not inv.get("data") or inv["numero"] in self._seen_invoices or inv["costi_fissi"] is None:
                continue
            # Il portale collega i pedaggi alla fattura a volte qualche giorno dopo: finché non sono
            # collegati, la fattura sembrerebbe tutta canone. Si aspetta (al massimo 10 giorni,
            # poi è una fattura di solo canone).
            if not inv["movimenti"] and (data.today - inv["data"]).days < 10:
                continue
            self.fire_invoice(inv)
            self._seen_invoices.add(inv["numero"])

    def fire_movement(self, mov: dict) -> None:
        self.hass.bus.async_fire(EVENT_MOVEMENT, movement_event(mov, self.api.contract_id))

    def fire_invoice(self, inv: dict) -> None:
        self.hass.bus.async_fire(EVENT_INVOICE, invoice_event(inv, self.api.contract_id))

    async def _fetch_invoices(self) -> list[dict]:
        try:
            return await self.api.fetch_invoices()
        except UnipolMoveApiError as err:  # anche un errore di sessione: i movimenti sono appena arrivati
            _LOGGER.warning("Elenco fatture non disponibile (%s): uso l'ultimo scaricato", err)
        if self.data is not None and self.data.official:
            return self._raw_invoices or []
        cached = await self._store.async_load()
        return (cached or {}).get("invoices") or []

    async def _stale_or_fail(self, err: UnipolMoveApiError) -> UnipolMoveData:
        """Portale non disponibile: tiene gli ultimi dati invece di rendere tutto 'non disponibile'."""
        if self.data is not None:
            _LOGGER.warning("Unipol Move non risponde (%s): restano i dati del %s", err, self.data.updated)
            self.data.stale = True
            self.data.today = dt_util.now().date()
            return self.data
        cached = await self._store.async_load()
        if cached and isinstance(cached.get("raw"), list):
            updated = dt_util.parse_datetime(cached.get("updated") or "") or dt_util.utcnow()
            _LOGGER.warning("Unipol Move non risponde (%s): uso i dati salvati del %s", err, updated)
            return self._build(cached["raw"], cached.get("first") or {}, cached.get("invoices") or [], updated, stale=True)
        raise UpdateFailed(str(err)) from err

    def _build(
        self, raw: list[dict], first: dict, invoices: list[dict], updated: datetime, stale: bool
    ) -> UnipolMoveData:
        self._raw_invoices = invoices
        movements = [normalize_movement(m) for m in raw]
        movements.sort(key=lambda m: m["data"] or datetime.min, reverse=True)

        # "dispositivi" è un elenco di codici (solo quelli con movimenti nel periodo)
        devices = first.get("dispositivi") if isinstance(first.get("dispositivi"), list) else []
        codes = {str(d) for d in devices if isinstance(d, (str, int))}
        codes |= {str(m["dispositivo"]) for m in movements if m.get("dispositivo")}
        return UnipolMoveData(
            movements=movements,
            to_be_charged=[m for m in movements if m["da_addebitare"]],
            devices=sorted(codes),
            extra_plates=parse_plates(self.config_entry.options.get(CONF_PLATES, "")),
            raw_sample={k: v for k, v in first.items() if k != "listaMovimenti"}
            | {"listaMovimenti": raw[:3], "movimenti_totali": len(raw)},
            today=dt_util.now().date(),
            updated=updated,
            stale=stale,
            official=[normalize_invoice(i) for i in invoices if i.get("invoiceNumber")],
        )


MESI = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio",
        "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"]


def movement_event(mov: dict, contract: str) -> dict[str, Any]:
    when = mov.get("data")
    return {
        "id": mov["chiave"],
        "contratto": contract,
        "data": when.strftime("%Y-%m-%d") if when else None,
        "ora": when.strftime("%H:%M") if when else None,
        "importo": mov["importo"],
        "targa": mov.get("targa"),
        "dispositivo": mov.get("dispositivo"),
        "tratta": mov.get("tratta"),
        "da": mov.get("da"),
        "a": mov.get("a"),
        "tipo": mov.get("tipo"),
        "categoria": mov.get("categoria"),
        "fattura": mov.get("fattura"),
        "da_addebitare": mov.get("da_addebitare"),
        "descrizione": f"UnipolMove · {mov.get('tratta') or 'movimento'}",
    }


def invoice_event(inv: dict, contract: str) -> dict[str, Any]:
    comp = inv.get("competenza") or ""
    periodo = f"{MESI[int(comp[5:7]) - 1]} {comp[:4]}" if len(comp) == 7 else ""
    return {
        "numero": inv["numero"],
        "contratto": contract,
        "periodo": periodo,
        "competenza": comp,
        "data": inv["data"].isoformat() if inv.get("data") else None,
        "totale": inv.get("totale") if inv.get("totale") is not None else inv.get("importo"),
        "pedaggi": inv.get("pedaggi"),
        "parcheggi": inv.get("parcheggi"),
        "costi_fissi": inv.get("costi_fissi"),
        "stato": inv.get("stato"),
        "targhe": inv.get("targhe") or [],
    }


def _movs_info(movs: list[dict]) -> dict[str, Any]:
    dates = [m["data"] for m in movs if m.get("data")]
    return {
        "transiti": sum(1 for m in movs if m.get("da") or m.get("a")),
        "soste": sum(1 for m in movs if is_parking(m)),
        "movimenti": len(movs),
        "dal": min(dates).date() if dates else None,
        "al": max(dates).date() if dates else None,
        "targhe": sorted({m["targa"] for m in movs if m.get("targa")}),
    }


def parse_plates(text: str) -> list[str]:
    """'ab123cd, EF 456 GH' -> ['AB123CD', 'EF456GH']"""
    return [p for p in (re.sub(r"\s", "", x).upper() for x in re.split(r"[,;]", text or "")) if p]
