/*
 * Unipol Move - Storico pedaggi
 * Card per Home Assistant registrata automaticamente dall'integrazione.
 *
 *   type: custom:unipol-move-card
 *   title: Pedaggi                 (facoltativo)
 *   targa: AB123CD                 (facoltativo: solo i movimenti di questa targa)
 *   righe: 15                      (facoltativo: movimenti mostrati per mese aperto)
 *   categoria: parcheggi           (facoltativo: solo "parcheggi" o solo "pedaggi")
 *   entity: sensor.unipol_move_storico_movimenti   (facoltativo)
 *
 * Fatture, con rendiconto PDF dei transiti di ognuna:
 *   type: custom:unipol-move-card
 *   vista: fatture
 *   entity: sensor.unipol_move_storico_fatture     (facoltativo)
 */
const UM_DEFAULT_ENTITY = "sensor.unipol_move_storico_movimenti";
const UM_INVOICE_ENTITY = "sensor.unipol_move_storico_fatture";
const UM_MONTHS = ["Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno", "Luglio",
  "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre"];
const UM_ICONS = { pedaggio: "mdi:highway", parcheggio: "mdi:parking", area_c: "mdi:alpha-c-box-outline",
  traghetto: "mdi:ferry", altro: "mdi:cash" };
const UM_PARKING = ["parcheggio", "area_c", "traghetto"];

class UnipolMoveCard extends HTMLElement {
  setConfig(config) {
    const inv = String(config.vista || "").toLowerCase() === "fatture";
    this._config = { entity: inv ? UM_INVOICE_ENTITY : UM_DEFAULT_ENTITY, righe: 15, ...config };
    this._invoices = inv;
    this._open = null;
    this._busy = new Set();
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
  }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._config.entity];
    const key = st ? st.last_updated : "missing";
    if (key === this._key) return;
    this._key = key;
    this._render();
  }

  getCardSize() { return 6; }
  getGridOptions() { return { columns: 12, min_columns: 6 }; }
  static getStubConfig() { return { entity: UM_DEFAULT_ENTITY }; }

  _eur(v) {
    if (v === null || v === undefined || isNaN(Number(v))) return "—";
    return Number(v).toLocaleString("it-IT", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " €";
  }

  _esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  _when(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (isNaN(d)) return iso;
    return d.toLocaleDateString("it-IT", { day: "2-digit", month: "2-digit" }) + " " +
      d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit" });
  }

  _movements() {
    const st = this._hass && this._hass.states[this._config.entity];
    let list = (st && st.attributes.lista) || [];
    if (this._config.targa) {
      const t = String(this._config.targa).toUpperCase().replace(/\s/g, "");
      list = list.filter((m) => String(m.targa || "").toUpperCase().replace(/\s/g, "") === t);
    }
    const cat = this._category();
    if (cat) list = list.filter((m) => UM_PARKING.includes(m.categoria) === (cat === "parcheggi"));
    return list;
  }

  _category() {
    const c = String(this._config.categoria || "").toLowerCase();
    return c.startsWith("parchegg") || c.startsWith("sost") ? "parcheggi" : c.startsWith("pedagg") ? "pedaggi" : "";
  }

  _groups(list) {
    const groups = new Map();
    for (const m of list) {
      const k = (m.data || "").slice(0, 7) || "senza data";
      if (!groups.has(k)) groups.set(k, { key: k, items: [], total: 0 });
      const g = groups.get(k);
      g.items.push(m);
      g.total += Number(m.importo) || 0;
    }
    return [...groups.values()];
  }

  _label(key) {
    const [y, m] = key.split("-");
    return m ? `${UM_MONTHS[Number(m) - 1]} ${y}` : key;
  }

  _date(s) {
    if (!s) return "—";
    const [y, m, d] = String(s).slice(0, 10).split("-");
    return d && m && y ? `${d}/${m}/${y}` : s;
  }

  // ---------- vista fatture ----------
  _renderInvoices() {
    const st = this._hass.states[this._config.entity];
    const title = this._esc(this._config.title || "Fatture Unipol Move");
    let body;
    if (!st) {
      body = `<div class="empty">Entità ${this._esc(this._config.entity)} non trovata (serve Unipol Move 0.3.0 o successiva)</div>`;
    } else {
      const list = st.attributes.fatture || [];
      const pend = st.attributes.da_addebitare || {};
      const years = new Map();
      for (const f of list) {
        const y = String(f.anno || "Altro");
        if (!years.has(y)) years.set(y, []);
        years.get(y).push(f);
      }
      if (this._open === null) this._open = new Set(years.size ? [[...years.keys()][0]] : []);
      const pending = pend.transiti
        ? `<div class="inv pending">
            <div class="info">
              <div class="headline">Prossimo addebito · ${this._eur(pend.importo)}</div>
              <div class="sub">${pend.transiti} ${pend.transiti === 1 ? "transito" : "transiti"} dal ${this._date(pend.dal)} al ${this._date(pend.al)} · non ancora fatturati</div>
            </div>
            <div class="actions"><button data-num="da_addebitare" data-dl="0">Rendiconto PDF</button></div>
          </div>` : "";
      const groups = [...years.entries()].map(([y, fs]) => {
        const tot = fs.reduce((a, f) => a + (Number(f.importo) || 0), 0);
        const fixed = fs.reduce((a, f) => a + (Number(f.costi_fissi) || 0), 0);
        const known = fs.some((f) => f.costi_fissi !== null && f.costi_fissi !== undefined);
        const open = this._open.has(y) ? "open" : "";
        return `<details data-year="${this._esc(y)}" ${open}>
          <summary>${this._esc(y)} · ${fs.length} ${fs.length === 1 ? "fattura" : "fatture"} · ${this._eur(tot)}${known ? `<span class="fixed">di cui costi fissi ${this._eur(fixed)}</span>` : ""}</summary>
          ${fs.map((f) => this._invoice(f)).join("")}
        </details>`;
      }).join("");
      body = pending + (groups || '<div class="empty">Nessuna fattura negli ultimi 12 mesi</div>');
    }
    this.shadowRoot.innerHTML = `<ha-card header="${title}"><div class="list">${body}</div>
      <div class="note">Totali dalle fatture ufficiali; costi fissi = totale − pedaggi − parcheggi. La fattura originale e il rendiconto dei transiti generato dal sito sono documenti distinti.</div></ha-card>${this._style()}`;
    this.shadowRoot.querySelectorAll("details").forEach((el) =>
      el.addEventListener("toggle", () => {
        el.open ? this._open.add(el.dataset.year) : this._open.delete(el.dataset.year);
      }));
    this.shadowRoot.querySelectorAll("button[data-num]").forEach((btn) =>
      btn.addEventListener("click", () => this._pdf(btn.dataset.num, btn.dataset.dl === "1", btn, btn.dataset.doc === "fattura")));
  }

  _invoice(f) {
    const split = f.pedaggi !== null && f.pedaggi !== undefined
      ? `Pedaggi ${this._eur(f.pedaggi)}${Number(f.parcheggi) ? ` + parcheggi ${this._eur(f.parcheggi)}` : ""} + costi fissi ${this._eur(f.costi_fissi)}${f.transiti ? ` · ${f.transiti} ${f.transiti === 1 ? "transito" : "transiti"}` : ""}${f.soste ? ` · ${f.soste} ${f.soste === 1 ? "sosta" : "soste"}` : ""}`
      : "Dettaglio pedaggi non disponibile (oltre 12 mesi)";
    const state = f.stato ? ` · <span class="${/ADDEBITAT|PAGAT/i.test(f.stato) ? "ok" : "due"}">${this._esc(String(f.stato).toLowerCase())}</span>` : "";
    const plates = (f.targhe || []).length ? " · " + f.targhe.map((t) => this._esc(t)).join(", ") : "";
    const num = this._esc(f.numero);
    const original = f.pdf_disponibile
      ? `<button data-num="${num}" data-dl="0" data-doc="fattura">Apri fattura</button><button data-num="${num}" data-dl="1" data-doc="fattura">Scarica fattura</button>`
      : "";
    const buttons = f.movimenti
      ? `<button data-num="${num}" data-dl="0">Apri rendiconto</button><button data-num="${num}" data-dl="1">Scarica rendiconto</button>`
      : "";
    return `
      <div class="inv">
        <div class="info">
          <div class="headline">${this._esc(f.periodo || this._date(f.data))} · ${this._eur(f.importo)}</div>
          <div class="sub">Fattura n. ${num}${state}${plates}</div>
          <div class="sub">${split}</div>
        </div>
        <div class="actions">${original}${buttons}</div>
      </div>`;
  }

  async _pdf(numero, download, btn, original = false) {
    const key = numero + download + original;
    if (this._busy.has(key)) return;
    this._busy.add(key);
    const label = btn.textContent;
    btn.textContent = "Attendere…";
    btn.disabled = true;
    // La finestra va aperta subito, altrimenti il browser la blocca come popup
    const win = download ? null : window.open("", "_blank");
    try {
      const path = original
        ? `/api/unipol_move/fattura/${encodeURIComponent(this._config.entity)}/${encodeURIComponent(numero)}`
        : `/api/unipol_move/rendiconto/${encodeURIComponent(numero)}${download ? "?download=1" : ""}`;
      const resp = await this._hass.fetchWithAuth(path);
      if (!resp.ok) throw new Error((await resp.text()) || `HTTP ${resp.status}`);
      if (original && !/^application\/pdf(?:;|$)/i.test(resp.headers.get("Content-Type") || "")) throw new Error("Risposta non PDF");
      const blob = await resp.blob();
      const url = URL.createObjectURL(new Blob([blob], { type: "application/pdf" }));
      if (download) {
        const m = (resp.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/);
        const a = document.createElement("a");
        a.href = url;
        a.download = m ? m[1] : `UnipolMove_${numero}.pdf`;
        document.body.appendChild(a);
        a.click();
        a.remove();
      } else if (win) {
        win.location.href = url;
      } else {
        window.open(url, "_blank");
      }
      setTimeout(() => URL.revokeObjectURL(url), 120000);
    } catch (err) {
      if (win) win.close();
      this.dispatchEvent(new CustomEvent("hass-notification", {
        detail: { message: `PDF non disponibile: ${err.message || err}` }, bubbles: true, composed: true }));
    } finally {
      btn.textContent = label;
      btn.disabled = false;
      this._busy.delete(key);
    }
  }

  // ---------- vista movimenti ----------
  _render() {
    if (!this.shadowRoot || !this._hass) return;
    if (this._invoices) return this._renderInvoices();
    const st = this._hass.states[this._config.entity];
    const what = this._category() === "parcheggi" ? "Parcheggi" : "Pedaggi";
    const title = this._esc(this._config.title || (this._config.targa ? `${what} ${this._config.targa}` : `${what} Unipol Move`));
    if (!st) {
      this.shadowRoot.innerHTML = `<ha-card header="${title}"><div class="empty">Entità ${this._esc(this._config.entity)} non trovata</div></ha-card>${this._style()}`;
      return;
    }
    const groups = this._groups(this._movements());
    if (this._open === null && groups.length) this._open = new Set([groups[0].key]);
    const pending = this._movements().filter((m) => m.da_addebitare);
    const pendingTot = pending.reduce((a, m) => a + (Number(m.importo) || 0), 0);

    const rows = groups.map((g) => {
      const open = this._open.has(g.key);
      const items = open ? g.items.slice(0, Number(this._config.righe) || 15).map((m) => `
        <div class="mov">
          <div class="when">${this._when(m.data)}</div>
          <div class="route"><ha-icon class="cat" icon="${UM_ICONS[m.categoria] || UM_ICONS.pedaggio}"></ha-icon>${this._esc(m.tratta || "—")}${m.targa && !this._config.targa ? `<span class="plate">${this._esc(m.targa)}</span>` : ""}${m.da_addebitare ? '<span class="pend">da addebitare</span>' : ""}</div>
          <div class="amt">${this._eur(m.importo)}</div>
        </div>`).join("") : "";
      const more = open && g.items.length > (Number(this._config.righe) || 15)
        ? `<div class="more">+ altri ${g.items.length - (Number(this._config.righe) || 15)} movimenti</div>` : "";
      return `
        <div class="month">
          <button class="head" data-key="${this._esc(g.key)}">
            <ha-icon icon="${open ? "mdi:chevron-down" : "mdi:chevron-right"}"></ha-icon>
            <span class="name">${this._label(g.key)}</span>
            <span class="count">${g.items.length}</span>
            <span class="tot">${this._eur(g.total)}</span>
          </button>
          ${items}${more}
        </div>`;
    }).join("");

    this.shadowRoot.innerHTML = `
      <ha-card header="${title}">
        ${st.attributes.dati_non_aggiornati ? `<div class="banner stale">Unipol Move non risponde: dati del ${this._when(st.attributes.aggiornato_al)}</div>` : ""}
        ${pending.length ? `<div class="banner">Da addebitare: <b>${this._eur(pendingTot)}</b> (${pending.length})</div>` : ""}
        <div class="list">${rows || '<div class="empty">Nessun movimento negli ultimi 12 mesi</div>'}</div>
      </ha-card>${this._style()}`;
    this.shadowRoot.querySelectorAll("button.head").forEach((b) =>
      b.addEventListener("click", () => {
        const k = b.dataset.key;
        this._open.has(k) ? this._open.delete(k) : this._open.add(k);
        this._render();
      }));
  }

  _style() {
    return `<style>
      .list { padding: 0 8px 12px; }
      .empty { padding: 16px; color: var(--secondary-text-color); }
      .banner { margin: 0 16px 8px; padding: 8px 12px; border-radius: 8px;
        background: rgba(255,166,0,.12); border-left: 3px solid #ffa600; font-size: 14px; }
      .banner.stale { background: rgba(219,68,55,.12); border-left-color: #db4437; }
      .head { display: flex; align-items: center; gap: 8px; width: 100%; padding: 10px 8px;
        background: none; border: none; border-bottom: 1px solid var(--divider-color);
        color: var(--primary-text-color); font: inherit; cursor: pointer; text-align: left; }
      .head .name { flex: 1; font-weight: 600; }
      .head .count { font-size: 12px; color: var(--secondary-text-color); background: var(--secondary-background-color);
        padding: 1px 8px; border-radius: 10px; }
      .head .tot { font-weight: 700; min-width: 80px; text-align: right; }
      .mov { display: grid; grid-template-columns: 92px 1fr auto; gap: 8px; padding: 8px 8px 8px 40px;
        border-bottom: 1px solid var(--divider-color); font-size: 14px; align-items: center; }
      .when { color: var(--secondary-text-color); font-size: 12px; }
      .route { overflow: hidden; text-overflow: ellipsis; }
      .cat { --mdc-icon-size: 16px; margin-right: 6px; vertical-align: -2px; color: var(--secondary-text-color); }
      .amt { font-weight: 600; text-align: right; white-space: nowrap; }
      .plate, .pend { display: inline-block; margin-left: 6px; font-size: 11px; padding: 0 6px; border-radius: 4px; }
      .plate { border: 1px solid var(--divider-color); font-family: monospace; }
      .pend { background: rgba(255,166,0,.18); color: #e08e00; }
      .more { padding: 6px 8px 6px 40px; font-size: 12px; color: var(--secondary-text-color); }
      details { border-top: 1px solid var(--divider-color); padding: 10px 8px; }
      details:first-of-type { border-top: none; }
      summary { cursor: pointer; font-weight: 600; list-style: none; }
      summary::-webkit-details-marker { display: none; }
      summary::before { content: "▸"; display: inline-block; width: 1.1em; transition: transform .15s; }
      details[open] summary::before { transform: rotate(90deg); }
      .inv { display: flex; align-items: center; justify-content: space-between; gap: 12px;
        padding: 10px 0; border-bottom: 1px solid var(--divider-color); }
      .inv:last-child { border-bottom: none; }
      .inv.pending { margin: 0 8px 8px; padding: 10px 12px; border: none; border-radius: 8px;
        background: rgba(255,166,0,.12); border-left: 3px solid #ffa600; }
      .info { min-width: 0; }
      .headline { font-weight: 500; }
      .sub { font-size: .85em; color: var(--secondary-text-color); margin-top: 2px; }
      .actions { display: flex; gap: 8px; flex-shrink: 0; }
      button { background: var(--primary-color); color: var(--text-primary-color, #fff); border: none;
        border-radius: 6px; padding: 8px 12px; font: inherit; font-size: .9em; cursor: pointer; }
      button:hover { filter: brightness(1.1); }
      button:disabled { opacity: .6; cursor: wait; }
      .fixed { font-weight: 400; font-size: .85em; color: var(--secondary-text-color); margin-left: 8px; }
      .ok { color: var(--success-color, #43a047); }
      .due { color: var(--warning-color, #ffa600); font-weight: 600; }
      .note { padding: 0 16px 12px; font-size: 12px; color: var(--secondary-text-color); }
      @media (max-width: 500px) { .inv { flex-direction: column; align-items: flex-start; } }
    </style>`;
  }
}

if (!customElements.get("unipol-move-card")) {
  customElements.define("unipol-move-card", UnipolMoveCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "unipol-move-card",
    name: "Unipol Move - Storico pedaggi",
    description: "Pedaggi e parcheggi per mese (filtro per targa o categoria) oppure fatture con PDF (vista: fatture)",
  });
}
