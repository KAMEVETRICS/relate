"""Serve the Supply Manager planner and its embedded Relate graph on localhost."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import parse_qs, unquote, urlsplit

from graph_store import Graph
from planner import compare
from purchasing_agent import AgentUnavailable, SLOT, agent_available, investigate


ROOT = Path(__file__).resolve().parent
SEED = ROOT / "data" / "demo.rl"
DEFAULT_STORE = ROOT / "instance" / "supply.rl"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
}


def initialize_working_copy(destination):
    """Publish a complete seed copy only if no previous working graph exists."""
    if destination.exists():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as staging:
        staged = Path(staging) / "seed.rl"
        shutil.copyfile(SEED, staged)
        try:
            os.link(staged, destination)
        except FileExistsError:
            pass


class PlannerService:
    def __init__(self, path):
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="relate")
        try:
            self.graph = self.worker.submit(Graph, path).result()
        except BaseException:
            self.worker.shutdown()
            raise

    def catalog(self):
        def read():
            return {
                **self.graph.catalog(),
                "scenarios": self.graph.scenarios(),
                "agent_available": agent_available(),
            }
        return self.worker.submit(read).result()

    def order_graph(self, receipt_id, order_id):
        if not receipt_id or not order_id:
            raise ValueError("Choose a receipt and an order.")
        return self.worker.submit(self.graph.order_graph, receipt_id, order_id).result()

    def impact_graph(self, receipt_id):
        if not receipt_id:
            raise ValueError("Choose a receipt.")
        return self.worker.submit(self.graph.impact_graph, receipt_id).result()

    def delete_scenario(self, scenario_id):
        if not scenario_id:
            raise ValueError("Choose a saved scenario to delete.")
        return self.worker.submit(self.graph.delete_scenario, scenario_id).result()

    def run(self, data, save):
        if not isinstance(data, dict):
            raise ValueError("Submit a receipt, an arrival date and a substitution choice.")
        receipt_id = data.get("receipt_id")
        eta = data.get("eta")
        use_substitute = data.get("use_substitute")
        note = data.get("note", "")
        if not isinstance(receipt_id, str) or not receipt_id.strip():
            raise ValueError("Select a receipt.")
        try:
            if date.fromisoformat(eta).isoformat() != eta:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("Choose a valid arrival date (YYYY-MM-DD).") from None
        if type(use_substitute) is not bool:
            raise ValueError("The substitution choice must be true or false.")
        if note is None:
            note = ""
        if not isinstance(note, str) or len(note.strip()) > 120:
            raise ValueError("Scenario notes must be 120 characters or fewer.")

        def calculate():
            if receipt_id not in {r["id"] for r in self.graph.catalog()["receipts"]}:
                raise ValueError("The selected receipt does not exist in this snapshot.")
            inputs = self.graph.planning_inputs(receipt_id)
            result = compare(inputs, receipt_id, eta, use_substitute)
            if save:
                return {"id": self.graph.save_scenario(receipt_id, eta, use_substitute, note=note)}
            return result
        return self.worker.submit(calculate).result()

    def close(self):
        try:
            self.worker.submit(self.graph.close).result()
        finally:
            self.worker.shutdown()


class RequestHandler(BaseHTTPRequestHandler):
    def reply(self, status, content, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(content)
            except (ConnectionResetError, BrokenPipeError):
                pass

    def json_reply(self, status, obj):
        self.reply(status, json.dumps(obj, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8")

    def local_request(self):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update({"127.0.0.1", "localhost"})
        if self.headers.get("Host", "").lower() not in hosts:
            self.json_reply(403, {"error": "Use the local planner address."})
            return False
        return True

    def do_GET(self):
        if not self.local_request():
            return
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/catalog":
            try:
                self.json_reply(200, self.server.planner.catalog())
            except Exception as exc:
                self.log_error("Catalog failed: %s", exc)
                self.json_reply(500, {"error": "The graph catalog could not be read."})
        elif path == "/api/graph":
            query = parse_qs(url.query)
            try:
                self.json_reply(200, self.server.planner.order_graph(
                    query.get("receipt_id", [""])[0], query.get("order_id", [""])[0]))
            except ValueError as exc:
                self.json_reply(400, {"error": str(exc)})
            except Exception as exc:
                self.log_error("Order graph failed: %s", exc)
                self.json_reply(500, {"error": "The order graph could not be read."})
        elif path == "/api/impact-graph":
            query = parse_qs(url.query)
            try:
                self.json_reply(200, self.server.planner.impact_graph(
                    query.get("receipt_id", [""])[0]))
            except ValueError as exc:
                self.json_reply(400, {"error": str(exc)})
            except Exception as exc:
                self.log_error("Impact graph failed: %s", exc)
                self.json_reply(500, {"error": "The impact graph could not be read."})
        elif path in STATIC:
            name, mime = STATIC[path]
            self.reply(200, (ROOT / "static" / name).read_bytes(), mime)
        elif path == "/favicon.ico":
            self.reply(204, b"", "image/x-icon")
        else:
            self.json_reply(404, {"error": "Page not found."})

    do_HEAD = do_GET

    def do_POST(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        if path not in {"/api/plan", "/api/scenarios", "/api/investigate"}:
            return self.json_reply(404, {"error": "Endpoint not found."})
        origin = self.headers.get("Origin")
        if origin and origin.lower() != f"http://{self.headers['Host'].lower()}":
            return self.json_reply(403, {"error": "Use the local planner to make changes."})
        if self.headers.get_content_type() != "application/json":
            return self.json_reply(415, {"error": "Send an application/json request."})
        try:
            raw_length = self.headers.get("Content-Length", "0")
            length = int(raw_length) if raw_length.isascii() and raw_length.isdigit() else 0
            if not 0 < length <= 8192:
                raise ValueError("The request body must be between 1 and 8192 bytes.")
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if path == "/api/investigate":
                if not SLOT.acquire(blocking=False):
                    return self.json_reply(429, {"error": "Another investigation is running."})
                try:
                    return self.json_reply(200, investigate(self.server.planner, data))
                finally:
                    SLOT.release()
            save = path == "/api/scenarios"
            result = self.server.planner.run(data, save)
            self.json_reply(201 if save else 200, result)
        except (UnicodeError, json.JSONDecodeError):
            self.json_reply(400, {"error": "The request body contains invalid JSON."})
        except AgentUnavailable as exc:
            self.json_reply(503, {"error": str(exc)})
        except ValueError as exc:
            self.json_reply(400, {"error": str(exc)})
        except Exception as exc:
            self.log_error("Planning request failed: %s", exc)
            self.json_reply(500, {"error": "The planner could not process this scenario."})

    def do_DELETE(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        prefix = "/api/scenarios/"
        if not path.startswith(prefix):
            return self.json_reply(404, {"error": "Endpoint not found."})
        origin = self.headers.get("Origin")
        if origin and origin.lower() != f"http://{self.headers['Host'].lower()}":
            return self.json_reply(403, {"error": "Use the local planner to make changes."})
        scenario_id = unquote(path[len(prefix):]).strip()
        if not scenario_id or "/" in scenario_id:
            return self.json_reply(400, {"error": "Choose a saved scenario to delete."})
        try:
            self.server.planner.delete_scenario(scenario_id)
            self.json_reply(200, {"deleted": scenario_id})
        except KeyError:
            self.json_reply(404, {"error": "Saved scenario not found."})
        except ValueError as exc:
            self.json_reply(400, {"error": str(exc)})
        except Exception as exc:
            self.log_error("Delete scenario failed: %s", exc)
            self.json_reply(500, {"error": "The saved scenario could not be deleted."})


def serve(db=None, port=8765, reset=False):
    if reset and db is not None:
        raise ValueError("--reset can only be used with the default working copy (omit --db).")
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), RequestHandler)
    except OSError as exc:
        if exc.errno in (errno.EADDRINUSE, 98, 10048):
            raise OSError(f"Port {port} is already in use. Stop the other process or run with --port {port + 1}.") from None
        raise
    with server:
        if db is None:
            if reset:
                if not SEED.is_file():
                    raise FileNotFoundError(f"Seed graph does not exist: {SEED}")
                if DEFAULT_STORE.exists():
                    DEFAULT_STORE.unlink()
            initialize_working_copy(DEFAULT_STORE)
            db = DEFAULT_STORE
        if not db.is_file():
            raise FileNotFoundError(f"Graph does not exist: {db}")
        server.planner = PlannerService(db)
        try:
            print(f"Supply Manager is ready at http://127.0.0.1:{server.server_port}", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.planner.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Open an existing graph instead of the local working copy.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--reset", action="store_true", help="Reset the local working copy from data/demo.rl before starting.")
    args = parser.parse_args()
    try:
        serve(args.db, args.port, reset=args.reset)
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
