"""Finds the method that answers a request."""
from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlsplit

from hop.api.account import AccountApi
from hop.api.agent import AgentApi
from hop.api.checks import ChecksApi
from hop.api.forwarding import ForwardingApi
from hop.api.mcp import McpApi
from hop.api.nodes import NodesApi
from hop.api.public import PublicApi
from hop.api.request import PAGE_CSP
from hop.api.routes import RouteTable
from hop.api.settings import SettingsApi
from hop.api.targets import TargetsApi
from hop.errors import Problem
from hop.forwarding.engine import EngineError
from hop.forwarding.gateway import GatewayApi

FOREVER = 'public, max-age=31536000, immutable'
KINDS = {
    '/': 'text/html', '/admin': 'text/html', '/telegram': 'text/html',
    '/ui.js': 'text/javascript', '/admin.js': 'text/javascript', '/forwarding/forwarding.js': 'text/javascript',
    '/ui.css': 'text/css', '/admin.css': 'text/css', '/favicon.svg': 'image/svg+xml',
}
PAGE_CSPS = {
    # The terminal needs inline styles.
    '/admin': "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
              "img-src 'self' data: blob:; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    '/telegram': "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
                 "img-src 'self' data:; connect-src 'self'; "
                 'frame-ancestors https://web.telegram.org https://*.telegram.org',
}


class Handler(PublicApi, AgentApi, AccountApi, McpApi, NodesApi, ChecksApi, TargetsApi, SettingsApi, ForwardingApi,
              GatewayApi):
    def dispatch(self):
        path=self.path.split('?',1)[0]
        method=self.command
        if method in ('GET','HEAD') and path in self.server.public_bundle_assets:
            return self.send_blob(200, *self.server.public_bundle_assets[path], cache=FOREVER)
        if method in ('GET','HEAD') and path in self.server.assets:
            if path=='/favicon.ico':
                return self.send_blob(200,self.server.assets[path],'image/x-icon')
            cache='no-store'
            ver=self.server.asset_versions.get(path)
            if ver and parse_qs(urlsplit(self.path).query).get('v',[''])[0]==ver:
                cache=FOREVER
            return self.send_blob(200,self.server.assets[path],KINDS.get(path,'text/plain')+'; charset=utf-8',cache=cache,
                                  csp=PAGE_CSPS.get(path,PAGE_CSP))
        if path.startswith(('/api/admin/mcp', '/api/mcp')):
            self.refuse_public_host()
        found = ROUTES.find(method, path)
        if path.startswith('/api/admin/') and not (found and found.own_auth):
            self.admin_auth()
        if found is None:
            raise Problem(404,'页面或接口不存在')
        return found.answer(self, *found.args)

    def handle_method(self):
        try:
            self.dispatch()
        except Problem as e:
            self.reply(e.code,{'error':e.message})
        except EngineError as exc:
            status = exc.status if exc.status in (400, 404, 409, 429) else 502
            self.reply(status, {'error': exc.message, **({'code': exc.code} if exc.code else {})})
        except (TimeoutError,ConnectionError):
            return
        except Exception:
            logging.exception('Unhandled request failure')
            try: self.reply(500,{'error':'服务暂时异常'})
            except (OSError,ValueError): pass
    do_GET=do_POST=do_PUT=do_PATCH=do_DELETE=do_HEAD=handle_method


ROUTES = RouteTable(Handler)
