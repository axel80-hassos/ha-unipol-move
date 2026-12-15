"""Costanti per l'integrazione Unipol Move."""

from datetime import timedelta

DOMAIN = "unipol_move"

CONF_CONTRACT_ID = "contract_id"
CONF_PLATES = "targhe"
CONF_HOLDER = "intestatario"

BASE_URL = "https://www.unipolmove.it"
ENV_URL = f"{BASE_URL}/app/config/environment.json"
LOGIN_URL = f"{BASE_URL}/login"
LOGIN_PAGE = f"{BASE_URL}/app/login"
MOVEMENTS_URL = (
    f"{BASE_URL}/api/ut/prv/unipolmove/portale-tlpd/servizi-mobilita/v7/contratti/{{contract}}/movimenti"
)
REPORT_URL = (
    f"{BASE_URL}/api/us/prv/tpd/telepedaggio-us/post-vendita/v1/contratti/{{contract}}/movimenti/stampa"
)
INVOICES_URL = (
    f"{BASE_URL}/api/us/prv/tpd/telepedaggio-us/post-vendita/v3/contratti/{{contract}}/fatture"
)
INVOICE_PDF_URL = (
    f"{BASE_URL}/api/us/prv/tpd/telepedaggio-us/post-vendita/v1/contratti/"
    "{contract}/fatture/id/{document}"
)
MAX_INVOICE_PDF_BYTES = 20 * 1024 * 1024
MOVEMENTS_REFERER = f"{BASE_URL}/app/post-vendita/homepage/movements"

# Stati pagamento usati dal sito: 0 = da addebitare, 1 = addebitato, 3/4 = altri stati
ALL_PAYMENT_STATES = "0,1,3,4"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

# I transiti arrivano sul portale con qualche ora di ritardo: ogni 3 ore basta.
UPDATE_INTERVAL = timedelta(hours=3)
PAGE_SIZE = 500
MAX_PAGES = 6
# Movimenti tenuti negli attributi per la card
CARD_MOVEMENTS = 200

# Eventi per le automazioni (es. registrare le spese in un altro sistema)
EVENT_MOVEMENT = "unipol_move_nuovo_movimento"
EVENT_INVOICE = "unipol_move_nuova_fattura"
SERVICE_RESEND_MOVEMENTS = "reinvia_movimenti"
SERVICE_RESEND_INVOICES = "reinvia_fatture"
