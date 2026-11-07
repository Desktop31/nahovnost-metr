# Nahovnost metr

Více měřidel v jedné instanci. Každé měřidlo má vlastní slug, vlastní API a
vlastní secret token. Hlavní stránka zobrazuje grafy všech měřidel, detail
jednoho měřidla je na `/m/{slug}`.

Škála je sémantická: `0.00` = nejlepší (zelená), `1.00` = nejhorší (červená).

## Spuštění

```bash
docker compose up -d --build
```

Při prvním startu se ve volume vedle databáze vytvoří `/data/meters.json` s
jedním měřidlem `default` a náhodným tokenem:

```bash
docker exec nahovnost-metr cat /data/meters.json
```

Konfiguraci upravte takto:

```bash
docker cp nahovnost-metr:/data/meters.json ./meters.json
# upravte měřidla a tokeny
docker cp ./meters.json nahovnost-metr:/data/meters.json
```

Změny se načtou při dalším požadavku, restart není potřeba. Dashboard běží na
<http://localhost:8080>; port lze změnit přes `PORT` v `.env`.

Formát konfigurace (vzor je v `meters.example.json`):

```json
{
  "meters": [
    {
      "slug": "sklad",
      "name": "Sklad",
      "description": "Teplota a vlhkost ve skladu",
      "color": "#4f9d69",
      "token": "dlouhy-nahodny-token"
    },
    {
      "slug": "kotelna",
      "name": "Kotelna",
      "color": "#d96c4f",
      "token": "jiny-dlouhy-nahodny-token"
    }
  ]
}
```

- `slug` je unikátní, malými písmeny, číslicemi a pomlčkami.
- `color` je volitelný hex odstín (`#rrggbb`) pro jemný akcent karty v přehledu
  a pozadí detailu.
- `token` je unikátní, alespoň 16 znaků. Token se nikdy nevrací v API.
- Existujícím datům z původní jednoverzové verze se při migraci přiřadí
  měřidlo `default`; pokud je chcete dál vidět, nechte `default` v konfiguraci.

## API

| Metoda | Cesta                                  | Autorizace | Popis                                       |
| ------ | -------------------------------------- | ---------- | ------------------------------------------- |
| `GET`  | `/api/meters`                          | ne         | Seznam měřidel bez tokenů.                   |
| `GET`  | `/api/meters/{slug}`                   | ne         | Metadata jednoho měřidla.                    |
| `POST` | `/api/readings`                        | token      | Uloží měření; měřidlo určí token.            |
| `POST` | `/api/meters/{slug}/readings`          | token      | Uloží měření a volitelný `comment`.          |
| `GET`  | `/api/meters/{slug}/readings`          | ne         | Nejnovější hodnota, body a statistiky.       |
| `GET`  | `/api/meters/{slug}/readings/all`      | ne         | Všechna měření měřidla včetně komentářů.     |
| `GET`  | `/api/emergency`                       | ne         | Obsah stránky `/emergency`.                  |
| `POST` | `/api/emergency/photos`                | token      | Nahraje fotku (multipart).                   |
| `POST` | `/api/emergency/links`                 | token      | Přidá dlaždici odkazu (JSON).                |
| `POST` | `/api/emergency/music`                 | token      | Zařadí hudbu do fronty stahování (202).      |
| `GET`  | `/api/emergency/jobs`                  | ne         | Stav fronty stahování hudby.                 |
| `GET`  | `/media/{path}`                        | ne         | Média z volume `content` (s range requesty). |
| `GET`  | `/api/health`                          | ne         | Healthcheck včetně kontroly konfigurace.     |
| `GET`  | `/docs`                                | ne         | Interaktivní OpenAPI dokumentace.            |

Zápis (komentář je volitelný, max. 500 znaků). Token měřidlo jednoznačně
určí, takže slug není potřeba:

```bash
curl -X POST http://localhost:8080/api/readings \
  -H "Content-Type: application/json" \
  -H "X-API-Token: $METER_TOKEN" \
  -d '{"value": 0.42, "comment": "ranní kontrola"}'
```

Starší klienti mohou použít i `POST /api/meters/{slug}/readings`; token musí
patřit danému měřidlu. Token lze poslat i jako
`Authorization: Bearer <token>`. Hodnoty mimo rozsah `0.00–1.00`, nečíselné
vstupy a příliš dlouhé komentáře API odmítne s `422`.

`GET /api/meters` vrací seznam měřidel bez tokenů, včetně volitelné barvy:

```json
{
  "meters": [
    { "slug": "sklad", "name": "Sklad", "description": null, "color": "#4f9d69" }
  ]
}
```

`GET /api/meters/{slug}/readings?hours=24` vrací například:

```json
{
  "meter": {
    "slug": "sklad",
    "name": "Sklad",
    "description": null,
    "color": "#4f9d69"
  },
  "latest": {
    "id": 12,
    "meter": "sklad",
    "value": 0.42,
    "created_at": 1793290136.4,
    "comment": "ranní kontrola"
  },
  "latest_age_seconds": 8.2,
  "window_hours": 24.0,
  "points": [
    { "t": 1793290136.4, "v": 0.42, "c": "ranní kontrola" }
  ],
  "stats": { "count": 1, "min": 0.42, "max": 0.42, "avg": 0.42 },
  "server_time": 1793290144.6
}
```

Pole `c` u bodu je volitelný komentář; chybí, pokud měření komentář nemá.
Při přejetí grafem se komentář daného bodu zobrazí v pevně vysokém pruhu
nad grafem. `GET /api/meters/{slug}/readings/all` vrací všechna uchovaná měření
vzestupně, včetně komentářů.

Časy jsou UNIX timestampy v UTC (sekundy). Při hustém sběru se body pro graf
zprůměrují na maximálně 1500 bodů, statistika vždy počítá ze všech vzorků.

## Přidání hodnoty v dashboardu

Tlačítko **+** v horním baru otevře formulář pro zápis hodnoty. Výběr měřidla
už není potřeba: měřidlo se určí podle unikátního tokenu. Na detailu
`/m/{slug}` se zápis posílá na dané měřidlo, na přehledu na `POST /api/readings`.
Formulář obsahuje slider s ručním zápisem čísla, volitelný komentář a token.

Token se po úspěšném zápisu uloží do `localStorage` prohlížeče pod klíčem
`nahovnost-token:<slug>`; poslední použité měřidlo pod
`nahovnost-last-meter`. Pokud je pro poslední měřidlo token uložený, je pole
tokenu zakázané a vedle něj je tlačítko **Smazat uložený token**. Token se
neposílá do prohlížeče ze serveru; uživatel ho zadává sám. Starší uložený token
jednoho měřidla se po otevření formuláře použije automaticky.

## Emergency

Na přehledu je velké červené tlačítko **EMERGENCY**, které vede na
`/emergency`. Stránka zobrazuje velké dlaždice čtyř typů:

- **hudba** – skladba stažená na server do volume `content`, přehrává se
  v zacyklení a má play/pause,
- **fotka** a **video** – otevřou se v modálním popupu; video používá nativní
  přehrávač,
- **odkaz** – otevře se v nové kartě; s `--popup` se cíl zobrazí v popupu
  (obrázek, video nebo iframe).

Fotku nebo odkaz lze přidat tlačítkem **Přidat** přímo na stránce. Stačí
libovolný platný token měřidla; používá se i token uložený v prohlížeči.
Hudbu lze tlačítkem **Přidat** zařadit do asynchronní fronty stahování; stav
fronty je vidět na stránce. Video zůstává kvůli velikosti na CLI přes
`yt-dlp`. Ostatní úpravy a mazání se dělají přes CLI. Metadata (název, pořadí,
odkazy) drží `/content/index.json`.

```bash
# Hudba a video přes yt-dlp
docker exec -it nahovnost-metr python -m app.content music "https://..."
docker exec -it nahovnost-metr python -m app.content video "https://..."

# Odkaz: nová karta, nebo popup
docker exec -it nahovnost-metr python -m app.content link "https://..." --title "Název"
docker exec -it nahovnost-metr python -m app.content link "https://floppa.desktop31.eu/macka" --title "Mačka" --popup image

# Fotka
docker cp foto.jpg nahovnost-metr:/tmp/foto.jpg
docker exec -it nahovnost-metr python -m app.content photo /tmp/foto.jpg --title "Název"

# Přehled a odebrání
docker exec -it nahovnost-metr python -m app.content list
docker exec -it nahovnost-metr python -m app.content remove <id>
```

Volitelné `--subtitle` doplní druhý řádek dlaždice. `--popup` bez hodnoty
znamená `image`; možné hodnoty jsou `image`, `video` a `iframe`. U
`--popup image` se cíl odkazu použije i jako náhled dlaždice, pokud neuvedete
`--thumb URL`. `--thumb` lze použít i u běžného odkazu. Pořadí dlaždic odpovídá
pořadí v `index.json`; nové položky se přidávají na konec. Změny se projeví po
obnovení stránky, server index čte při každém požadavku.

Webový formulář nahrává fotky (max. 20 MB; JPEG, PNG, WebP, GIF, AVIF),
přidává odkazy včetně `popup` režimu a zařazuje hudbu z URL do fronty.
Všechny zápisy vyžadují `X-API-Token` s libovolným platným tokenem měřidla.

Fronta hudby se ukládá do `music_jobs.json` ve volume `content` a zpracovává
se po jednom na pozadí. `GET /api/emergency/jobs` vrací její stav; hotová
položka se objeví mezi dlaždicemi. Video se přes web nepřidává.

Obrázky odkazů v režimu `image` (a stránky v `iframe`) se při každém otevření
popupu načítají s novým cache-busting parametrem, takže API vracející jiný
obrázek při každém requestu funguje i po opakovaném otevření. Náhled dlaždice
se obnoví při každém vykreslení, pokud je stejný jako cíl odkazu.

`GET /api/emergency` vrací veřejný seznam položek s `url`, `popup` a `thumb`;
soubory jsou dostupné pod `/media/...`. Index ani cesty mimo `music/`, `video/`,
`photo/` a `thumbs/` se neposílají. Video odpovídá na HTTP range requesty, takže
lze přetáčet. Image obsahuje `ffmpeg`, `yt-dlp` a `Deno` (JavaScript runtime,
který yt-dlp používá pro YouTube). `CONTENT_DIR` může být named volume i bind
mount; adresář musí být zapisovatelný uživatelem kontejneru (uid 10001).

## Migrace starých databází

Nová databáze má jeden soubor a sloupec `meter`. Každou starou
jednoměřidlovou databázi importujte zvlášť pod jiným slugem. Skript
`app.import_legacy` zachová `value`, `created_at` i `comment`, doplní `meter` a
při opakování přeskočí již importované řádky.

Nejprve zastavte staré aplikace. Pokud jejich SQLite používal WAL, vytvořte
konzistentní kopii (pro každou starou DB):

```bash
python3 - <<'PY'
import sqlite3
src = sqlite3.connect("stara1.db")
dst = sqlite3.connect("stara1-kopie.db")
src.backup(dst)
dst.close()
src.close()
PY
```

Pokud stará DB leží v Docker volume, zkopírujte ji po zastavení původního
kontejneru přes `docker cp stary-kontejner:/data/readings.db ./stara1.db` a
teprve pak vytvořte záložní kopii výše.

Potom jednou inicializujte novou instanci a zastavte ji:

```bash
docker compose up -d --build
docker compose stop meter
docker cp nahovnost-metr:/data/readings.db ./readings-backup.db
```

Import opakujte pro každou starou databázi:

```bash
docker compose run --rm \
  -v "$PWD/stara1-kopie.db:/tmp/stara1.db:ro" \
  meter python -m app.import_legacy \
  --source /tmp/stara1.db --target /data/readings.db --meter domov

docker compose run --rm \
  -v "$PWD/stara2-kopie.db:/tmp/stara2.db:ro" \
  meter python -m app.import_legacy \
  --source /tmp/stara2.db --target /data/readings.db --meter chalupa
```

Nakonec přidejte oba slugy a jejich tokeny do `meters.json` ve volume a
spusťte aplikaci:

```bash
docker cp nahovnost-metr:/data/meters.json ./meters.json
# upravit meters.json
docker cp ./meters.json nahovnost-metr:/data/meters.json
docker compose up -d
```

Tokeny se z databáze migrovat nedají – stará verze je měla v `API_TOKEN` v
prostředí. Použijte známé tokeny, nebo vygenerujte nové a upravte klienty.

Poznámky:

- Import je idempotentní: opakované spuštění stejné DB přeskočí duplicity
  podle kombinace měřidlo + čas + hodnota + komentář.
- Pokud už zdroj obsahuje sloupec `meter`, vyberte zdrojový slug přes
  `--source-meter`.
- Starší data než `RETENTION_DAYS` (výchozí 30 dní) aplikace smaže při dalším
  zápisu. Pokud je potřebujete, zvyšte `RETENTION_DAYS` ještě před startem.
- Bez Dockeru stačí spustit stejný modul ručně:
  `METERS_CONFIG=data/meters.json DB_PATH=data/readings.db python -m app.import_legacy --source stara1.db --meter domov`.

## Konfigurace

| Proměnná         | Výchozí             | Význam                                      |
| ---------------- | ------------------- | ------------------------------------------- |
| `METERS_CONFIG`  | `/data/meters.json` | Cesta ke konfiguraci měřidel.               |
| `DB_PATH`        | `/data/readings.db` | Cesta k SQLite (v kontejneru).              |
| `CONTENT_DIR`    | `/content`          | Volume s hudbou, videi, fotkami a odkazy.   |
| `RETENTION_DAYS` | `30`                | Jak dlouho se data uchovávají.              |
| `PORT`           | `8080`              | Port na hostiteli (řeší compose).           |

Data jsou v hostitelském adresáři `${NM_HOME}/data`, obsah stránky
`/emergency` v pojmenovaném Docker volume `content`. Obě přežijí restart i
rebuild; `docker compose down -v` smaže volume `content` (a tím i stažená
média), ale ne hostitelský adresář s databází. Mimo kontejner je výchozí
`CONTENT_DIR` `data/content`.

## Vzhled

Hlavní stránka je přehled všech měřidel s malými grafy; karty jsou seřazené
podle času posledního měření od nejnovějšího, měřidla bez měření jsou na konci.
Detail na `/m/{slug}` obsahuje velký graf, statistiky a komentáře. UI vychází
z projektového design systému: Material 3 paleta jako CSS tokeny (`--color-*` v
`:root` a `.dark`),
Manrope pro nadpisy a čísla, Inter pro text a volbu motivu v hlavičce
(systémový podle nastavení zařízení, světlý nebo tmavý). Fonty jsou
self-hostované v `app/static/fonts` (licence SIL OFL).

Frontend zůstává bez build kroku, proto tokeny spotřebovává přímo CSS místo
Tailwind `@theme`; nevzniká tím druhá sada hodnot.

## Instalace jako aplikace

Web je PWA: `manifest.json` a service worker `/sw.js` umožňují instalaci na
plochu a základní offline režim. Manifest i ikony vycházejí z
`app/static/logo.png`. Service worker obsluhuje statické soubory a navigaci
network-first pro `/`, `/m/{slug}` i `/emergency`; API (`/api/`) a média
záměrně necachuje, aby data nezastarávala. Pro inicializaci je potřeba HTTPS
(nebo `localhost`).

## Vývoj bez Dockeru

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

METERS_CONFIG=data/meters.json DB_PATH=data/readings.db \
  CONTENT_DIR=data/content uvicorn app.main:app --reload
```

Při prvním spuštění se `data/meters.json` vytvoří automaticky; token vypíšete
příkazem `cat data/meters.json`. Pro stahování z YouTube nainstalujte také
`ffmpeg` a Deno (>= 2.3); image je obsahuje. Testy:

```bash
python -m pytest -q
```

## Struktura

```
app/
  main.py          FastAPI aplikace, autentizace, API
  config.py        načítání a validace meters.json
  content.py       volume content, index a CLI (yt-dlp)
  import_legacy.py import staré jednoměřidlové SQLite DB
  db.py            SQLite schéma, zápis, dotazy, downsampling
  static/
    index.html     přehled měřidel, detail a emergency
    style.css      design tokeny, světlý a tmavý režim
    app.js         routing, grafy, emergency, přepínání motivu
    manifest.json  PWA manifest
    sw.js          service worker (offline shell, bez cache API)
    icon-192.png   PWA a favicon
    icon-180.png   Apple touch icon
    icon-maskable-512.png  maskovatelná PWA ikona
    logo.png        logo v hlavičce a zdroj ikon
    fonts/         Inter a Manrope (SIL OFL)
meters.example.json
Dockerfile
docker-compose.yml
```

## Bezpečnostní poznámky

- Čtení (`/api/meters`, `/api/meters/{slug}/readings*`) je veřejné, protože ho
  používá dashboard a veřejný export. Zápis vyžaduje token daného měřidla.
- Komentáře jsou součástí veřejných dat; neukládejte do nich citlivé údaje.
- Obsah `/emergency` je veřejný: `GET /api/emergency` i soubory pod `/media/`
  nevyžadují token. Do volume `content` neukládejte citlivé soubory. Odkazy
  smí používat jen `http` a `https` a otevírají se s `noopener noreferrer`.
- `meters.json` obsahuje tajné tokeny. Necommitujte ho a v produkci omezte
  přístup k volume. Aplikace ho při vytvoření nastaví na práva `600`.
- Tokeny zadané ve formuláři se ukládají do `localStorage` prohlížeče. Na
  sdíleném počítači je proto po použití smažte tlačítkem v formuláři.
- Tokeny se porovnávají v konstantním čase. Pro produkci použijte dlouhé náhodné
  tokeny a aplikaci nasaďte za HTTPS reverse proxy (Caddy, Nginx, Traefik).
- Aplikace nemá rate limiting; při veřejném vystavení zvažte limit na proxy.
- Kontejner běží jako neprivilegovaný uživatel.
