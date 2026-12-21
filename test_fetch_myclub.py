import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import fetch_myclub


def _event(eid, name="Treeni"):
    return {"id": eid, "name": name, "group": "Ryhmä A", "category": "training",
            "venue": "Sali", "date": "2026-12-20", "weekday": "Lauantai",
            "start": "10:00", "end": "11:00", "spots": "", "month": "2026-12",
            "starts_at": "1766000000"}


def _invoice(number, status="avoin"):
    return {"status": status, "number": number, "due": "2026-12-31",
            "amount": "50 €", "raw": "x"}


def _data(events=None, notifications=None, invoices=None, courses=None):
    return {"fetched_at": "t", "member": "Testi",
            "events": events or [], "notifications": notifications or [],
            "invoices": invoices or [], "courses": courses or []}


class PersistTests(unittest.TestCase):
    def test_events_accumulate(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "m.db")
            fetch_myclub.write_db(db, _data(events=[_event("1")]))
            fetch_myclub.write_db(db, _data(events=[_event("2")]))
            with closing(sqlite3.connect(db)) as con:
                ids = {r[0] for r in con.execute("SELECT event_id FROM events")}
            self.assertEqual(ids, {"1", "2"})  # vanha säilyi

    def test_failed_write_preserves_previous(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "m.db")
            fetch_myclub.write_db(db, _data(events=[_event("1")]))
            orig = fetch_myclub.save_db

            def boom(con, data):
                raise sqlite3.OperationalError("boom")
            fetch_myclub.save_db = boom
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    fetch_myclub.write_db(db, _data(events=[_event("2")]))
            finally:
                fetch_myclub.save_db = orig
            with closing(sqlite3.connect(db)) as con:
                ids = {r[0] for r in con.execute("SELECT event_id FROM events")}
            self.assertEqual(ids, {"1"})

    def test_invoice_status_upserts_by_number(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "m.db")
            fetch_myclub.write_db(db, _data(invoices=[_invoice("100", "avoin")]))
            fetch_myclub.write_db(db, _data(invoices=[_invoice("100", "maksettu")]))
            with closing(sqlite3.connect(db)) as con:
                rows = con.execute("SELECT number,status FROM invoices").fetchall()
            self.assertEqual(rows, [("100", "maksettu")])  # yksi rivi, päivittyi

    def test_courses_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            db = str(Path(folder) / "m.db")
            c1 = {"id": "9", "name": "Kurssi A", "group": "", "category": "", "month": "2026-12"}
            fetch_myclub.write_db(db, _data(courses=[c1]))
            c2 = {"id": "8", "name": "Kurssi B", "group": "", "category": "", "month": "2026-12"}
            fetch_myclub.write_db(db, _data(courses=[c2]))
            with closing(sqlite3.connect(db)) as con:
                ids = {r[0] for r in con.execute("SELECT course_id FROM courses")}
            self.assertEqual(ids, {"8"})  # korvattu, ei kertyvä


if __name__ == "__main__":
    unittest.main()
