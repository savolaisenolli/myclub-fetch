# Sanasto

Projektin domain- ja arkkitehtuuritermit. Syvät moduulit nimetään tässä.

## Domain

- **Jäsen (member)** — seuran jäsen, jonka tiedot haetaan (`MYCLUB_MEMBER`,
  valinnainen; vain koosteen otsikkoon).
- **Osio (section)** — yksi haettava tietolaji: tapahtumat, tiedotteet, laskut,
  ilmoittautumiset (kurssit). Ks. moduuli **Section**.
- **Kertyvä osio** — tapahtumat, tiedotteet, laskut: kanta säilyttää vanhat,
  uudet lisätään ja muuttuneet päivittyvät avaimella (upsert). Esim. lasku
  avoin → maksettu päivittyy samalle riville (avain = laskun numero).
- **Nykytilaosio** — kurssit (avoimet ilmoittautumiset): korvataan joka ajolla.

## Arkkitehtuuri (syvät moduulit)

- **`schema` (kannan skeema)** — *seam* kannan muodolle. Omistaa jokaisen taulun
  sarakkeet, tyypit, avaimet ja päivitystavan YHDESSÄ paikassa. `create_sql`,
  `insert_sql`, `select_sql`, `drop_create_sql` ja rivien monikot johdetaan tästä.
  *Leverage:* sekä `fetch_myclub` että `upload_d1` saavat skeemansa samasta
  lähteestä. *Locality:* uusi sarake lisätään vain tänne.
- **`Myclub` (kirjautunut istunto)** — syvä moduuli HTTP:n päällä. Rajapinta
  `get_soup` / `get_events` hakee, tallentaa raa'an HTML:n (jos `MYCLUB_DUMP_RAW`)
  ja jäsentää (soup tai `data-events`-JSON) — kaikki yhdessä paikassa. Matala
  `get` (joka palautti `(text, url)`) ei enää vuoda jäsentämistä kutsujille.
- **`Section` (osiorekisteri)** — sitoo yhden osion parserin, kohdetaulun ja
  rivimuunnokset (`to_row` / `from_row`) yhteen; valinnainen `keep` ohittaa
  tietueen (esim. lasku ilman numeroa). Koko putki (haku, tallennus, luku)
  iteroi `SECTIONS`-listaa. Markdown-näkymä (`write_markdown`) on tahallaan
  rekisterin ulkopuolella: se on epäsäännöllinen esitysmoduuli.

## Poistettu

- **`FULL_SYNC`** — poistettu. myClub ei tarjoa syvää menneisyyshistoriaa, joten
  lippu ei koskaan muuttanut haun laajuutta — se vain vaihtoi tulostettua sanaa.
  Haku on aina täyden nykylistan upsert.
