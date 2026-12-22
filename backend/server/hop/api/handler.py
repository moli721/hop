"""Finds the method that answers a request."""
from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlsplit

from hop.api.account import AccountApi
from hop.api.agent import AgentApi
from hop.api.checks import ChecksApi
from hop.api.forwarding import ForwardingApi
from hop.api.nodes import NodesApi
from hop.api.public import PublicApi
from hop.api.routes import RouteTable
from hop.api.settings import SettingsApi
from hop.api.targets import TargetsApi
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.nodes import redact_forwarder_text
from hop.forwarding.proxy import (
    handle_forwarder_proxy, is_internal_bridge_path, resolve_forwarder_proxy_route,
)


class Handler(PublicApi, AgentApi, AccountApi, NodesApi, ChecksApi, TargetsApi, SettingsApi, ForwardingApi):
    def dispatch(self):
        path=self.path.split('?',1)[0]
        method=self.command
        if is_internal_bridge_path(path):
            raise Problem(404,'页面或接口不存在')
        if self.app.forwarder_bridge.enabled:
            forwarder_route = resolve_forwarder_proxy_route(
                path,
                has_public_asset=(path in self.server.public_bundle_assets),
                headers=self.headers,
            )
            if forwarder_route is not None:
                return handle_forwarder_proxy(self, forwarder_route)
        if method in ('GET','HEAD') and path in self.server.public_bundle_assets:
            blob, mime = self.server.public_bundle_assets[path]
            return self.send_blob(200, blob, f'{mime}; charset=utf-8', cache='public, max-age=31536000, immutable')
        if method in ('GET','HEAD') and path in self.server.assets:
            if path=='/favicon.ico':
                return self.send_blob(200,self.server.assets[path],'image/x-icon')
            kind={'/ui.js':'text/javascript','/ui.css':'text/css','/admin.js':'text/javascript','/admin.css':'text/css','/favicon.svg':'image/svg+xml','/agent.py':'text/plain','/install-agent.sh':'text/plain','/enroll.sh':'text/plain','/uninstall-agent.sh':'text/plain','/update-agent.sh':'text/plain','/hop-agent.service':'text/plain'}.get(path,'text/html')
            cache='no-store'
            ver=self.server.asset_versions.get(path)
            if ver and parse_qs(urlsplit(self.path).query).get('v',[''])[0]==ver:
                cache='public, max-age=31536000, immutable'
            return self.send_blob(200,self.server.assets[path],kind+'; charset=utf-8',cache=cache,
                                  allow_same_origin_frame=path == '/admin')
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
        except ForwarderBridgeError as exc:
            status = exc.status if exc.status in (400, 404, 409, 429) else 502
            self.reply(status, {'error': redact_forwarder_text(str(exc))})
        except (TimeoutError,ConnectionError):
            return
        except Exception:
            logging.exception('Unhandled request failure')
            try: self.reply(500,{'error':'服务暂时异常'})
            except (OSError,ValueError): pass
    do_GET=do_POST=do_PUT=do_PATCH=do_DELETE=do_HEAD=handle_method


ROUTES = RouteTable(Handler)
