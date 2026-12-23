"""The shell scripts that put Hop on a machine, as far as they run without one."""
import json
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = pathlib.Path(__file__).resolve().parents[1]
TOKEN, FORWARD_TOKEN = 'a' * 43, 'f' * 32


class ScriptTests(unittest.TestCase):
    def test_syntax(self):
        for script in sorted(HERE.glob('*.sh')):
            subprocess.run(['sh', '-n', script], check=True)

    def test_what_forwarding_reports_about_the_machine(self):
        """Runs only the step that puts the report together, with no real probe or request."""
        script = (HERE / 'forwarding.sh').read_text()
        report = script.split('step 6/6 "向面板登记"')[1].split('RESP=')[0]
        setup = r'''
set -eu
TOKEN=test ARCH=amd64 OSID=alpine INIT=openrc REALM_VER=1
SSHD_CONF=sshd_config
sshd() { printf '%s\n' "$SSHD_OUTPUT"; }
hostname() { echo test-host; }
http_ip() { [ "$1" = https://ipv4.icanhazip.com ] && echo 203.0.113.9 || echo "<html>busy</html>"; }
'''
        with tempfile.TemporaryDirectory() as folder:
            (pathlib.Path(folder) / 'sshd_config').write_text('# Port 555\nPort invalid\n  PORT 02223\nPort 23\n')
            for sshd, port in (
                ('Port 2222\nport 2224', 2222), ('', 2223), ('port 00080', 80), ('port 1', 1),
                ('port 65535', 65535), ('port 0', 22), ('port 65536', 22), ('port +23', 22),
            ):
                with self.subTest(sshd=sshd):
                    out = subprocess.run(
                        ['sh', '-c', f'''{setup}{report}printf '%s' "$PAYLOAD"'''], cwd=folder, check=True, text=True,
                        stdout=subprocess.PIPE, env={'PATH': '/usr/sbin:/usr/bin:/bin', 'SSHD_OUTPUT': sshd}).stdout
                    self.assertEqual(json.loads(out), {
                        'token': 'test', 'arch': 'amd64', 'os_id': 'alpine', 'init_system': 'openrc', 'realm_version': '1',
                        'hostname': 'test-host', 'public_ip': '203.0.113.9', 'ssh_port': port})


class EnrollTests(unittest.TestCase):
    """install.sh takes whatever `agent.py enroll` prints for the token that turns on forwarding."""

    def enroll(self, **more):
        class Panel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                asked.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))['token']))
                body = json.dumps({'id': 7, 'token': 'b' * 43, **more}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        asked = []
        panel = HTTPServer(('127.0.0.1', 0), Panel)
        self.addCleanup(panel.server_close)
        thread = threading.Thread(target=panel.handle_request, daemon=True)
        thread.start()
        with tempfile.TemporaryDirectory() as folder:
            state = pathlib.Path(folder) / 'agent.json'
            url = f'http://127.0.0.1:{panel.server_port}'
            done = subprocess.run([sys.executable, '-B', HERE / 'agent.py', 'enroll', '--url', url, '--state', state, '--token-stdin'],
                                  input=TOKEN + '\n', capture_output=True, text=True, timeout=20)
            thread.join(5)
            self.assertEqual((done.returncode, asked), (0, [('/api/agent/enroll', TOKEN)]), done.stderr)
            self.assertEqual(json.loads(state.read_text()), {'url': url, 'id': 7, 'token': 'b' * 43})
        self.assertIn('Enrollment saved.', done.stderr)
        return done.stdout

    def test_with_and_without_forwarding(self):
        self.assertEqual(self.enroll(forward_token=FORWARD_TOKEN), FORWARD_TOKEN + '\n')
        self.assertEqual(self.enroll(), '')


if __name__ == '__main__':
    unittest.main()
