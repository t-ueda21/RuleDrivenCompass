"""Loopback HTTP endpoint for the booking acceptance test."""

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler

from .store import SlotAlreadyReserved, insert_active


def reserve(database, request):
    return insert_active(database, request["equipment_id"], request["slot_id"])


class BookingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/bookings":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        try:
            booking_id = reserve(self.server.database, request)
            status, response = HTTPStatus.CREATED, {"booking_id": booking_id}
        except SlotAlreadyReserved:
            status, response = HTTPStatus.CONFLICT, {"error": "slot_already_reserved"}
        body = json.dumps(response).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
