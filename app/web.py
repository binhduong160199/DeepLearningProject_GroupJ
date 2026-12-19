"""Run the browser presentation demo on a loopback address."""

import argparse
import json
import os
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import psycopg
from dotenv import load_dotenv

from app import fixtures
from app.agents.coordinator import Coordinator
from app.agents.intake import ModelIntake
from app.agents.validator import validate
from app.local_demo import DEMO_TRIPS, DESTINATIONS, integrated_graph
from app.memory.preferences import MemoryPreferences, PostgresPreferences
from app.memory.sessions import SessionStore, StaleSession
from app.model_client import ModelClient, ModelError
from app.observability import configure_tracing
from app.service import TravelAssistant

ASSETS = Path(__file__).with_name("web_static")
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/lisbon.jpg": ("lisbon.jpg", "image/jpeg"),
}
COOKIE_NAME = "groupj_traveler"


class DemoServer(ThreadingHTTPServer):
    def __init__(self, port: int, assistant: TravelAssistant, model: str, store: str):
        super().__init__(("127.0.0.1", port), DemoHandler)
        self.assistant = assistant
        self.config = {
            "model": model,
            "memory": store,
            "travel_data": "fixture",
            "demo_trips": list(DEMO_TRIPS.values()),
        }
        self.allowed_hosts = {f"{host}:{self.server_port}" for host in ("127.0.0.1", "localhost")}


class DemoHandler(BaseHTTPRequestHandler):
    server: DemoServer

    def send_content(self, status, content, content_type, cookie=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, value, cookie=None):
        self.send_content(status, json.dumps(value).encode("utf-8"), "application/json", cookie)

    def local_request(self):
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        if host not in self.server.allowed_hosts or (origin is not None and origin != f"http://{host}"):
            self.send_json(HTTPStatus.FORBIDDEN, {"error": "Open the demo at its local address."})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        if self.path == "/api/config":
            self.send_json(HTTPStatus.OK, self.server.config)
        elif self.path in FILES:
            name, content_type = FILES[self.path]
            self.send_content(HTTPStatus.OK, (ASSETS / name).read_bytes(), content_type)
        else:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Page not found."})

    def traveler(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
            return UUID(cookies[COOKIE_NAME].value), None
        except (CookieError, KeyError, ValueError):
            traveler = uuid4()
            cookie = f"{COOKIE_NAME}={traveler}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Strict"
            return traveler, cookie

    def do_POST(self):
        if not self.local_request():
            return
        if self.path != "/api/chat":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Page not found."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16000 or self.headers.get_content_type() != "application/json":
                raise ValueError
            body = json.loads(self.rfile.read(size))
            message = body["message"]
            session = str(UUID(body["session_id"]))
            if not isinstance(message, str) or not 0 < len(message.strip()) <= 2000:
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Enter a message between 1 and 2000 characters."})
            return

        traveler, cookie = self.traveler()
        try:
            turn = self.server.assistant.handle_turn(f"web-{traveler}", session, message)
        except (ModelError, TimeoutError) as error:
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(error)}, cookie)
            return
        except StaleSession as error:
            self.send_json(HTTPStatus.CONFLICT, {"error": str(error)}, cookie)
            return
        except psycopg.Error:
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "The preference store is temporarily unavailable."}, cookie)
            return

        self.send_json(HTTPStatus.OK, {
            "message": turn.message,
            "preference_saved": turn.preference_saved,
            "trip": turn.trip.model_dump(mode="json") if turn.trip else None,
            "itinerary": turn.itinerary.model_dump(mode="json") if turn.itinerary else None,
            "local_plan": turn.local_plan.model_dump(mode="json") if turn.local_plan else None,
            "repairs": turn.repairs,
            "trace_id": turn.trace_id,
        }, cookie)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--store", choices=("memory", "postgres"), default="memory")
    args = parser.parse_args()
    load_dotenv()

    if args.store == "postgres":
        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            parser.error("--store postgres requires DATABASE_URL.")
        preferences = PostgresPreferences(database_url)
    else:
        preferences = MemoryPreferences()
    coordinator = Coordinator(SessionStore(), preferences, DESTINATIONS, fixtures.ORIGINS)
    configure_tracing()
    base_url = os.getenv("MODEL_BASE_URL") or "http://127.0.0.1:11434/v1"
    key = os.getenv("MODEL_API_KEY") or "ollama"
    name = os.getenv("MODEL_NAME") or "qwen3:4b-instruct-2507-q4_K_M"
    with httpx.Client() as http:
        client = ModelClient(
            http, base_url=base_url, api_key=key, model=name,
            json_mode=os.getenv("MODEL_JSON_MODE", "1") != "0",
        )
        assistant = TravelAssistant(
            coordinator, ModelIntake(client), integrated_graph(client, validator=validate).invoke,
        )
        with DemoServer(args.port, assistant, name, args.store) as server:
            print(f"Travel Desk · http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
