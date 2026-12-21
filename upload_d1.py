#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
(Valinnainen) Vie paikallisen myclub_data.db:n sisällön Cloudflare D1
-tietokantaan REST-API:lla. Ajetaan fetch_myclub.py:n jälkeen.

Valinnainen lisä: jos et käytä Cloudflare D1:tä, voit jättää tämän pois
(vaihe ohitetaan, kun Cloudflare-muuttujat puuttuvat).

Ympäristömuuttujat:
  CLOUDFLARE_ACCOUNT_ID   Cloudflare-tilin id
  CLOUDFLARE_API_TOKEN    API-token, jolla on D1:n muokkausoikeus
  D1_DATABASE_ID          D1-tietokannan uuid

Jokainen ajo rakentaa taulut uudelleen (tuorein tilannekuva korvaa edellisen).
"""
import os
import sys
import sqlite3

import requests

ACCOUNT = os.environ.get("CLOUDFLARE_ACCOUNT_ID")
TOKEN = os.environ.get("CLOUDFLARE_API_TOKEN")
DB_ID = os.environ.get("D1_DATABASE_ID")
HERE = os.path.dirname(os.path.abspath(__file__))
LOCAL_DB = os.path.join(HERE, "myclub_data.db")

if not (ACCOUNT and TOKEN and DB_ID):
    print("Cloudflare-muuttujia ei ole asetettu — D1-vienti ohitetaan.")
    sys.exit(0)

API = ("https://api.cloudflare.com/client/v4/accounts/%s/d1/database/%s/query"
       % (ACCOUNT, DB_ID))
HEADERS = {"Authorization": "Bearer %s" % TOKEN, "Content-Type": "application/json"}

# Sama skeema kuin paikallisessa kannassa; joka ajo aloittaa puhtaalta.
SCHEMA = """
DROP TABLE IF EXISTS events;
DROP TABLE IF EXISTS notifications;
DROP TABLE IF EXISTS invoices;
DROP TABLE IF EXISTS courses;
DROP TABLE IF EXISTS meta;
CREATE TABLE events (event_id TEXT, name TEXT, group_name TEXT, category TEXT, venue TEXT, date TEXT, weekday TEXT, start TEXT, end TEXT, spots TEXT, month TEXT, starts_at TEXT);
CREATE TABLE notifications (date TEXT, sender TEXT, subject TEXT, body TEXT);
CREATE TABLE invoices (status TEXT, number TEXT, due TEXT, amount TEXT, raw TEXT);
CREATE TABLE courses (course_id TEXT, name TEXT, group_name TEXT, category TEXT, month TEXT);
CREATE TABLE meta (key TEXT, value TEXT);
"""


def d1(sql, params=None):
    r = requests.post(API, headers=HEADERS,
                      json={"sql": sql, "params": params or []}, timeout=120)
    try:
        j = r.json()
    except ValueError:
        sys.exit("D1 ei palauttanut JSONia (HTTP %s)." % r.status_code)
    if not j.get("success"):
        sys.exit("D1-virhe: %s" % j.get("errors"))
    return j


def insert_table(con, table):
    cur = con.execute("SELECT * FROM %s" % table)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    if not rows:
        return 0
    placeholder = "(" + ",".join("?" * len(cols)) + ")"
    # D1 sallii enintään ~100 sidottua muuttujaa per kysely -> rajaa rivimäärä.
    max_rows = max(1, 100 // len(cols))
    total = 0
    batch, size = [], 0

    def flush():
        nonlocal batch, size, total
        if not batch:
            return
        sql = ("INSERT INTO %s (%s) VALUES %s"
               % (table, ",".join(cols), ",".join([placeholder] * len(batch))))
        params = []
        for r in batch:
            params.extend(r)
        d1(sql, params)
        total += len(batch)
        batch, size = [], 0

    for row in rows:
        row = list(row)
        batch.append(row)
        size += sum(len(str(x)) for x in row)
        if len(batch) >= max_rows or size >= 45000:
            flush()
    flush()
    return total


def main():
    if not os.path.exists(LOCAL_DB):
        sys.exit("Ei löydy %s — aja ensin fetch_myclub.py." % LOCAL_DB)
    con = sqlite3.connect(LOCAL_DB)
    print("Rakennetaan D1-skeema...")
    d1(SCHEMA)
    for t in ["events", "notifications", "invoices", "courses", "meta"]:
        n = insert_table(con, t)
        print("  %-14s %d riviä" % (t, n))
    con.close()
    print("Valmis — data viety D1:een.")


if __name__ == "__main__":
    main()
