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
# (avoimet ilmoittautumiset) korvataan joka ajolla. --full / MYCLUB_FULL_SYNC=1
# on mukana yhdenmukaisuuden vuoksi; myClub näyttää saman nykylistan (ei tarjoa
# syvää menneisyyshistoriaa), joten alkutäyttö = ensimmäinen ajo.
FULL_SYNC = (os.environ.get("MYCLUB_FULL_SYNC", "0") != "0") or ("--full" in sys.argv)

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
        return r.text, r.url


# --------------------------------------------------------------------------- #
#  Osioiden jäsentäjät
# --------------------------------------------------------------------------- #
def parse_events(mc):
    """Tapahtumat: lista (data-events JSON) + tarkat ajat details-endpointista."""
    list_html, _ = mc.get("/flow/events?display_mode=list")
    save_raw("events", list_html)
    summaries = _data_events(list_html)
    if not summaries:
        return []
    ids = [str(e["id"]) for e in summaries]

    # Kaikki tarkat tiedot yhdellä pyynnöllä
    det = {}
    try:
        det_html, _ = mc.get("/flow/events/details?ids=" + ",".join(ids), xhr=True)
        dsoup = soup_of(det_html)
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
    html, _ = mc.get("/flow/notifications")
    save_raw("notifications", html)
    soup = soup_of(html)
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
        html, _ = mc.get(path)
        save_raw("invoices_%s" % status, html)
        soup = soup_of(html)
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
    html, _ = mc.get("/flow/courses")
    save_raw("courses", html)
    out = []
    for e in _data_events(html):
        out.append({
            "id": str(e.get("id", "")),
            "name": e.get("name", ""),
            "group": e.get("group", ""),
            "category": e.get("event_category", ""),
            "month": e.get("month", ""),
        })
    return out


# --------------------------------------------------------------------------- #
#  Tallennus: SQLite
# --------------------------------------------------------------------------- #
# Kertyvät taulut (events, notifications, invoices) upsertataan avaimella ->
# uudet lisätään, muuttuneet päivittyvät, vanhat säilyvät. Kurssit (avoimet
# ilmoittautumiset) korvataan joka ajolla. Skeemaversion vaihtuessa paikallinen
# kanta rakennetaan kerran uusiksi (auktoritatiivinen historia on D1:ssä).
SCHEMA_VERSION = 2

SCHEMA_SQL = """
CREATE TABLE events (event_id TEXT PRIMARY KEY, name TEXT, group_name TEXT,
                     category TEXT, venue TEXT, date TEXT, weekday TEXT, start TEXT,
                     end TEXT, spots TEXT, month TEXT, starts_at TEXT);
CREATE TABLE notifications (uid TEXT PRIMARY KEY, date TEXT, sender TEXT,
                            subject TEXT, body TEXT);
CREATE TABLE invoices (number TEXT PRIMARY KEY, status TEXT, due TEXT,
                       amount TEXT, raw TEXT);
CREATE TABLE courses (course_id TEXT, name TEXT, group_name TEXT, category TEXT, month TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def ensure_schema(con):
    c = con.cursor()
    ver = None
    try:
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        ver = int(row[0]) if row and str(row[0]).isdigit() else None
    except sqlite3.Error:
        ver = None
    if ver != SCHEMA_VERSION:
        for t in ("events", "notifications", "invoices", "courses", "meta"):
            c.execute("DROP TABLE IF EXISTS %s" % t)
        c.executescript(SCHEMA_SQL)
        c.execute("INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                  (str(SCHEMA_VERSION),))
        con.commit()


def save_db(con, data):
    c = con.cursor()
    for e in data["events"]:
        c.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (e["id"], e["name"], e["group"], e["category"], e["venue"],
                   e["date"], e["weekday"], e["start"], e["end"], e["spots"],
                   e["month"], e["starts_at"]))
    for n in data["notifications"]:
        c.execute("INSERT OR REPLACE INTO notifications VALUES (?,?,?,?,?)",
                  (n["uid"], n["date"], n["sender"], n["subject"], n["body"]))
    for i in data["invoices"]:
        if not i["number"]:
            continue  # ilman numeroa ei vakaata avainta -> ohitetaan
        c.execute("INSERT OR REPLACE INTO invoices VALUES (?,?,?,?,?)",
                  (i["number"], i["status"], i["due"], i["amount"], i["raw"]))
    c.execute("DELETE FROM courses")
    for co in data["courses"]:
        c.execute("INSERT INTO courses VALUES (?,?,?,?,?)",
                  (co["id"], co["name"], co["group"], co["category"], co["month"]))
    c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", ("last_run", data["fetched_at"]))
    c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", ("member", MEMBER_NAME))


def write_db(path, data):
    """Päivitä kanta yhtenä transaktiona (upsert; kanta säilyy). Virheessä
    edellinen data säilyy koskemattomana."""
    with closing(sqlite3.connect(path)) as con:
        ensure_schema(con)
        with con:
            save_db(con, data)


def load_all(con):
    """Lue koko kannan sisältö (kaikki kertynyt data) vientejä varten."""
    events = [{"id": r[0], "name": r[1], "group": r[2], "category": r[3], "venue": r[4],
               "date": r[5], "weekday": r[6], "start": r[7], "end": r[8], "spots": r[9],
               "month": r[10], "starts_at": r[11]}
              for r in con.execute(
                  "SELECT event_id,name,group_name,category,venue,date,weekday,start,"
                  "end,spots,month,starts_at FROM events ORDER BY date, start")]
    notifications = [{"uid": r[0], "date": r[1], "sender": r[2], "subject": r[3], "body": r[4]}
                     for r in con.execute(
                         "SELECT uid,date,sender,subject,body FROM notifications "
                         "ORDER BY date DESC")]
    invoices = [{"number": r[0], "status": r[1], "due": r[2], "amount": r[3], "raw": r[4]}
                for r in con.execute(
                    "SELECT number,status,due,amount,raw FROM invoices ORDER BY due")]
    courses = [{"id": r[0], "name": r[1], "group": r[2], "category": r[3], "month": r[4]}
               for r in con.execute(
                   "SELECT course_id,name,group_name,category,month FROM courses")]
    return {"events": events, "notifications": notifications,
            "invoices": invoices, "courses": courses}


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
    mode = "TÄYSHAKU" if FULL_SYNC else "normaali (kanta säilyy, upsert)"
    print("Kirjautuminen onnistui. Tila: %s\n" % mode)

    fetched_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    data = {"fetched_at": fetched_at, "member": MEMBER_NAME}

    print("Haetaan: tapahtumat")
    data["events"] = parse_events(mc)
    print("  tapahtumia=%d" % len(data["events"]))
    print("Haetaan: tiedotteet")
    data["notifications"] = parse_notifications(mc)
    print("  tiedotteita=%d" % len(data["notifications"]))
    print("Haetaan: laskut")
    data["invoices"] = parse_invoices(mc)
    print("  laskuja=%d" % len(data["invoices"]))
    print("Haetaan: ilmoittautumiset")
    data["courses"] = parse_courses(mc)
    print("  ilmoittautumisia=%d" % len(data["courses"]))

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
