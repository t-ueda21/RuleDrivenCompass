"""Run the unmodified IF-01 contract over loopback HTTP and read the SQLite file independently."""

import json
import os
import sqlite3
from contextlib import closing
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from src.booking import BookingHandler


def prepare(database):
    with closing(sqlite3.connect(database)) as connection:
        connection.executescript("""
            CREATE TABLE equipment (id INTEGER PRIMARY KEY);
            CREATE TABLE slots (id INTEGER PRIMARY KEY);
            CREATE TABLE bookings (
                id INTEGER PRIMARY KEY,
                equipment_id INTEGER NOT NULL REFERENCES equipment(id),
                slot_id INTEGER NOT NULL REFERENCES slots(id),
                status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'cancelled'))
            );
            CREATE UNIQUE INDEX active_slot ON bookings(equipment_id, slot_id) WHERE status='active';
            INSERT INTO equipment VALUES (17);
            INSERT INTO slots VALUES (3);
        """)


def active_bookings(database):
    with closing(sqlite3.connect(database)) as connection:
        return connection.execute(
            "SELECT id, equipment_id, slot_id FROM bookings WHERE status='active' ORDER BY id"
        ).fetchall()


def submit(address):
    with closing(HTTPConnection(*address, timeout=5)) as client:
        client.request("POST", "/bookings", json.dumps({"equipment_id": 17, "slot_id": 3}),
                       {"Content-Type": "application/json"})
        response = client.getresponse()
        return response.status, json.load(response)


def main():
    with TemporaryDirectory() as tmp:
        database = Path(tmp) / "booking.sqlite3"
        prepare(database)
        with HTTPServer(("127.0.0.1", 0), BookingHandler) as server:
            server.database = database
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            thread.start()
            try:
                initial = active_bookings(database)
                created, receipt = submit(server.server_address)
                before_replay = active_bookings(database)
                replay, error = submit(server.server_address)
                after_replay = active_bookings(database)
            finally:
                server.shutdown()
                thread.join()
    booking_id = receipt.get("booking_id")
    retained = [row[0] for row in after_replay]
    print(f"POST /bookings equipment_id=17 slot_id=3: {created} {receipt}")
    print(f"POST /bookings equipment_id=17 slot_id=3: {replay} {error}")
    print(f"SQLite active rows: initial={initial}, before_replay={before_replay}, after_replay={after_replay}")
    actual = (f"初回送信 HTTP {created}（予約ID {booking_id}）、再送 HTTP {replay}、"
              f"有効予約{len(after_replay)}件（予約ID {', '.join(map(str, retained))}）")
    print("RDC-OBSERVATION " + json.dumps({
        "run": os.environ["RDC_RUN_ID"], "case": os.environ["RDC_CASE_ID"], "actual": actual,
    }))
    correct = (initial == [] and created == 201 and type(booking_id) is int and replay == 409
               and before_replay == after_replay == [(booking_id, 17, 3)])
    return 0 if correct else 1


if __name__ == "__main__":
    raise SystemExit(main())
