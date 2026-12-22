"""The listening socket."""
import socket
import tempfile
import unittest
from pathlib import Path
from threading import Thread

from hop.server import HopServer


class ListenBacklogTest(unittest.TestCase):
    def test_a_burst_of_connections_waits_its_turn(self):
        with tempfile.TemporaryDirectory() as tmp, \
                HopServer(('127.0.0.1', 0), Path(tmp) / 'hop.sqlite3', 'k' * 43, auto_seed_cn=False) as app:
            waiting = [socket.create_connection(app.server_address, timeout=5) for _ in range(60)]
            Thread(target=app.serve_forever, args=(0.01,), daemon=True).start()
            try:
                for client in waiting:
                    client.sendall(b'GET /healthz HTTP/1.0\r\n\r\n')
                for client in waiting:
                    self.assertIn(b' 200 ', client.recv(99))
            finally:
                for client in waiting:
                    client.close()
                app.shutdown()


if __name__ == '__main__':
    unittest.main()
