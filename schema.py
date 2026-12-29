# -*- coding: utf-8 -*-
"""
Kannan skeeman YKSI omistaja.

Taulujen sarakkeet, tyypit, avaimet ja päivitystapa määritellään tässä KERRAN.
fetch_myclub.py (luonti, tallennus, luku) ja upload_d1.py (D1-vienti) johtavat
kaikki CREATE-, INSERT- ja SELECT-lauseensa näistä määrittelyistä. Siten uusi
sarake lisätään vain yhteen paikkaan, eikä positionaalisia "(?,?,...)"-bugeja
synny, kun INSERTin arvot kootaan aina sarakelistan järjestyksessä.

Päivitystapa (mode):
  "upsert"  -> INSERT OR REPLACE (avaimella): uudet lisätään, vanhat säilyvät.
  "replace" -> rivit tyhjennetään ja kirjoitetaan tuoreina joka ajolla.
"""

SCHEMA_VERSION = 2  # Sama kuin ennen keskitystä: sarakkeet eivät muutu.


class Table:
    """Yhden taulun muoto: sarakkeet (nimi + tyyppi), pääavain ja päivitystapa."""

    def __init__(self, name, cols, pk=(), mode="replace"):
        self.name = name
        self.cols = list(cols)       # [(column_name, sql_type), ...]
        self.pk = list(pk)           # [column_name, ...]
        self.mode = mode             # "upsert" | "replace"

    @property
    def columns(self):
        return [c for c, _ in self.cols]

    def create_sql(self):
        defs = ["%s %s" % (c, t) for c, t in self.cols]
        if self.pk:
            defs.append("PRIMARY KEY (%s)" % ", ".join(self.pk))
        return "CREATE TABLE %s (%s);" % (self.name, ", ".join(defs))

    def insert_sql(self):
        verb = "INSERT OR REPLACE INTO" if self.mode == "upsert" else "INSERT INTO"
        ph = ",".join("?" * len(self.columns))
        return "%s %s (%s) VALUES (%s)" % (
            verb, self.name, ",".join(self.columns), ph)

    def select_sql(self, where=None, order=None):
        sql = "SELECT %s FROM %s" % (",".join(self.columns), self.name)
        if where:
            sql += " WHERE %s" % where
        if order:
            sql += " ORDER BY %s" % order
        return sql

    def row(self, values):
        """Arvodictistä (sarake -> arvo) monikko sarakejärjestyksessä.
        Puuttuva sarake nostaa KeyErrorin heti — ei hiljaista väärää järjestystä."""
        return tuple(values[c] for c in self.columns)


# Taulut INSERT-järjestyksessä (sama kuin aiemmin).
TABLES = [
    Table("events",
          [("event_id", "TEXT"), ("name", "TEXT"), ("group_name", "TEXT"),
           ("category", "TEXT"), ("venue", "TEXT"), ("date", "TEXT"),
           ("weekday", "TEXT"), ("start", "TEXT"), ("end", "TEXT"),
           ("spots", "TEXT"), ("month", "TEXT"), ("starts_at", "TEXT")],
          pk=["event_id"], mode="upsert"),
    Table("notifications",
          [("uid", "TEXT"), ("date", "TEXT"), ("sender", "TEXT"),
           ("subject", "TEXT"), ("body", "TEXT")],
          pk=["uid"], mode="upsert"),
    Table("invoices",
          [("number", "TEXT"), ("status", "TEXT"), ("due", "TEXT"),
           ("amount", "TEXT"), ("raw", "TEXT")],
          pk=["number"], mode="upsert"),
    Table("courses",
          [("course_id", "TEXT"), ("name", "TEXT"), ("group_name", "TEXT"),
           ("category", "TEXT"), ("month", "TEXT")],
          mode="replace"),
    Table("meta",
          [("key", "TEXT"), ("value", "TEXT")],
          pk=["key"], mode="upsert"),
]

TABLE = {t.name: t for t in TABLES}

UPSERT_TABLES = {t.name for t in TABLES if t.mode == "upsert"}
REPLACE_TABLES = [t.name for t in TABLES if t.mode == "replace"]
INSERT_ORDER = [t.name for t in TABLES]


def create_sql():
    """CREATE TABLE -skripti kaikille tauluille."""
    return "\n".join(t.create_sql() for t in TABLES)


def drop_create_sql():
    """DROP + CREATE kaikille tauluille (skeeman kertaluontoinen uudelleenrakennus)."""
    drops = "\n".join("DROP TABLE IF EXISTS %s;" % t.name for t in TABLES)
    return drops + "\n" + create_sql()
