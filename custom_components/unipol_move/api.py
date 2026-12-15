"""Client asincrono (non ufficiale) per l'area clienti Unipol Move.

Il flusso di login e gli endpoint sono quelli usati dal sito www.unipolmove.it,
documentati nel progetto open source nanomad/unipolmove-python (licenza MIT).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import uuid
from datetime import date, datetime
from typing import Any
from urllib.parse import quote

import aiohttp
from yarl import URL

from .const import (
    ALL_PAYMENT_STATES,
    BASE_URL,
    ENV_URL,
    INVOICES_URL,
    INVOICE_PDF_URL,
    MAX_INVOICE_PDF_BYTES,
    LOGIN_PAGE,
    LOGIN_URL,
    MAX_PAGES,
    MOVEMENTS_REFERER,
    MOVEMENTS_URL,
    PAGE_SIZE,
    REPORT_URL,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)
_TIMEOUT = aiohttp.ClientTimeout(total=45)


class UnipolMoveApiError(Exception):
    """Errore generico di comunicazione con il portale."""


class UnipolMoveAuthError(UnipolMoveApiError):
    """Credenziali rifiutate o sessione non valida."""


class UnipolMoveServerError(UnipolMoveApiError):
    """Errore 5xx del portale: spesso momentaneo o legato a una sessione appena aperta."""


# ---------------------------------------------------------------------------
#  Funzioni di supporto per i dati dei movimenti
# ---------------------------------------------------------------------------
def to_number(value: Any) -> float | None:
    """Converte '1.234,56', '12,30 €', 12.3 in float."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = re.sub(r"[^\d,.\-]", "", str(value))
    if not text:
        return None
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def parse_datetime(value: Any) -> datetime | None:
    """Accetta ISO (con o senza Z), 'dd/mm/yyyy[ HH:MM[:SS]]' o epoch in ms."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000 if value > 1e11 else value)
    text = str(value).strip()
    if text.isdigit() and len(text) >= 12:
        return datetime.fromtimestamp(int(text) / 1000)
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.replace(tzinfo=None) if dt.tzinfo else dt
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


# Nomi di campo possibili, in ordine di preferenza
_AMOUNT_KEYS = ("saldo", "importoAddebitato", "importo", "importoPedaggio", "totaleNonScontato", "totale")
_DATE_KEYS = ("dataUscita", "dataIngresso", "dataTransito", "dataMovimento", "data")


def _first(mov: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if mov.get(key) not in (None, ""):
            return mov[key]
    return None


def _date_time(day: Any, hour: Any) -> datetime | None:
    """Unisce 'AAAA-MM-GG' e 'HH:MM' (ora locale, come mostrato dal sito)."""
    d = parse_datetime(day)
    if d and hour and re.match(r"^\d{1,2}:\d{2}", str(hour)):
        h, m = str(hour).split(":")[:2]
        d = d.replace(hour=int(h), minute=int(m[:2]))
    return d


# Tipologie dei movimenti usate dal portale (endpoint movimenti v7)
_KIND_CATEGORIES = {
    "PA": "pedaggio",
    "PARKINGS": "parcheggio",
    "PRENOTAZIONE_PARCHEGGI": "parcheggio",
    "AREA_C": "area_c",
    "FERRY": "traghetto",
}
_KIND_LABELS = {
    "PA": "Pedaggio autostradale",
    "PARKINGS": "Parcheggio",
    "PRENOTAZIONE_PARCHEGGI": "Prenotazione parcheggio",
    "AREA_C": "Area C",
    "FERRY": "Traghetto",
}


def normalize_movement(mov: dict, to_be_charged: bool = False) -> dict[str, Any]:
    """Riduce un movimento grezzo ai campi utili ai sensori e alla card."""
    when = _date_time(mov.get("dataUscita"), mov.get("oraUscita")) or parse_datetime(_first(mov, _DATE_KEYS))
    entry = _date_time(mov.get("dataIngresso"), mov.get("oraIngresso"))
    amount = to_number(_first(mov, _AMOUNT_KEYS))
    start = mov.get("inizioTratta") or mov.get("caselloIngresso") or mov.get("ingresso")
    end = mov.get("fineTratta") or mov.get("caselloUscita") or mov.get("uscita")
    description = mov.get("descrizioneMovimento") or mov.get("descrizione") or mov.get("causale")
    # Parcheggi e Area C hanno la struttura al posto della tratta, i traghetti la rotta
    place = mov.get("nomeStruttura") or mov.get("nomeRotta")
    kind = mov.get("tipologia") or mov.get("tipo")
    state = mov.get("statoSaldo") or mov.get("statoPagamento") or mov.get("stato")
    plate = mov.get("targa") or mov.get("targaVeicolo")
    return {
        "data": when,
        "ingresso": entry,
        "importo": round(amount, 2) if amount is not None else None,
        "da": start,
        "a": end,
        "tratta": " → ".join(str(x) for x in (start, end) if x) or place or description or _KIND_LABELS.get(kind),
        "struttura": place,
        "descrizione": description or _KIND_LABELS.get(kind),
        "tipo": kind,
        "categoria": _KIND_CATEGORIES.get(str(kind or "").upper(), "altro"),
        "targa": str(plate).upper().replace(" ", "") if plate else None,
        "dispositivo": mov.get("dispositivo") or mov.get("codiceDispositivo"),
        "stato": state,
        "fattura": mov.get("numeroFattura"),
        "da_addebitare": to_be_charged or "DA ADDEBITARE" in str(state or "").upper(),
        "chiave": movement_key(mov),
        "_raw": mov,
    }


def movement_key(mov: dict) -> str:
    """Identificativo stabile di un movimento (non cambia quando passa da 'da addebitare' ad 'addebitato')."""
    parts = [str(mov.get(k) or "") for k in (
        "dataIngresso", "oraIngresso", "dataUscita", "oraUscita", "inizioTratta", "fineTratta",
        "saldo", "dispositivo", "targa", "timestampOraUscita",
    )]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def flatten_invoices(data: Any) -> list[dict]:
    """listaFatture -> fattureFNCAnnoList -> fattureFNCMese.invoices, appiattito."""
    out: list[dict] = []
    for year in (data or {}).get("listaFatture") or []:
        for month in year.get("fattureFNCAnnoList") or []:
            for inv in ((month.get("fattureFNCMese") or {}).get("invoices")) or []:
                if isinstance(inv, dict):
                    out.append(inv)
    return out


def normalize_invoice(inv: dict) -> dict[str, Any]:
    issued = parse_datetime(inv.get("invoiceDate"))
    comp = str(inv.get("meseCompetenzaFattura") or "")
    if not re.match(r"^\d{4}-\d{2}$", comp):
        comp = f"{issued.year}-{issued.month:02d}" if issued else ""
    amount = to_number(inv.get("invoiceAmount")) or 0.0
    kind = str(inv.get("tipologia") or "FATTURA").upper()
    if "NOTA" in kind and amount > 0:
        amount = -amount  # nota di credito
    return {
        "numero": str(inv.get("invoiceNumber") or ""),
        "totale": round(amount, 2),
        "data": issued.date() if issued else None,
        "competenza": comp,
        "stato": inv.get("paymentStatus"),
        "tipologia": kind,
        "id_documento": inv.get("idDocumento"),
        "rimborso": to_number(inv.get("refundAmount")) or 0.0,
    }


def extract_pdf(body: bytes) -> bytes:
    """Il PDF può arrivare grezzo, in base64 o dentro un JSON."""
    if body[:5] == b"%PDF-":
        return body
    texts: list[str] = []
    try:
        data = json.loads(body)
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, str) and len(cur) > 100:
                texts.append(cur)
    except ValueError:
        texts.append(body.decode("ascii", "ignore"))
    for text in texts:
        text = text.strip().strip('"')
        if text.startswith("data:"):
            text = text.split(",", 1)[-1]
        try:
            raw = base64.b64decode(text + "=" * (-len(text) % 4))
        except ValueError:
            continue
        if raw[:5] == b"%PDF-":
            return raw
    raise UnipolMoveApiError("il portale non ha restituito un PDF")


class UnipolMoveApi:
    """Accesso all'area clienti tramite i cookie di sessione del sito."""

    def __init__(self, session: aiohttp.ClientSession, email: str, password: str, contract_id: str) -> None:
        self._session = session
        self._email = email
        self._password = password
        self.contract_id = contract_id.strip().upper()
        self._session_id = str(uuid.uuid4())
        self._env: dict[str, Any] | None = None
        self._logged_in = False

    # ------------------------------------------------------------------ util
    def _base_headers(self) -> dict[str, str]:
        return {
            "Accept-Language": "it-IT,it;q=0.9,en;q=0.5",
            "X-UNIPOL-REQUESTID": str(uuid.uuid4()),
            "X-UNIPOL-SEQUENCEID": "0",
            "X-UNIPOL-SESSIONID": self._session_id,
            "User-Agent": USER_AGENT,
        }

    def _has_session_cookie(self) -> bool:
        return any(c.key == "MRHSession" for c in self._session.cookie_jar)

    async def _load_env(self) -> dict[str, Any]:
        """Legge la configurazione pubblica del sito (chiavi del gateway API)."""
        if self._env is not None:
            return self._env
        try:
            async with self._session.get(ENV_URL, headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT) as resp:
                resp.raise_for_status()
                env = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise UnipolMoveApiError(f"configurazione del sito non leggibile: {err}") from err
        try:
            headers = env["apiConnect"]["headers_ut_prv_mobility_service"]
            headers["x-ibm-client-id"], headers["x-ibm-client-secret"]
        except (KeyError, TypeError) as err:
            raise UnipolMoveApiError("il sito ha cambiato la struttura di environment.json") from err
        self._env = env
        return env

    async def _api_headers(self) -> dict[str, str]:
        env = await self._load_env()
        keys = env["apiConnect"]["headers_ut_prv_mobility_service"]
        return self._base_headers() | {
            "Accept": "application/json",
            "X-UNIPOL-CANALE": "WEB",
            "x-ibm-client-id": keys["x-ibm-client-id"],
            "x-ibm-client-secret": keys["x-ibm-client-secret"],
            "Referer": MOVEMENTS_REFERER,
        }

    # ----------------------------------------------------------------- login
    async def login(self) -> None:
        """Login con email e password: il sito risponde con i cookie MRHSession."""
        self._session.cookie_jar.clear()
        self._logged_in = False
        headers = self._base_headers() | {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": BASE_URL,
            "Referer": LOGIN_PAGE,
        }
        try:
            async with self._session.post(
                LOGIN_URL,
                data={"username": self._email, "password": self._password},
                headers=headers,
                timeout=_TIMEOUT,
            ) as resp:
                body = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UnipolMoveApiError(f"login non raggiungibile: {err}") from err

        if status in (401, 403):
            raise UnipolMoveAuthError(f"login rifiutato (HTTP {status})")
        if status >= 500:
            raise UnipolMoveApiError(f"login: errore del server (HTTP {status})")
        if not self._has_session_cookie():
            _LOGGER.debug("Risposta login senza MRHSession (HTTP %s): %s", status, body[:300])
            raise UnipolMoveAuthError("login rifiutato: nessuna sessione ricevuta")
        # Il cookie isLogged viene impostato dal frontend: lo replichiamo
        self._session.cookie_jar.update_cookies({"isLogged": "true"}, URL(BASE_URL))
        self._logged_in = True
        _LOGGER.debug("Login Unipol Move riuscito")

    # ------------------------------------------------------------- movimenti
    async def _get_movements_page(self, offset: int, limit: int, interval: str, states: str) -> dict[str, Any]:
        url = MOVEMENTS_URL.format(contract=self.contract_id)
        params = {
            "offset": offset,
            "limite": limit,
            "intervallo": interval,
            "ordinaPer": "date-D",
            "statoPagamento": states,
        }
        try:
            async with self._session.get(url, params=params, headers=await self._api_headers(), timeout=_TIMEOUT) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    raise UnipolMoveAuthError(f"sessione scaduta (HTTP {resp.status})")
                if resp.status == 404:
                    raise UnipolMoveApiError(f"contratto {self.contract_id} non trovato (HTTP 404)")
                if resp.status >= 500:
                    raise UnipolMoveServerError(f"movimenti: HTTP {resp.status} {text[:200]}")
                if resp.status >= 400 and re.search(r"50[0-4]|Service Unavailable|Gateway", text):
                    # Il gateway incapsula i guasti del backend in un 400 ("dettaglio": "503 ...")
                    raise UnipolMoveServerError(f"movimenti: HTTP {resp.status} {text[:200]}")
                if resp.status >= 400:
                    raise UnipolMoveApiError(f"movimenti: HTTP {resp.status} {text[:200]}")
                ctype = resp.headers.get("Content-Type", "")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UnipolMoveApiError(f"movimenti non raggiungibili: {err}") from err
        if "json" not in ctype and text.lstrip().startswith("<"):
            # Il gateway rimanda alla pagina di login quando la sessione è scaduta
            raise UnipolMoveAuthError("sessione scaduta (risposta HTML)")
        try:
            return json.loads(text) if text else {}
        except ValueError as err:
            raise UnipolMoveApiError("risposta movimenti non valida") from err

    async def _report_headers(self) -> dict[str, str]:
        env = await self._load_env()
        try:
            keys = env["apiConnect"]["headers_us"]
            cid, secret = keys["x-ibm-client-id"], keys["x-ibm-client-secret"]
        except (KeyError, TypeError) as err:
            raise UnipolMoveApiError("chiavi per la stampa non trovate in environment.json") from err
        return self._base_headers() | {
            "Accept": "application/pdf, application/json, */*",
            "Content-Type": "application/json",
            "X-UNIPOL-CANALE": "WEB",
            "x-ibm-client-id": cid,
            "x-ibm-client-secret": secret,
            "Origin": BASE_URL,
            "Referer": MOVEMENTS_REFERER,
        }

    async def _post_report(self, payload: dict) -> bytes:
        url = REPORT_URL.format(contract=self.contract_id)
        try:
            async with self._session.post(
                url, json=payload, headers=await self._report_headers(), timeout=aiohttp.ClientTimeout(total=90)
            ) as resp:
                body = await resp.read()
                if resp.status in (401, 403):
                    raise UnipolMoveAuthError(f"sessione scaduta (HTTP {resp.status})")
                if resp.status >= 500:
                    raise UnipolMoveServerError(f"rendiconto: HTTP {resp.status} {body[:200]!r}")
                if resp.status >= 400:
                    raise UnipolMoveApiError(f"rendiconto: HTTP {resp.status} {body[:200]!r}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UnipolMoveApiError(f"rendiconto non raggiungibile: {err}") from err
        if body.lstrip()[:1] == b"<":
            raise UnipolMoveAuthError("sessione scaduta (risposta HTML)")
        return extract_pdf(body)

    async def _get_invoices(self) -> dict[str, Any]:
        url = INVOICES_URL.format(contract=self.contract_id)
        headers = await self._report_headers()
        headers["Accept"] = "application/json"
        headers.pop("Content-Type", None)
        try:
            async with self._session.get(url, params={"limite": 900}, headers=headers, timeout=_TIMEOUT) as resp:
                text = await resp.text()
                if resp.status in (401, 403):
                    raise UnipolMoveAuthError(f"sessione scaduta (HTTP {resp.status})")
                if resp.status >= 500 or (resp.status >= 400 and re.search(r"50[0-4]|Service Unavailable|Gateway", text)):
                    raise UnipolMoveServerError(f"fatture: HTTP {resp.status} {text[:200]}")
                if resp.status >= 400:
                    raise UnipolMoveApiError(f"fatture: HTTP {resp.status} {text[:200]}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise UnipolMoveApiError(f"fatture non raggiungibili: {err}") from err
        if text.lstrip().startswith("<"):
            raise UnipolMoveAuthError("sessione scaduta (risposta HTML)")
        try:
            return json.loads(text) if text else {}
        except ValueError as err:
            raise UnipolMoveApiError("risposta fatture non valida") from err

    async def fetch_invoices(self) -> list[dict]:
        """Elenco ufficiale delle fatture (ultimi 3 anni), appiattito."""
        return flatten_invoices(await self._with_relogin(self._get_invoices))

    async def get_invoice_pdf(self, document_id: str) -> bytes:
        """Scarica il documento originale, distinto dal rendiconto dei transiti."""
        if not isinstance(document_id, str) or document_id.strip() in ("", ".", ".."):
            raise UnipolMoveApiError("Identificativo documento non valido")
        url = INVOICE_PDF_URL.format(
            contract=quote(self.contract_id, safe=""), document=quote(document_id, safe="")
        )

        async def _run() -> bytes:
            headers = await self._report_headers()
            headers.pop("Content-Type", None)
            headers["Accept"] = "*/*"
            try:
                async with self._session.get(
                    url, headers=headers, timeout=_TIMEOUT, allow_redirects=False
                ) as resp:
                    if resp.status in (401, 403):
                        raise UnipolMoveAuthError("sessione scaduta")
                    if resp.status >= 500:
                        raise UnipolMoveServerError(f"fattura: HTTP {resp.status}")
                    if resp.status != 200:
                        raise UnipolMoveApiError(f"fattura: HTTP {resp.status}")
                    body = bytearray()
                    async for chunk in resp.content.iter_chunked(64 * 1024):
                        if len(body) + len(chunk) > MAX_INVOICE_PDF_BYTES:
                            raise UnipolMoveApiError("Fattura troppo grande")
                        body.extend(chunk)
            except (aiohttp.ClientError, TimeoutError) as err:
                raise UnipolMoveApiError("Download fattura non riuscito") from err
            if body.lstrip().startswith(b"<"):
                raise UnipolMoveAuthError("sessione scaduta (risposta HTML)")
            return extract_pdf(bytes(body))

        return await self._with_relogin(_run)

    async def get_report_pdf(self, raw_movements: list[dict], holder: str) -> bytes:
        """PDF del sito ("stampa movimenti") per i movimenti indicati."""
        payload = {
            "intestatario": holder or self.contract_id,
            "listaMovimenti": [m | {"checked": True, "id": str(i)} for i, m in enumerate(raw_movements)],
        }
        return await self._with_relogin(lambda: self._post_report(payload))

    async def _with_relogin(self, coro_factory):
        if not self._logged_in:
            await self.login()
        try:
            return await coro_factory()
        except UnipolMoveAuthError:
            _LOGGER.debug("Sessione scaduta, nuovo login")
        except UnipolMoveServerError as err:
            _LOGGER.debug("Errore del portale (%s): nuovo login e nuovo tentativo", err)
            await asyncio.sleep(5)
        await self.login()
        return await coro_factory()

    async def fetch_movements(
        self, interval: str = "ULTIMO_ANNO", states: str = ALL_PAYMENT_STATES
    ) -> tuple[list[dict], dict[str, Any]]:
        """Tutti i movimenti dell'intervallo, con paginazione. Ritorna (movimenti, prima risposta grezza)."""

        async def _run():
            movements: list[dict] = []
            seen: set[str] = set()
            first: dict[str, Any] = {}
            # Con la v7 "offset" è il numero di pagina (1, 2, ...), non la posizione del movimento
            for number in range(1, MAX_PAGES + 1):
                page = await self._get_movements_page(number, PAGE_SIZE, interval, states)
                if not first:
                    first = page if isinstance(page, dict) else {}
                batch = page.get("listaMovimenti") if isinstance(page, dict) else None
                if not batch:
                    break
                added = 0
                for mov in batch:
                    sign = json.dumps(mov, sort_keys=True, default=str) if isinstance(mov, dict) else None
                    if sign and sign not in seen:
                        seen.add(sign)
                        movements.append(mov)
                        added += 1
                if len(batch) < PAGE_SIZE or not added:
                    break
            return movements, first

        return await self._with_relogin(_run)

    async def validate(self) -> None:
        """Usato dal config flow: login + una pagina di movimenti."""
        await self.login()
        self._logged_in = True
        await self._with_relogin(lambda: self._get_movements_page(1, 1, "ULTIMO_ANNO", ALL_PAYMENT_STATES))


def movement_date(mov: dict) -> date | None:
    return mov["data"].date() if mov.get("data") else None
