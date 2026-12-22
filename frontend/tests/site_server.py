"""Loopback browser-test harness using the same handler, API and built artifacts."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2] / 'backend' / 'server'))
from hop.server import HopServer

# The test HTTP server normally serves only built-in paths. Forward the static
# files in this harness using explicit MIME types, mirroring the gateway.
from hop.server import Handler
original_dispatch=Handler.dispatch
def dispatch(self):
    p=self.path.partition('?')[0]
    if self.command=='GET' and p.startswith('/assets/') and p in self.server.assets:
        kind='text/css' if p.endswith('.css') else 'text/javascript'
        return self.send_blob(200,self.server.assets[p],kind+'; charset=utf-8')
    return original_dispatch(self)


if __name__ == "__main__":
    Handler.dispatch=dispatch
    # A page load opens more connections at once than the default queue of 5 holds; the rest are refused.
    HopServer.request_queue_size=128

    root=Path(__file__).parents[1]/'site'/'public'
    with HopServer(('127.0.0.1',0),sys.argv[1],os.environ['HOP_TEST_KEY'],'http://127.0.0.1') as app:
        app.public_url=f'http://127.0.0.1:{app.server_port}'
        app.assets['/']=(root/'index.html').read_bytes()
        for p in (root/'assets').iterdir():
            app.assets['/assets/'+p.name]=p.read_bytes()
        print(app.public_url,flush=True)
        app.serve_forever()
