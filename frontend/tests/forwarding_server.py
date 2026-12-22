"""The admin with the built forwarding pages, against a scripted forwarder."""
import json, mimetypes, os, pathlib, sys, threading
from urllib.parse import urlsplit

SERVER_DIR = pathlib.Path(__file__).resolve().parents[2] / 'backend' / 'server'
sys.path[:0] = [str(SERVER_DIR), str(SERVER_DIR / 'tests')]
from hop import server
from hop.forwarding.bridge import ForwarderBridgeClient
import test_forwarding_orchestrator as tfo

DIST = pathlib.Path(sys.argv[2])

class Handler(tfo.StatefulMockForwarderHandler):
    def _raw(self, code, raw, content_type):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(raw)
    def _json(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or "0")).decode("utf-8") or "{}")
    def handle_all(self):
        path = urlsplit(self.path).path
        if path == "/api/control":
            cfg = self._json()
            self.server.apply_errors[int(cfg["route_id"])] = str(cfg["next_apply_error"])
            return self._reply(200, {"ok": True})
        if path == "/api/nodes" and self.command == "GET":
            return self._reply(200, [
                {"id": 10, "name": "HK-Edge", "host": "198.51.100.10", "arch": "amd64", "ipv6_address": "2001:db8:10::99", "ipv6_entry": "", "status": "online"},
                {"id": 20, "name": "JP-Relay", "host": "198.51.100.20", "arch": "amd64", "ipv6_address": "", "ipv6_entry": "", "status": "online"}])
        if path == "/api/online-ips":
            return self._reply(200, {"window_sec": 120, "routes": {}, "singbox": {}})
        if path == "/api/subscriptions" and self.command == "GET":
            return self._reply(200, {"subscriptions": [{"id": 1, "mode": "collection", "name": "自用", "enabled": True, "status": "running", "quota_bytes": 0,
                "used_bytes": 0, "expires_at": None, "created_at": "2027-01-01T00:00:00Z", "members": [{"node_id": 10, "protocol": "vless-reality", "user_id": 1}], "info_nodes": False}]})
        if path == "/api/singbox/users" and self.command == "GET":
            return self._reply(200, list(self.server.sb_users.values()))
        if path == "/api/singbox/users" and self.command == "POST":
            body = self._json()
            uid = max(self.server.sb_users, default=0) + 1
            self.server.sb_users[uid] = node(uid, body["name"], int(body["quota_bytes"]))
            return self._reply(201, self.server.sb_users[uid])
        if path.startswith("/api/singbox/users/"):
            uid, _, act = path[len("/api/singbox/users/"):].partition("/")
            rec = self.server.sb_users.get(int(uid))
            if not rec: return self._reply(404, {"error": "not found"})
            body = self._json()
            if self.command == "DELETE": del self.server.sb_users[int(uid)]
            elif act == "expiry": rec["expires_at"] = body["expires_at"]
            return self._reply(200, {"ok": True})
        if not path.startswith(("/api/", "/sub/")):
            file = DIST / path.lstrip("/")
            if not file.is_file(): file = DIST / "index.html"
            return self._raw(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")
        return super().handle_all()
    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_all

def node(uid, name, quota=0):
    return {"id": uid, "node_id": 10, "node_name": "HK-Edge", "name": name, "protocol": "vless-reality", "port": 31000 + uid,
            "enabled": True, "source": "managed", "status": "running", "service_name": "sb", "config_path": "",
            "base_quota_bytes": quota, "top_up_bytes": 0, "used_in": 0, "used_out": 0, "period_days": 30,
            "period_started_at": "2027-01-01T00:00:00Z", "period_ends_at": "2027-01-31T00:00:00Z", "expires_at": "2099-01-10T00:00:00Z",
            "quota_paused_at": None, "upload_limit_bps": 0, "download_limit_bps": 0}

fwd = tfo.StatefulMockForwarder()
fwd.RequestHandlerClass = Handler
fwd.nodes[10]["ipv6_address"] = "2001:db8:10::99"
fwd.sb_users = {1: node(1, "Seed-v4", 107374182400)}
fwd.apply_delay_sec = 0.70
fwd.delete_delay_sec = 0.45
first = fwd.seed_route("香港直连", [10], entry_port=21000, running=True)
fwd.delete_leftovers[first["id"]] = [{"node_id": 10, "node_name": "HK-Edge", "reason": "dial tcp timeout"}]
threading.Thread(target=fwd.serve_forever, daemon=True).start()
bridge = ForwarderBridgeClient(base_url=f"http://127.0.0.1:{fwd.server_port}", secret=tfo.TEST_BRIDGE_SECRET, public_url="http://127.0.0.1/fl")
with server.HopServer(("127.0.0.1", 0), sys.argv[1], None, "http://127.0.0.1", auto_seed_cn=False, admin_username="admin", admin_password=os.environ["HOP_TEST_KEY"], forwarder_bridge=bridge) as app:
    app.public_url = f"http://127.0.0.1:{app.server_port}"
    print(json.dumps({"app": app.public_url, "fwd": f"http://127.0.0.1:{fwd.server_port}"}), flush=True)
    app.serve_forever()
