# Unipol Move per Home Assistant

Integrazione **non ufficiale** che legge pedaggi, fatture e costi del telepedaggio
dall'area clienti [UnipolMove](https://www.unipolmove.it).

> Progetto amatoriale, non affiliato né supportato da UnipolMove / UnipolTech.
> Il portale può cambiare in qualsiasi momento e rompere l'integrazione.
> Usala solo con il tuo account.

![Plancia](https://raw.githubusercontent.com/axel80-hassos/ha-unipol-move/main/docs/plancia.png)

## Cosa fa

- Legge **tutti i movimenti** degli ultimi 12 mesi: pedaggi (tratta, orario, importo, targa)
  e **parcheggi** pagati con il dispositivo (anche Area C e traghetti)
- Legge le **fatture ufficiali** degli ultimi 3 anni e per ognuna separa
  **pedaggi**, **parcheggi** e **costi fissi** (canone dei dispositivi)
- Totali per **mese**, **anno** e **ultimi 12 mesi**, anche **per targa** (più auto sullo stesso contratto)
- Mostra quanto è **ancora da addebitare** sul conto
- **Card per la plancia** con lo storico dei movimenti e delle fatture, con il rendiconto PDF
- Se il portale non risponde, **tiene gli ultimi dati scaricati** (anche dopo un riavvio)
  invece di mostrare tutto "Non disponibile"

## Sensori

### Pedaggi
| Sensore | Descrizione |
|---|---|
| Pedaggi mese corrente | Totale del mese, con il numero di transiti negli attributi |
| Pedaggi mese precedente | Totale del mese scorso |
| Pedaggi anno corrente | Totale dall'inizio dell'anno |
| Pedaggi ultimi 12 mesi | Totale, con i mesi uno per uno e le tratte più frequenti negli attributi |
| Transiti mese corrente | Numero di pedaggi del mese |
| Parcheggi mese corrente | Spesa per i parcheggi del mese; numero di soste ed elenco negli attributi |
| Da addebitare | Pedaggi non ancora addebitati sul conto |
| Ultimo transito | Importo dell'ultimo pedaggio; tratta, orario e targa negli attributi |
| Data ultimo transito | Quando è avvenuto l'ultimo pedaggio |
| Storico movimenti | Numero di movimenti; l'elenco completo è negli attributi (usato dalla card) |

### Fatture e costi
| Sensore | Descrizione |
|---|---|
| Ultima fattura | Importo dell'ultima fattura, con pedaggi, costi fissi e stato negli attributi |
| Fatturato anno corrente | Totale delle fatture dell'anno, canone compreso |
| Costi fissi anno corrente | Canone e costi fissi dell'anno, mese per mese negli attributi |
| Storico fatture | Numero di fatture; l'elenco completo è negli attributi (usato dalla card) |

### Per targa
| Sensore | Descrizione |
|---|---|
| Pedaggi *TARGA* mese corrente | Uno per ogni targa trovata nei movimenti |
| Pedaggi *TARGA* anno corrente | Utile per dividere la spesa tra più auto |

I costi fissi sono calcolati come **totale fattura − pedaggi − parcheggi** della stessa fattura.
I totali per periodo e per targa comprendono anche i parcheggi, che trovi separati negli attributi
`parcheggi` (importo) e `soste` (numero); i transiti contano solo i pedaggi.
Per le fatture più vecchie dei movimenti disponibili (circa 12 mesi) il dettaglio
non si conosce e viene indicato come non disponibile, invece di essere stimato.

I sensori dei totali hanno `state_class: total`, quindi funzionano con le card
**Statistica** e **Grafico statistiche** di Home Assistant.

![Sensori](https://raw.githubusercontent.com/axel80-hassos/ha-unipol-move/main/docs/sensori.png)

## Card della plancia

L'integrazione registra in automatico la card `custom:unipol-move-card`
(non serve aggiungere risorse alla plancia).

**Storico movimenti**, raggruppati per mese:

```yaml
type: custom:unipol-move-card
title: Ultimi movimenti   # facoltativo
targa: AB123CD            # facoltativo: solo questa targa
righe: 15                 # facoltativo: movimenti mostrati per mese
categoria: parcheggi      # facoltativo: solo "parcheggi" o solo "pedaggi"
```

Ogni movimento ha un'icona per tipo (pedaggio, parcheggio, Area C, traghetto).

**Fatture**, raggruppate per anno, con pedaggi, parcheggi e costi fissi di ognuna:

```yaml
type: custom:unipol-move-card
vista: fatture
title: Fatture UnipolMove   # facoltativo
```

I pulsanti **Apri fattura** / **Scarica fattura** aprono e scaricano il documento originale, quando disponibile nel portale. Non richiede transiti associati alla fattura, ad esempio per le fatture di solo canone. L’accesso è limitato agli utenti con permesso di lettura sul relativo sensore storico fatture.

I pulsanti **Apri rendiconto** / **Scarica rendiconto** generano dal portale il PDF con i transiti
di quella fattura. I rendiconti delle fatture già emesse restano salvati in
`/config/unipol_move/rendiconti/`.

## Eventi e azioni (per le automazioni)

L'integrazione lancia due eventi, utili per esempio per registrare le spese in un altro sistema
o per ricevere una notifica a ogni pedaggio:

| Evento | Quando | Dati principali |
|---|---|---|
| `unipol_move_nuovo_movimento` | A ogni movimento mai visto prima | `data`, `ora`, `importo`, `targa`, `dispositivo`, `tratta`, `categoria` (`pedaggio`, `parcheggio`, `area_c`, `traghetto`), `descrizione`, `fattura`, `id` |
| `unipol_move_nuova_fattura` | A ogni nuova fattura, quando i suoi pedaggi sono collegati | `numero`, `periodo`, `data`, `totale`, `pedaggi`, `parcheggi`, `costi_fissi`, `stato` |

Al primo avvio i dati già presenti vengono segnati come visti, senza lanciare eventi.
Lo stesso vale dopo un aggiornamento che cambia il modo di scaricare i movimenti, e per
i movimenti più vecchi di 30 giorni che compaiono solo ora: niente spese registrate due volte.
Un movimento non viene annunciato una seconda volta quando passa da "da addebitare" ad "addebitato".

Per recuperare lo storico ci sono due azioni:
- `unipol_move.reinvia_movimenti` (`dal`, `al`, `targa` facoltativi)
- `unipol_move.reinvia_fatture` (`dal`, `al` facoltativo)

Esempio: notifica a ogni pedaggio

```yaml
automation:
  - alias: Notifica pedaggio
    triggers:
      - trigger: event
        event_type: unipol_move_nuovo_movimento
    actions:
      - action: notify.notify
        data:
          title: "🛣️ Pedaggio {{ trigger.event.data.targa }}"
          message: "{{ trigger.event.data.tratta }} · {{ trigger.event.data.importo }} €"
```

## Plancia di esempio

Nella cartella [`esempi`](esempi/plancia.yaml) trovi la plancia dello screenshot, pronta da copiare:
totali, tabella **per targa** (trova da sola le targhe lette dal sito), grafico mese per mese
(pedaggi e canone in colori diversi), tratte più frequenti, fatture e movimenti.

**Ti serve:** la card [ApexCharts](https://github.com/RomRider/apexcharts-card) per il grafico.
Installala dal Marketplace/HACS (cerca `apexcharts-card`) e poi ricarica la pagina con Ctrl+F5.

**Come si usa:**
1. Impostazioni → Plance → **Aggiungi plancia** → *Nuova plancia da zero*
2. Apri la nuova plancia → matita ✏️ → ⋮ → **Editor di configurazione grezza**
3. Cancella tutto, incolla il contenuto di [`esempi/plancia.yaml`](esempi/plancia.yaml) e salva

Non c'è niente da personalizzare: la tabella "Per targa" mostra in automatico tutte le targhe
del contratto, anche quando ne cambi una dal sito.

Se vuoi, puoi dare un colore diverso alla macchinina di ogni targa: nella card "Per targa"
cerca la riga `{%- set colori = {} -%}` e scrivi le tue targhe, per esempio
`{%- set colori = {'AB123CD': '#e53935', 'EF456GH': '#ffffff'} -%}`.
Le targhe non elencate restano rosse.

I nomi dei sensori sono quelli creati da Home Assistant in italiano. Se un riquadro resta vuoto,
controlla il nome giusto in Impostazioni → Dispositivi e servizi → Unipol Move → entità.

## Installazione

### Marketplace / HACS
1. Marketplace → ⋮ → **Repository personalizzati**
2. URL: `https://github.com/axel80-hassos/ha-unipol-move`, categoria **Integrazione**
3. Installa **Unipol Move** e riavvia Home Assistant

### Manuale
Copia `custom_components/unipol_move/` in `/config/custom_components/` e riavvia.

## Configurazione

Impostazioni → Dispositivi e servizi → Aggiungi integrazione → **Unipol Move**, poi inserisci:
- **email** e **password** dell'area clienti unipolmove.it
- **codice contratto**: lo trovi nell'area clienti, nella scelta del contratto
  (inizia con `P`, ad esempio `P012345678`)

Dal pulsante **Configura** dell'integrazione puoi poi impostare:
- **Targhe aggiuntive**: targhe da seguire anche se non hanno pedaggi negli ultimi 12 mesi
  (es. un'auto che non va in autostrada da tempo). Le targhe con pedaggi vengono aggiunte da sole.
- **Nome sui rendiconti PDF**: il nome stampato in testa ai rendiconti

I dati vengono aggiornati ogni 3 ore. Se cambi password, Home Assistant ti chiederà quella nuova.

## Se qualcosa non torna

Il portale UnipolMove ogni tanto è lento o non risponde (errori 500, 503, 504):
l'integrazione riprova da sola e nel frattempo mostra gli ultimi dati salvati.

Impostazioni → Dispositivi e servizi → Unipol Move → ⋮ → **Scarica diagnostica**.
Il file mostra solo la *struttura* dei dati (targhe, codici e dati personali oscurati):
allegalo a una issue.

Per i log dettagliati aggiungi a `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.unipol_move: debug
```

## Ringraziamenti

- L'accesso all'area clienti e gli endpoint dei movimenti si basano sul lavoro di
  [nanomad/unipolmove-python](https://github.com/nanomad/unipolmove-python) (licenza MIT).
- Sviluppata insieme a **Claude** di [Anthropic](https://www.anthropic.com): codice, card,
  icona e documentazione sono nati da una lunga sessione di lavoro a quattro mani. 🤝
- Lorenzo Monaco ha aggiunto il riconoscimento dei parcheggi e corretto lo scaricamento
  dei movimenti con il nuovo endpoint del sito ([PR #1](https://github.com/axel80-hassos/ha-unipol-move/pull/1)).

## Licenza

MIT
