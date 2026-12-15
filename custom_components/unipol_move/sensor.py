"""Sensori Unipol Move."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CARD_MOVEMENTS, DOMAIN
from .coordinator import UnipolMoveConfigEntry, UnipolMoveCoordinator, UnipolMoveData, _sum, is_parking

EUR = "EUR"


def _iso(value) -> str | None:
    return value.isoformat() if value else None


def _aware(value):
    return dt_util.as_utc(value.replace(tzinfo=dt_util.get_default_time_zone())) if value else None


def _mov_attrs(m: dict | None) -> dict[str, Any]:
    if not m:
        return {}
    return {
        "data": _iso(m["data"]),
        "ingresso": _iso(m["ingresso"]),
        "tratta": m["tratta"],
        "categoria": m.get("categoria"),
        "da": m["da"],
        "a": m["a"],
        "importo": m["importo"],
        "targa": m["targa"],
        "dispositivo": m["dispositivo"],
        "stato": m["stato"],
        "fattura": m["fattura"],
        "da_addebitare": m["da_addebitare"],
    }


def _card_list(movs: list[dict]) -> list[dict]:
    return [
        {
            "data": _iso(m["data"]),
            "tratta": m["tratta"],
            "categoria": m.get("categoria"),
            "importo": m["importo"],
            "targa": m["targa"],
            "fattura": m["fattura"],
            "da_addebitare": m["da_addebitare"],
        }
        for m in movs[:CARD_MOVEMENTS]
    ]


MESI = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio",
        "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"]


def _inv_period(inv: dict) -> str:
    comp = inv.get("competenza") or ""
    if len(comp) == 7:
        y, m = comp.split("-")
        return f"{MESI[int(m) - 1]} {y}"
    return ""


def _inv_attrs(inv: dict | None) -> dict[str, Any]:
    if not inv:
        return {}
    return {
        "numero": inv["numero"],
        "periodo": _inv_period(inv),
        "anno": inv["competenza"][:4] or None,
        "data": _iso(inv.get("data")),
        "stato": inv.get("stato"),
        "tipologia": inv.get("tipologia"),
        "pdf_disponibile": bool(inv.get("id_documento")),
        "importo": inv["importo"],
        "pedaggi": inv["pedaggi"],
        "parcheggi": inv["parcheggi"],
        "costi_fissi": inv["costi_fissi"],
        "transiti": inv["transiti"],
        "soste": inv["soste"],
        "movimenti": inv["movimenti"],
        "dal": _iso(inv["dal"]),
        "al": _iso(inv["al"]),
        "targhe": inv["targhe"],
    }


def _year_sum(d: UnipolMoveData, key: str) -> float:
    return round(sum(i[key] or 0 for i in d.invoices_in_year(d.today.year)), 2)


def _period_attrs(movs: list[dict]) -> dict[str, Any]:
    tolls = [m for m in movs if m.get("da") or m.get("a")]
    parking = [m for m in movs if is_parking(m)]
    return {"movimenti": len(movs), "transiti": len(tolls), "soste": len(parking), "parcheggi": _sum(parking)}


def _parking_attrs(movs: list[dict]) -> dict[str, Any]:
    parking = [m for m in movs if is_parking(m)]
    return {
        "soste": len(parking),
        "elenco": [
            {"data": _iso(m["data"]), "struttura": m["tratta"], "importo": m["importo"], "targa": m["targa"],
             "da_addebitare": m["da_addebitare"]}
            for m in parking
        ],
    }


@dataclass(frozen=True, kw_only=True)
class UnipolMoveSensorDescription(SensorEntityDescription):
    value_fn: Callable[[UnipolMoveData], Any]
    attrs_fn: Callable[[UnipolMoveData], dict[str, Any]] = lambda d: {}
    placeholders: dict[str, str] | None = None
    # Totali che si azzerano a inizio mese/anno: servono last_reset per le statistiche
    reset: str | None = None


def _money(key: str, icon: str, value_fn, attrs_fn=lambda d: {}, reset: str | None = None, **kw) -> UnipolMoveSensorDescription:
    # I sensori per targa condividono due chiavi di traduzione con segnaposto {targa}
    tkey = key if not key.startswith("targa_") else ("targa_mese" if key.endswith("_mese") else "targa_anno")
    return UnipolMoveSensorDescription(
        key=key,
        translation_key=tkey,
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement=EUR,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL if reset else None,
        reset=reset,
        icon=icon,
        value_fn=value_fn,
        attrs_fn=attrs_fn,
        **kw,
    )


SENSORS: tuple[UnipolMoveSensorDescription, ...] = (
    _money(
        "ultimo_transito", "mdi:highway",
        lambda d: d.last_toll["importo"] if d.last_toll else None,
        lambda d: _mov_attrs(d.last_toll),
    ),
    UnipolMoveSensorDescription(
        key="data_ultimo_transito", translation_key="data_ultimo_transito",
        device_class=SensorDeviceClass.TIMESTAMP, icon="mdi:clock-outline",
        value_fn=lambda d: _aware(d.last_toll["data"]) if d.last_toll else None,
        attrs_fn=lambda d: {"tratta": d.last_toll["tratta"]} if d.last_toll else {},
    ),
    _money(
        "spesa_mese", "mdi:calendar-month", lambda d: d.total_current_month,
        lambda d: _period_attrs(d.current_month), reset="mese",
    ),
    _money(
        "spesa_mese_precedente", "mdi:calendar-arrow-left", lambda d: d.total_previous_month,
        lambda d: _period_attrs(d.previous_month),
    ),
    _money(
        "spesa_anno", "mdi:calendar", lambda d: d.total_current_year,
        lambda d: _period_attrs(d.current_year), reset="anno",
    ),
    _money(
        "spesa_12_mesi", "mdi:chart-bar", lambda d: d.total_12_months,
        lambda d: _period_attrs(d.movements) | {"mesi": d.monthly_totals(), "tratte_frequenti": d.top_routes()},
    ),
    _money(
        "da_addebitare", "mdi:cash-clock", lambda d: d.total_to_be_charged,
        lambda d: {"movimenti": len(d.to_be_charged)},
    ),
    _money(
        "parcheggi_mese", "mdi:parking",
        lambda d: _sum([m for m in d.current_month if is_parking(m)]),
        lambda d: _parking_attrs(d.current_month), reset="mese",
    ),
    UnipolMoveSensorDescription(
        key="transiti_mese", translation_key="transiti_mese",
        native_unit_of_measurement="transiti", state_class=SensorStateClass.TOTAL, reset="mese", icon="mdi:counter",
        value_fn=lambda d: _period_attrs(d.current_month)["transiti"],
    ),
    UnipolMoveSensorDescription(
        key="storico_movimenti", translation_key="storico_movimenti",
        native_unit_of_measurement="movimenti", icon="mdi:format-list-bulleted",
        value_fn=lambda d: len(d.movements),
        attrs_fn=lambda d: {
            "lista": _card_list(d.movements),
            "mesi": d.monthly_totals(),
            "aggiornato_al": _iso(d.updated),
            "dati_non_aggiornati": d.stale,
        },
    ),
    _money(
        "ultima_fattura", "mdi:file-document-outline",
        lambda d: d.invoices()[0]["importo"] if d.invoices() else None,
        lambda d: _inv_attrs(d.invoices()[0] if d.invoices() else None),
    ),
    _money(
        "fatturato_anno", "mdi:file-document-multiple-outline",
        lambda d: _year_sum(d, "importo"),
        lambda d: {
            "fatture": len(d.invoices_in_year(d.today.year)),
            "pedaggi": _year_sum(d, "pedaggi"),
            "parcheggi": _year_sum(d, "parcheggi"),
            "costi_fissi": _year_sum(d, "costi_fissi"),
        },
    ),
    _money(
        "costi_fissi_anno", "mdi:cash-lock",
        lambda d: _year_sum(d, "costi_fissi"),
        lambda d: {
            "ultima_fattura": d.invoices()[0]["costi_fissi"] if d.invoices() else None,
            "mesi": {_inv_period(i): i["costi_fissi"] for i in reversed(d.invoices_in_year(d.today.year))
                     if i["costi_fissi"] is not None},
        },
    ),
    UnipolMoveSensorDescription(
        key="storico_fatture", translation_key="storico_fatture",
        native_unit_of_measurement="fatture", icon="mdi:file-document-multiple",
        value_fn=lambda d: len(d.invoices()),
        attrs_fn=lambda d: {
            "fatture": [_inv_attrs(i) for i in d.invoices()],
            "da_addebitare": {
                "importo": d.total_to_be_charged,
                "parcheggi": _sum([m for m in d.to_be_charged if is_parking(m)]),
                "transiti": len(d.to_be_charged),
                "dal": _iso(min((m["data"] for m in d.to_be_charged if m["data"]), default=None)),
                "al": _iso(max((m["data"] for m in d.to_be_charged if m["data"]), default=None)),
            },
        },
    ),
    UnipolMoveSensorDescription(
        key="dispositivi", translation_key="dispositivi",
        native_unit_of_measurement="dispositivi", icon="mdi:car-connected",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: len(d.devices),
        attrs_fn=lambda d: {"codici": d.devices, "targhe": d.plates},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: UnipolMoveConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [UnipolMoveSensor(coordinator, entry, desc) for desc in SENSORS]
    # Un paio di sensori per ogni targa vista nei movimenti (utile con più auto sullo stesso contratto)
    created = set(coordinator.data.plates)
    for plate in created:
        entities += [UnipolMoveSensor(coordinator, entry, desc) for desc in _plate_sensors(plate)]
    async_add_entities(entities)

    @callback
    def _new_plates() -> None:
        # Una targa mai vista (es. un'auto che torna in autostrada): ricarica per creare i suoi sensori
        if coordinator.data and set(coordinator.data.plates) - created:
            hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(coordinator.async_add_listener(_new_plates))


def _plate_sensors(plate: str) -> tuple[UnipolMoveSensorDescription, ...]:
    slug = plate.lower()
    return (
        _money(
            f"targa_{slug}_mese", "mdi:car", lambda d: d.plate_total(plate, "mese"),
            lambda d: {"targa": plate} | _period_attrs(d.for_plate(plate, "mese")), reset="mese",
            placeholders={"targa": plate},
        ),
        _money(
            f"targa_{slug}_anno", "mdi:car", lambda d: d.plate_total(plate, "anno"),
            lambda d: {"targa": plate} | _period_attrs(d.for_plate(plate, "anno")), reset="anno",
            placeholders={"targa": plate},
        ),
    )


class UnipolMoveSensor(CoordinatorEntity[UnipolMoveCoordinator], SensorEntity):
    _attr_has_entity_name = True
    # Elenchi lunghi: servono alla card, non allo storico del database
    _unrecorded_attributes = frozenset({"lista", "mesi", "tratte_frequenti", "codici", "fatture"})
    entity_description: UnipolMoveSensorDescription

    def __init__(
        self,
        coordinator: UnipolMoveCoordinator,
        entry: UnipolMoveConfigEntry,
        description: UnipolMoveSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        if description.placeholders:
            self._attr_translation_placeholders = description.placeholders
        self._attr_unique_id = f"{entry.unique_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id)},
            name="Unipol Move",
            manufacturer="UnipolMove",
            model=f"Contratto {entry.unique_id}",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.unipolmove.it/app/post-vendita/homepage/movements",
        )

    @property
    def native_value(self) -> Any:
        try:
            return self.entity_description.value_fn(self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError):
            return None

    @property
    def last_reset(self) -> datetime | None:
        if not self.entity_description.reset:
            return None
        now = dt_util.now()
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start.replace(month=1) if self.entity_description.reset == "anno" else start

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        try:
            return self.entity_description.attrs_fn(self.coordinator.data)
        except (KeyError, TypeError, ValueError, AttributeError):
            return {}
