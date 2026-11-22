"""SQLite reservation store for the IF-01 acceptance example."""

import sqlite3
from contextlib import closing


class SlotAlreadyReserved(Exception):
    pass


def insert_active(database, equipment_id, slot_id):
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            saved = connection.execute(
                """INSERT INTO bookings(equipment_id, slot_id) VALUES (?, ?)
                   ON CONFLICT(equipment_id, slot_id) WHERE status = 'active' DO NOTHING""",
                (equipment_id, slot_id),
            )
            if not saved.rowcount:
                raise SlotAlreadyReserved
            return saved.lastrowid
