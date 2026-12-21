# myclub-fetch

Hakee seuran jäsenen tiedot **myClubista** ja tallentaa ne paikallisesti luettavaan
muotoon. Skripti hakee datan suoraan HTTP:llä (ei pyöritä selainta) ja jäsentää
myClubin sivut. Toimii minkä tahansa seuran myClub-sivustolla — seuran osoite
annetaan ympäristömuuttujana, mitään ei ole kovakoodattu.

> Epävirallinen apuväline oman jäsentilisi tietojen lukemiseen omilla tunnuksillasi.
> Ei liity myClubiin/Suomisportiin. Käytä vastuullisesti ja omien tunnustesi puitteissa.

## Miksi tämä on olemassa

myClubin oma käyttöliittymä on kömpelö, kun pitää seurata treenejä, tapahtumia,
laskuja ja tiedotteita: ne ovat eri näkymissä ja vaativat kirjautumisen joka kerta.
Tämä työkalu hakee **kaiken kerralla yhteen paikkaan**, josta sen voi lukea tai
kysellä nopeasti — myös tekoälyavustajalla (esim. Claude). Näin esim. "mitä treenejä
ensi viikolla" tai "onko avoimia laskuja" selviää yhdellä kyselyllä.

**Ajatuksena on peilata data Cloudflare D1:een.** Haku ajetaan ajastetusti (GitHub
Actions) ja tulos viedään **Cloudflare D1** -kantaan (serverless-SQLite). D1 on
**ilmainen anteliaaseen rajaan asti** — pieni seurakäyttö mahtuu reilusti ilmaistasolle
(ilmaisplanissa mm. useamman gigan tallennustila ja kymmeniätuhansia kirjoituksia
vuorokaudessa; tarkista nykyiset rajat [Cloudflaren hinnoittelusta](https://developers.cloudflare.com/d1/platform/pricing/)).
Näin saat aina ajantasaisen, **mistä tahansa kyseltävän peilin** myClub-tiedoista
ilman että kirjaudut myClubiin joka kerta — ja tekoälyavustaja voi lukea tuoreimmat
suoraan D1:stä (esim. Cloudflaren MCP:llä). D1-vienti on silti **valinnainen**: ilman
Cloudflare-asetuksia työkalu toimii pelkästään paikallisesti (SQLite + Markdown + JSON).

## Mitä haetaan
- **Tapahtumat** (treenit, kisat, näytökset ym.; ajat ja paikat)
- **Tiedotteet** (`/flow/notifications`)
- **Laskut** (avoimet + maksetut)
- **Ilmoittautumiset** (`/flow/courses`)

## Tietokanta säilyy ja päivittyy
Kanta **ei tyhjene** ajojen välissä. Tapahtumat, tiedotteet ja laskut **kertyvät**
(lisätään avaimella; vanhat säilyvät ja muuttuneet päivittyvät — esim. lasku
avoin→maksettu). Avoimet ilmoittautumiset ovat nykytilaa, joten ne **korvataan**
joka ajolla. Näin kantaan rakentuu historia, vaikka myClub näyttäisi vain
nykyhetken listan. myClub ei tarjoa syvää menneisyyshistoriaa, joten alkutäyttö =
ensimmäinen ajo; `--full` (tai `MYCLUB_FULL_SYNC=1`) hakee saman näkyvän listan.

## Käyttöönotto

1. **Kopioi asetukset:**
   ```bash
   cp .env.example .env
   ```
   Täytä `.env`:
   - `MYCLUB_BASE` — seurasi myClub-osoite, esim. `https://seura.myclub.fi`
     (näet sen selaimen osoiteriviltä kun olet kirjautunut seuran myClubiin).
   - `MYCLUB_USERNAME`, `MYCLUB_PASSWORD` — myClub-tunnuksesi.
   - `MYCLUB_MEMBER` — (valinnainen) jäsenen nimi raportin otsikkoon.

2. **Asenna riippuvuudet:**
   ```bash
   python3 -m venv .venv
   ./.venv/bin/pip install -r requirements.txt
   ```

## Ajo
```bash
./run.sh
```
tai `./.venv/bin/python fetch_myclub.py`

## Tulokset
- `myclub_data.db` — SQLite-kanta (taulut: events, notifications, invoices, courses, meta)
- `export/kooste.md` — ihmisluettava kooste
- `export/myclub.json` — koko data JSONina

```bash
sqlite3 myclub_data.db "SELECT date, start, name, venue FROM events WHERE date >= date('now') ORDER BY date LIMIT 20;"
```

## Useampi jäsen
Skripti hakee kirjautuneen tilin **aktiivisen jäsenen** tiedot kyseisessä seurassa.
Jos tililläsi on useampi jäsen samassa seurassa, valitse haluamasi jäsen myClubissa
ennen ajoa.

## Pilvi: GitHub Actions (valinnainen)
`.github/workflows/fetch.yml` voi ajaa haun ajastetusti ja viedä datan Cloudflare
D1:een. Konfigurointi **GitHub-secreteillä** (Settings → Secrets and variables → Actions):

| Secret | Pakollinen | Selitys |
|---|---|---|
| `MYCLUB_BASE` | kyllä | seuran myClub-osoite |
| `MYCLUB_USERNAME`, `MYCLUB_PASSWORD` | kyllä | tunnukset |
| `MYCLUB_MEMBER` | ei | jäsenen nimi otsikkoon |
| `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `D1_DATABASE_ID` | ei | vain jos käytät D1-vientiä |

Jos et käytä Cloudflare D1:tä, jätä sen secretit asettamatta — vientivaihe ohitetaan.
Säädä ajastus (cron) workflow-tiedostossa.

## Tietosuoja
- Skripti ei tallenna eikä tulosta salasanaa. `.env`, `myclub_data.db` ja `export/`
  ovat `.gitignore`ssa.
- Repo sisältää vain geneerisen koodin — omat tietosi jäävät vain `.env`:iin
  paikallisesti ja GitHub-secretteihin.
- Haku tapahtuu vain kun ajat sen itse (tai ajastettuna, jos otat workflow'n käyttöön).

---

Sisarprojekti: sama idea Wilma-koulujärjestelmälle (**wilma-fetch**).
