"""Keeping the forwarding engine running, and asking it things."""
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fake_engine import FakeEngine
from hop.forwarding.engine import Engine, EngineError, engine_from_environment, forwarding_data_dir

# Answers /healthz on the socket, writes its process id down, and ends with its standard input.
PROGRAM = '''
import os, socket, sys, threading
path, pids = sys.argv[1:]
with open(pids, 'a') as f: f.write(f'{os.getpid()}\\n')
threading.Thread(target=lambda: (sys.stdin.buffer.read(), os._exit(0)), daemon=True).start()
if os.path.exists(path): os.unlink(path)
s = socket.socket(socket.AF_UNIX); s.bind(path); s.listen()
while True:
    c, _ = s.accept(); c.recv(9999)
    c.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\nConnection: close\\r\\n\\r\\n{}'); c.close()
'''


def wait_until(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.02)
    raise AssertionError('timed out')


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ProcessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='hop-')
        self.addCleanup(tmp.cleanup)
        self.pids_file = Path(tmp.name) / 'pids'
        path = str(Path(tmp.name) / 'engine.sock')
        self.engine = Engine(path, (sys.executable, '-c', PROGRAM, path, str(self.pids_file)))
        self.addCleanup(self.engine.stop)

    def pids(self):
        return [int(line) for line in self.pids_file.read_text().split()] if self.pids_file.exists() else []

    def test_it_is_started_again_after_a_crash_and_ends_with_hop(self):
        self.assertFalse(self.engine.online())
        with self.assertLogs(level='ERROR') as logs:
            self.engine.start()
            self.engine.start()  # once is enough
            wait_until(self.engine.online)
            first, = self.pids()
            os.kill(first, signal.SIGKILL)
            second = wait_until(lambda: self.pids()[1:])[0]
            wait_until(self.engine.online)
        self.assertIn('starting it again', logs.output[0])
        self.engine.stop()
        self.assertFalse(alive(second))
        self.assertFalse(self.engine.online())
        self.assertEqual(self.pids(), [first, second])

    def test_a_program_that_cannot_be_started_does_not_take_hop_down(self):
        engine = Engine(self.engine.socket_path, ('/nonexistent/hop-forwarder',))
        with self.assertLogs(level='ERROR'):
            engine.start()
            time.sleep(0.1)
        self.assertFalse(engine.online())
        engine.stop()


class EnvironmentTests(unittest.TestCase):
    def test_what_the_environment_says(self):
        with tempfile.TemporaryDirectory(prefix='hop-') as tmp:
            db = Path(tmp).resolve() / 'hop.sqlite3'
            long = Path(tmp).resolve() / ('d' * 120)
            with patch.dict(os.environ, {'HOP_FORWARDER_BIN': sys.executable}):
                engine = engine_from_environment(db, 'https://hop.example.com')
                self.assertEqual(engine.command, (
                    sys.executable, '--socket', str(db.parent / 'forwarder' / 'engine.sock'), '--db', str(db),
                    '--data', str(db.parent / 'forwarder'), '--public-url', 'https://hop.example.com'))
                self.assertEqual((db.parent / 'forwarder').stat().st_mode & 0o777, 0o700)
                with patch.dict(os.environ, {'HOP_FORWARDER_DATA_DIR': str(long)}):
                    self.assertEqual(forwarding_data_dir(db), long)
                    engine = engine_from_environment(db, 'https://hop.example.com')
                    self.assertLess(len(engine.socket_path), 104)
                    self.assertIn(str(long), engine.command)
                with patch.dict(os.environ, {'HOP_ENABLE_FORWARDER': 'false'}):
                    self.assertFalse(engine_from_environment(db, 'https://hop.example.com').enabled)
            with patch.dict(os.environ, {'HOP_FORWARDER_BIN': 'no-such-program'}), self.assertLogs(level='WARNING'):
                self.assertFalse(engine_from_environment(db, 'https://hop.example.com').enabled)


class RequestTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeEngine()
        self.addCleanup(self.fake.close)
        self.engine = self.fake.engine

    def test_a_request_carries_who_and_from_where(self):
        self.fake.answers['POST /api/nodes/3/probe'] = {'ok': True}
        self.assertEqual(self.engine.call('POST', '/nodes/3/probe', {'名': '值'}, actor='管理员\r\nX-Hop-Evil: 1', ip='203.0.113.9'),
                         {'ok': True})
        asked = self.fake.last('POST /api/nodes/3/probe')
        self.assertEqual(asked.body, {'名': '值'})
        self.assertEqual(asked.headers['X-Hop-Actor'].encode('latin-1').decode(), '管理员  X-Hop-Evil: 1')
        self.assertIsNone(asked.headers['X-Hop-Evil'])
        self.assertEqual(asked.headers['X-Real-IP'], '203.0.113.9')

    def test_refusals_and_silence(self):
        token = '123456789:' + 'A' * 35
        self.fake.answers['DELETE /api/nodes/3'] = 409, {'error': f'还有链路 https://api.telegram.org/bot{token}/x', 'code': 'node_in_use'}
        self.fake.answers['GET /api/agents'] = 500, b'<html>'
        with self.assertRaises(EngineError) as caught:
            self.engine.call('DELETE', '/nodes/3', actor='admin')
        self.assertEqual((caught.exception.status, caught.exception.code), (409, 'node_in_use'))
        self.assertNotIn(token, caught.exception.message)
        with self.assertRaises(EngineError) as caught:
            self.engine.call('GET', '/agents', actor='admin')
        self.assertEqual(caught.exception.status, 500)
        with self.assertRaises(EngineError) as caught:
            Engine('/nonexistent/engine.sock').call('GET', '/agents', actor='admin')
        self.assertEqual(caught.exception.status, 502)


if __name__ == '__main__':
    unittest.main()
