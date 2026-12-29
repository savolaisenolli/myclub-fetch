#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hakee seuran jäsenen tiedot myClubista ja tallentaa ne paikallisesti. Toimii minkä
tahansa seuran myClub-sivustolla: seuran osoite annetaan ympäristömuuttujana.

Lähde: https://<seura>.myclub.fi (kirjautunut istunto)
Osiot:
  - Tapahtumat     lista /flow/events + tarkat ajat /flow/events/details?ids=...
  - Tiedotteet     /flow/notifications
  - Laskut         /flow/invoices (avoimet) + /flow/invoices/paid (maksetut)
  - Ilmoittautumiset /flow/courses

Rakenne:
  - schema.py   omistaa taulujen muodon (yksi paikka sarakkeille).
  - Myclub      hoitaa kirjautumisen ja tarjoaa get_soup / get_events -rajapinnan
                (hakee, tallentaa raa'an HTML:n ja jäsentää yhdessä paikassa).
  - SECTIONS    sitoo kunkin osion (parseri + taulu + rivimuunnokset) yhteen, ja
                koko putki (haku, tallennus, luku) iteroi sitä.

Kirjautuminen (Rails/Authlogic -tyylinen lomake member-subdomainilla):
  GET  /flow/login          -> authenticity_token (CSRF)
  POST /flow/user_session   kentät user_session[email], user_session[password], authenticity_token

Asetukset .env-tiedostosta / ympäristöstä: MYCLUB_BASE (seuran osoite),
MYCLUB_USERNAME, MYCLUB_PASSWORD, MYCLUB_MEMBER (valinnainen, otsikkoon).
Skripti ei koskaan tulosta salasanaa.

Tallennus:
  - myclub_data.db       (SQLite, kysele helposti)
  - export/myclub.json   (koko data JSONina)
  - export/kooste.md     (ihmisluettava kooste)
  - raw/<osio>.html      (raaka HTML, jos MYCLUB_DUMP_RAW=1; .gitignore)

Aja:  ./.venv/bin/python fetch_myclub.py
"""
import os
import re
import sys
import json
import html as htmllib
import hashlib
import sqlite3
import datetime as dt
from contextlib import closing

import requests
from bs4 import BeautifulSoup

import schema

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "myclub_data.db")
EXPORT_DIR = os.path.join(HERE, "export")
RAW_DIR = os.path.join(HERE, "raw")

DUMP_RAW = os.environ.get("MYCLUB_DUMP_RAW", "0") != "0"
# Seuran osoite ja jäsenen nimilabel asetetaan load_config():ssa.
BASE = ""
MEMBER_NAME = ""

# Kanta SÄILYY ajojen välissä: tapahtumat, tiedotteet ja laskut päivitetään
# (upsert) avaimella, vanhat säilyvät -> historia kertyy eteenpäin. Kurssit
# (avoimet ilmoittautumiset) korvataan joka ajolla. myClub näyttää saman
# nykylistan (ei tarjoa syvää menneisyyshistoriaa), joten alkutäyttö = 1. ajo.

WEEKDAYS_FI = ["Maanantai", "Tiistai", "Keskiviikko", "Torstai", "Perjantai",
               "Lauantai", "Sunnuntai"]


# --------------------------------------------------------------------------- #
#  Apurit
# --------------------------------------------------------------------------- #
def _read_env_file():
    env = {}
    p = os.path.join(HERE, ".env")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("MYCLUB_BASE", "MYCLUB_USERNAME", "MYCLUB_PASSWORD", "MYCLUB_MEMBER"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


def load_config():
    """Palauta (base, member, username, password) .env:stä / ympäristöstä."""
    env = _read_env_file()
    base = (env.get("MYCLUB_BASE") or "").rstrip("/")
    if not base:
        sys.exit("Aseta MYCLUB_BASE (esim. https://seura.myclub.fi). Ks. .env.example.")
    if not base.startswith("http"):
        base = "https://" + base
    user = env.get("MYCLUB_USERNAME")
    pw = env.get("MYCLUB_PASSWORD")
    if not user or not pw:
        sys.exit("Puuttuu MYCLUB_USERNAME / MYCLUB_PASSWORD. Ks. .env.example.")
    return base, env.get("MYCLUB_MEMBER", ""), user, pw


def clean(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def soup_of(html):
    return BeautifulSoup(html, "lxml")


def save_raw(name, html):
    if not DUMP_RAW:
        return
    os.makedirs(RAW_DIR, exist_ok=True)
    with open(os.path.join(RAW_DIR, "%s.html" % name), "w", encoding="utf-8") as fh:
        fh.write(html)


def _fi_to_iso(s, keep_time=True):
    """'15.12.2026 16:47' -> '2026-12-15 16:47';  '10.6.2026' -> '2026-06-10'."""
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})(?:\s+(\d{1,2})[:.](\d{2}))?", s or "")
    if not m:
        return s or ""
    iso = "%04d-%02d-%02d" % (int(m.group(3)), int(m.group(2)), int(m.group(1)))
    if keep_time and m.group(4):
        iso += " %02d:%02d" % (int(m.group(4)), int(m.group(5)))
    return iso


def _data_events(html):
    """Poimi <div ... data-events="[...]"> JSON (tapahtumat/ilmoittautumiset)."""
    m = re.search(r'data-events="(.*?)"(?=\s|>)', html, re.S)
    if not m:
        return []
    try:
        return json.loads(htmllib.unescape(m.group(1)))
    except Exception:
        return []


# --------------------------------------------------------------------------- #
#  Kirjautuminen + haku
# --------------------------------------------------------------------------- #
class Myclub:
    """Kirjautunut istunto. get_soup / get_events hakevat, tallentavat raa'an
    HTML:n (jos MYCLUB_DUMP_RAW) ja jäsentävät — yhdessä paikassa."""

    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": "myClubFetch/1.0 (local script)",
            "Accept-Language": "fi,en;q=0.8",
        })

    def _csrf(self, html):
        soup = soup_of(html)
        inp = soup.select_one('input[name="authenticity_token"]')
        if inp and inp.get("value"):
            return inp["value"]
        meta = soup.select_one('meta[name="csrf-token"]')
        if meta and meta.get("content"):
            return meta["content"]
        return None

    def login(self, email, pw):
        r = self.s.get(BASE + "/flow/login", timeout=30)
        r.raise_for_status()
        token = self._csrf(r.text)
        if not token:
            sys.exit("Ei saatu authenticity_tokenia myClubin login-sivulta.")
        self.s.post(
            BASE + "/flow/user_session",
            data={
                "authenticity_token": token,
                "user_session[email]": email,
                "user_session[password]": pw,
                "button": "",
            },
            headers={"Referer": BASE + "/flow/login"},
            timeout=30,
        )
        chk = self.s.get(BASE + "/flow/", timeout=30)
        if "/flow/login" in chk.url or 'name="user_session[password]"' in chk.text:
            sys.exit("Kirjautuminen myClubiin epäonnistui. Tarkista tunnukset .env-tiedostossa.")

    def get(self, path, xhr=False):
        url = path if path.startswith("http") else (BASE + path)
        headers = {"X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/flow/events"} if xhr else {}
        r = self.s.get(url, timeout=60, headers=headers)
        r.raise_for_status()
        return r.text

    def get_soup(self, path, name=None, xhr=False):
        """Hae polku, tallenna raaka HTML (jos name annettu) ja jäsennä soupiksi."""
        html = self.get(path, xhr=xhr)
        if name:
            save_raw(name, html)
        return soup_of(html)

    def get_events(self, path, name=None):
        """Hae polku, tallenna raaka HTML (jos name) ja poimi data-events JSON."""
        html = self.get(path)
        if name:
            save_raw(name, html)
        return _data_events(html)


# --------------------------------------------------------------------------- #
#  Osioiden jäsentäjät
# --------------------------------------------------------------------------- #
def parse_events(mc):
    """Tapahtumat: lista (data-events JSON) + tarkat ajat details-endpointista."""
    summaries = mc.get_events("/flow/events?display_mode=list", name="events")
    if not summaries:
        return []
    ids = [str(e["id"]) for e in summaries]

    # Kaikki tarkat tiedot yhdellä pyynnöllä
    det = {}
    try:
        dsoup = mc.get_soup("/flow/events/details?ids=" + ",".join(ids), xhr=True)
        for ev in dsoup.select(".event[data-event-id]"):
            eid = ev.get("data-event-id")
            day = clean(ev.select_one(".day").get_text()) if ev.select_one(".day") else ""
            tm = clean(ev.select_one(".time").get_text()) if ev.select_one(".time") else ""
            qa = ev.select_one(".queue-amount")
            venue_el = ev.select_one(".event-venue-name")
            det[eid] = {
                "starts_at": ev.get("data-starts-at", ""),
                "day": day,
                "time": tm,
                "spots": clean(qa.get_text()) if qa else "",
                "venue": clean(venue_el.get_text()) if venue_el else "",
            }
    except Exception:
        det = {}

    out = []
    for e in summaries:
        eid = str(e["id"])
        d = det.get(eid, {})
        year = (e.get("month") or "")[:4]
        date = ""
        weekday = ""
        start = ""
        end = ""
        # Päivä .day-tekstistä ("ma 21.12.") + vuosi kuukausikentästä
        md = re.search(r"(\d{1,2})\.(\d{1,2})\.", d.get("day", ""))
        if md and year.isdigit():
            try:
                dd = dt.date(int(year), int(md.group(2)), int(md.group(1)))
                date = dd.isoformat()
                weekday = WEEKDAYS_FI[dd.weekday()]
            except ValueError:
                pass
        tm = d.get("time", "")
        if "-" in tm:
            start, end = [clean(x) for x in tm.split("-", 1)]
        elif tm:
            start = tm
        out.append({
            "id": eid,
            "name": e.get("name", ""),
            "group": e.get("group", ""),
            "category": e.get("event_category", ""),
            "venue": d.get("venue", "") or e.get("venue", ""),
            "date": date,
            "weekday": weekday,
            "start": start,
            "end": end,
            "spots": d.get("spots", ""),
            "month": e.get("month", ""),
            "starts_at": d.get("starts_at", ""),
        })
    # uusin ensin on kalenterille huono; lajitellaan aikajärjestykseen (varhaisin ensin)
    out.sort(key=lambda x: (x["date"] or "9999", x["start"] or ""))
    return out


def parse_notifications(mc):
    soup = mc.get_soup("/flow/notifications", name="notifications")
    out = []
    for n in soup.select(".notification"):
        subj_el = n.select_one(".notification-subject")
        body_el = n.select_one(".notification-content")
        subject = clean(subj_el.get_text(" ")) if subj_el else ""
        body = clean(body_el.get_text("\n")) if body_el else ""
        full = clean(n.get_text(" "))
        dm = re.search(r"(\d{1,2}\.\d{1,2}\.\d{4})(?:\s+(\d{1,2}[:.]\d{2}))?", full)
        date = ""
        if dm:
            date = dm.group(1) + (" " + dm.group(2) if dm.group(2) else "")
        # Lähettäjä = alun teksti (aikaleiman jälkeen) ennen otsikkoa
        head = n.select_one(".d-flex")
        sender = ""
        if head:
            ht = clean(head.get_text(" "))
            ht = re.sub(r"^\s*\d{1,2}\.\d{1,2}\.\d{4}\s*\d{0,2}[:.]?\d{0,2}\s*", "", ht)
            sender = ht
        iso = _fi_to_iso(date)
        body = body[:8000]
        # Tiedotteilla ei ole vakaata id:tä -> johdetaan avain sisällöstä.
        uid = hashlib.sha1(
            ("%s|%s|%s" % (iso, subject, body[:200])).encode("utf-8")).hexdigest()[:16]
        out.append({"uid": uid, "date": iso, "sender": sender,
                    "subject": subject, "body": body})
    out.sort(key=lambda r: r["date"] or "0000", reverse=True)
    return out


def parse_invoices(mc):
    out = []
    for status, path in [("avoin", "/flow/invoices"), ("maksettu", "/flow/invoices/paid")]:
        soup = mc.get_soup(path, name="invoices_%s" % status)
        tbl = soup.select_one("table")
        if not tbl:
            continue
        heads = [clean(th.get_text(" ")) for th in tbl.select("thead th")]
        for tr in tbl.select("tbody tr"):
            vals = [clean(td.get_text(" ")) for td in tr.select("td")]
            if not any(vals):
                continue
            row = dict(zip(heads, vals)) if heads else {}
            out.append({
                "status": status,
                "number": row.get("No.", "") or (vals[0] if vals else ""),
                "due": _fi_to_iso(row.get("Eräpäivä", ""), keep_time=False),
                "amount": row.get("Maksuerä", "") or row.get("Summa", ""),
                "raw": " | ".join(vals),
            })
    return out


def parse_courses(mc):
    out = []
    for e in mc.get_events("/flow/courses", name="courses"):
        out.append({
            "id": str(e.get("id", "")),
            "name": e.get("name", ""),
            "group": e.get("group", ""),
            "category": e.get("event_category", ""),
            "month": e.get("month", ""),
        })
    return out


# --------------------------------------------------------------------------- #
#  Osiorekisteri: parseri + taulu + rivimuunnokset yhdessä paikassa
# --------------------------------------------------------------------------- #
# Uusi osio lisätään hakuun, tallennukseen ja lukuun lisäämällä yksi Section
# tähän listaan (Markdown-näkymä write_markdown on oma, tahallaan epäsäännöllinen
# moduulinsa, eikä kuulu rekisteriin).
class Section:
    def __init__(self, key, table, label, parse, to_row, from_row,
                 order=None, keep=None):
        self.key = key          # avain data-dictissä (ja Markdownissa)
        self.table = table      # schema-taulun nimi
        self.label = label      # tulostusnimi lokiin
        self.parse = parse      # (mc) -> tietuelista
        self.to_row = to_row    # (record) -> {sarake: arvo}
        self.from_row = from_row  # ({sarake: arvo}) -> record
        self.order = order      # SELECTin ORDER BY luettaessa
        self.keep = keep        # valinnainen: (record) -> bool (ohita jos False)


SECTIONS = [
    Section(
        "events", "events", "tapahtumat",
        parse=lambda mc: parse_events(mc),
        to_row=lambda e: {"event_id": e["id"], "name": e["name"],
                          "group_name": e["group"], "category": e["category"],
                          "venue": e["venue"], "date": e["date"], "weekday": e["weekday"],
                          "start": e["start"], "end": e["end"], "spots": e["spots"],
                          "month": e["month"], "starts_at": e["starts_at"]},
        from_row=lambda r: {"id": r["event_id"], "name": r["name"],
                            "group": r["group_name"], "category": r["category"],
                            "venue": r["venue"], "date": r["date"], "weekday": r["weekday"],
                            "start": r["start"], "end": r["end"], "spots": r["spots"],
                            "month": r["month"], "starts_at": r["starts_at"]},
        order="date, start"),
    Section(
        "notifications", "notifications", "tiedotteet",
        parse=lambda mc: parse_notifications(mc),
        to_row=lambda n: {"uid": n["uid"], "date": n["date"], "sender": n["sender"],
                          "subject": n["subject"], "body": n["body"]},
        from_row=lambda r: {"uid": r["uid"], "date": r["date"], "sender": r["sender"],
                            "subject": r["subject"], "body": r["body"]},
        order="date DESC"),
    Section(
        "invoices", "invoices", "laskut",
        parse=lambda mc: parse_invoices(mc),
        keep=lambda i: bool(i["number"]),  # ilman numeroa ei vakaata avainta
        to_row=lambda i: {"number": i["number"], "status": i["status"], "due": i["due"],
                          "amount": i["amount"], "raw": i["raw"]},
        from_row=lambda r: {"number": r["number"], "status": r["status"], "due": r["due"],
                            "amount": r["amount"], "raw": r["raw"]},
        order="due"),
    Section(
        "courses", "courses", "ilmoittautumiset",
        parse=lambda mc: parse_courses(mc),
        to_row=lambda co: {"course_id": co["id"], "name": co["name"],
                           "group_name": co["group"], "category": co["category"],
                           "month": co["month"]},
        from_row=lambda r: {"id": r["course_id"], "name": r["name"],
                            "group": r["group_name"], "category": r["category"],
                            "month": r["month"]}),
]


# --------------------------------------------------------------------------- #
#  Tallennus: SQLite  (kanta SÄILYY ajojen välissä; skeema schema.py:ssä)
# --------------------------------------------------------------------------- #
def ensure_schema(con):
    """Luo taulut jos puuttuvat. Jos skeemaversio on vanha/puuttuu, rakennetaan
    kanta uusiksi (kertaluonteisesti). Taulut tulevat schema.py:stä."""
    c = con.cursor()
    ver = None
    try:
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        ver = int(row[0]) if row and str(row[0]).isdigit() else None
    except sqlite3.Error:
        ver = None
    if ver != schema.SCHEMA_VERSION:
        for name in schema.INSERT_ORDER:
            c.execute("DROP TABLE IF EXISTS %s" % name)
        c.executescript(schema.create_sql())
        c.execute(schema.TABLE["meta"].insert_sql(),
                  schema.TABLE["meta"].row({"key": "schema_version",
                                            "value": str(schema.SCHEMA_VERSION)}))
        con.commit()


def save_db(con, data):
    c = con.cursor()
    for s in SECTIONS:
        t = schema.TABLE[s.table]
        if t.mode == "replace":
            c.execute("DELETE FROM %s" % s.table)
        for rec in data[s.key]:
            if s.keep and not s.keep(rec):
                continue
            c.execute(t.insert_sql(), t.row(s.to_row(rec)))
    meta = schema.TABLE["meta"]
    c.execute(meta.insert_sql(), meta.row({"key": "last_run", "value": data["fetched_at"]}))
    c.execute(meta.insert_sql(), meta.row({"key": "member", "value": MEMBER_NAME}))


def write_db(path, data):
    """Päivitä kanta yhtenä transaktiona (upsert; kanta säilyy). Virheessä
    edellinen data säilyy koskemattomana."""
    with closing(sqlite3.connect(path)) as con:
        ensure_schema(con)
        with con:
            save_db(con, data)


def load_all(con):
    """Lue koko kannan sisältö (kaikki kertynyt data) vientejä varten."""
    out = {}
    for s in SECTIONS:
        t = schema.TABLE[s.table]
        rows = con.execute(t.select_sql(order=s.order)).fetchall()
        out[s.key] = [s.from_row(dict(zip(t.columns, r))) for r in rows]
    return out


# --------------------------------------------------------------------------- #
#  Tallennus: Markdown
# --------------------------------------------------------------------------- #
def write_markdown(data):
    otsikko = ("%s — myClub-kooste" % MEMBER_NAME) if MEMBER_NAME else "myClub-kooste"
    L = ["# %s" % otsikko, "",
         "_Haettu: %s_" % data["fetched_at"], ""]

    L.append("## Avoimet laskut")
    avoimet = [i for i in data["invoices"] if i["status"] == "avoin"]
    if avoimet:
        for i in avoimet:
            L.append("- **%s** eräpäivä %s — %s" % (i["number"], i["due"], i["amount"]))
    else:
        L.append("_Ei avoimia laskuja._")
    L.append("")

    L.append("## Tulevat tapahtumat")
    today = dt.date.today().isoformat()
    tulevat = [e for e in data["events"] if e["date"] >= today]
    if tulevat:
        for e in tulevat[:40]:
            when = "%s %s" % (e["date"], e["start"])
            extra = " · ".join(x for x in (e["group"], e["venue"]) if x)
            L.append("- **%s** %s — %s%s" % (when, e["start"] + ("–" + e["end"] if e["end"] else ""),
                                             e["name"], (" (%s)" % extra if extra else "")))
    else:
        L.append("_Ei tulevia tapahtumia._")
    L.append("")

    L.append("## Avoimet ilmoittautumiset")
    if data["courses"]:
        for co in data["courses"]:
            L.append("- %s (%s)" % (co["name"], co["group"] or co["category"]))
    else:
        L.append("_Ei avoimia ilmoittautumisia._")
    L.append("")

    L.append("## Tiedotteet")
    if data["notifications"]:
        for n in data["notifications"]:
            L.append("")
            L.append("### %s" % (n["subject"] or "(ei otsikkoa)"))
            meta = " · ".join(x for x in (n["sender"], n["date"]) if x)
            if meta:
                L.append("_%s_" % meta)
            if n["body"]:
                L.append("")
                L.append(n["body"])
    else:
        L.append("_Ei tiedotteita._")
    L.append("")

    os.makedirs(EXPORT_DIR, exist_ok=True)
    path = os.path.join(EXPORT_DIR, "kooste.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L))
    return path


# --------------------------------------------------------------------------- #
#  Pääohjelma
# --------------------------------------------------------------------------- #
def main():
    global BASE, MEMBER_NAME
    BASE, MEMBER_NAME, user, pw = load_config()
    mc = Myclub()
    print("Kirjaudutaan myClubiin...")
    mc.login(user, pw)
    print("Kirjautuminen onnistui. Tila: normaali (kanta säilyy, upsert)\n")

    fetched_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    data = {"fetched_at": fetched_at, "member": MEMBER_NAME}

    for s in SECTIONS:
        print("Haetaan: %s" % s.label)
        data[s.key] = s.parse(mc)
        print("  %s=%d" % (s.label, len(data[s.key])))

    # Tallennus (upsert yhtenä transaktiona; kanta säilyy, virheessä ei muuteta).
    os.makedirs(EXPORT_DIR, exist_ok=True)
    write_db(DB_PATH, data)
    print("\nPäivitetty: %s" % DB_PATH)

    # Viennit koko kannan sisällöstä (ei vain tämän ajon uusista riveistä).
    with closing(sqlite3.connect(DB_PATH)) as con:
        full = load_all(con)
    full["fetched_at"] = fetched_at
    full["member"] = MEMBER_NAME
    with open(os.path.join(EXPORT_DIR, "myclub.json"), "w", encoding="utf-8") as fh:
        json.dump(full, fh, ensure_ascii=False, indent=2)
    print("Tallennettu: %s" % os.path.join(EXPORT_DIR, "myclub.json"))
    p = write_markdown(full)
    print("Tallennettu: %s" % p)
    print("\nValmis.")


if __name__ == "__main__":
    try:
        main()
    except (requests.RequestException, ValueError, sqlite3.Error):
        sys.exit("myClub-haku tai tallennus epäonnistui. Tarkista yhteys ja asetukset.")
