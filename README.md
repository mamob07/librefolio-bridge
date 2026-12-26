# Bridge LibreFolio per Muse

Piccolo servizio da deployare sullo stesso server di LibreFolio. Muse lo chiama
in HTTPS con una chiave API; il bridge fa login a LibreFolio con le credenziali
che restano sul tuo server, conserva il cookie di sessione e lo rinnova da solo.

È **solo in lettura**: inoltra soltanto endpoint GET di portfolio, broker,
transazioni, asset, FX, utilities e AI Export (catalogo e snapshot).
Auth, utenti, impostazioni, backup, pannello, upload, import e ogni scrittura
sono rifiutati dal bridge stesso.

## Deploy con Docker

1. Copia questa cartella sul server, accanto allo stack di LibreFolio.
2. Crea il file `.env` partendo da `.env.example`:
   - `LIBREFOLIO_BASE_URL`: come il bridge raggiunge LibreFolio. Sulla stessa
     rete Docker usa nome del servizio e porta interna (es.
     `http://librefolio:6040`, da verificare con il tuo compose), altrimenti
     l'URL pubblico HTTPS della tua istanza.
   - `LIBREFOLIO_USERNAME` / `LIBREFOLIO_PASSWORD`: le tue credenziali
     LibreFolio. Se puoi, crea un utente dedicato con accesso ai soli broker
     che vuoi condividere. Non inviarle mai in chat e non committarle.
   - `BRIDGE_API_KEY`: generala con `openssl rand -hex 32`. È la chiave che
     darai a Muse tramite la pagina sicura, non in chat.
3. Se LibreFolio gira in un altro stack, decommenta in
   `docker-compose.example.yml` la rete esterna corretta, poi rinomina il
   file in `docker-compose.yml` (o integra il servizio nel tuo compose).
4. Avvia:

   ```bash
   docker compose up -d --build
   curl http://127.0.0.1:18080/healthz
   ```

5. Esponi il bridge in HTTPS con il tuo reverse proxy, su un dominio o
   sottodominio dedicato, ad esempio `librefolio-bridge.tuodominio.eu`.
   Esempio Caddy:

   ```caddyfile
   librefolio-bridge.tuodominio.eu {
       reverse_proxy 127.0.0.1:18080
   }
   ```

   Se il reverse proxy gira in Docker, puntarlo al container
   `librefolio-bridge:8080` sulla rete condivisa e rimuovi la porta pubblicata.

## Test

```bash
curl -H "X-API-Key: $BRIDGE_API_KEY" \
  https://librefolio-bridge.tuodominio.eu/api/v1/brokers
```

Senza chiave deve rispondere `401`, su un endpoint non consentito `403`.

## Collegamento a Muse

Quando il bridge risponde in HTTPS, dì a Muse il dominio del bridge.
Muse ti manderà una pagina sicura dove incollare `BRIDGE_API_KEY` e creerà
il connettore personalizzato, verificandolo con una lettura innocua.

## Note di sicurezza

- Le credenziali LibreFolio stanno solo nel `.env` (o nei secret) del tuo
  server. Il bridge non le logga e non le restituisce mai.
- La chiave del bridge è revocabile in ogni momento: cambiala nel `.env`,
  riavvia il container e aggiorna il connettore in Muse.
- I log contengono solo metodo e percorso, senza query string né credenziali.
