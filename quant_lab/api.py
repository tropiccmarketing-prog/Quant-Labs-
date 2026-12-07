"""Standalone web app and same-origin controls; no City gateway dependency."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import time
from urllib.parse import urlsplit, parse_qs
from .auth import Auth
from .db import dumps
from .market import timestamp
from .metrics import snapshot


def readiness(store, now):
    service = store.get('service', {})
    assets = store.get('assets', {})
    blockers = []
    if service.get('state') != 'running' or not 0 <= now-service.get('heartbeat', 0) < 15:
        blockers.append(service.get('error') or 'Collector has not reported a fresh heartbeat')
    for asset in ('BTC', 'ETH'):
        state = assets.get(asset, {})
        if state.get('state') != 'collecting':
            blockers.append(asset+': '+state.get('reason', 'Waiting for a verified contract'))
        elif not 0 <= now-state.get('quote_at', 0) <= store.config.max_quote_age_seconds:
            blockers.append(asset+': Quote is stale')
        else:
            try:
                if timestamp(state['close_time']) <= now:
                    blockers.append(asset+': Market closed')
            except (KeyError, ValueError):
                blockers.append(asset+': Invalid closing time')
    return {'ready': not blockers, 'mode': 'paper', 'paper_enabled': store.get('enabled', False), 'blockers': blockers}


def create_server(store, host='127.0.0.1', port=8766, password=None, origin=None):
    password = os.environ.get('QUANT_LAB_PASSWORD', '') if password is None else password
    origin = (os.environ.get('QUANT_LAB_PUBLIC_ORIGIN') or os.environ.get('RENDER_EXTERNAL_URL', '')) if origin is None else origin
    auth = Auth(password, origin, required=host not in ('127.0.0.1', 'localhost'))
    static = Path(__file__).parent/'static'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def send(self, status, payload, mime='application/json', cookie=None):
            self.send_response(status)
            for key, value in [('Content-Type', mime), ('Content-Length', str(len(payload))), ('Cache-Control', 'no-store'),
                               ('X-Content-Type-Options', 'nosniff'), ('Referrer-Policy', 'same-origin'),
                               ('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]:
                self.send_header(key, value)
            if cookie:
                self.send_header('Set-Cookie', cookie)
            self.end_headers()
            self.wfile.write(payload)

        def respond(self, status, data, cookie=None):
            self.send(status, dumps(data).encode(), cookie=cookie)

        def https(self):
            return not auth.required or self.headers.get('X-Forwarded-Proto') == 'https'

        def host_allowed(self):
            # Prevent DNS rebinding of an unauthenticated loopback development server.
            if auth.required:
                return True
            return urlsplit('http://'+self.headers.get('Host', '')).hostname in ('127.0.0.1', 'localhost')

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/health':
                return self.respond(200, {'status': 'ok', 'mode': 'paper', 'version': '0.2.0',
                                          'revision': os.environ.get('RENDER_GIT_COMMIT', 'local')[:12]})
            if not self.https():
                return self.respond(403, {'error': 'HTTPS is required'})
            if not self.host_allowed():
                return self.respond(403, {'error': 'Host is not authorized'})
            public = {'/login': 'login.html', '/login.js': 'login.js', '/styles.css': 'styles.css'}
            if path not in public and not auth.authorized(self.headers.get('Cookie')):
                if path == '/':
                    self.send_response(303)
                    self.send_header('Location', '/login')
                    self.end_headers()
                    return
                return self.respond(401, {'error': 'Login required'})
            files = {**public, '/': 'index.html', '/dashboard.js': 'dashboard.js'}
            if path in files:
                file = files[path]
                mime = 'text/html; charset=utf-8' if file.endswith('.html') else 'text/javascript; charset=utf-8' if file.endswith('.js') else 'text/css; charset=utf-8'
                return self.send(200, (static/file).read_bytes(), mime)
            try:
                if path == '/api/ready':
                    state = readiness(store, time.time())
                    return self.respond(200 if state['ready'] else 503, state)
                if path == '/api/snapshot':
                    result = snapshot(store, time.time())
                    result['readiness'] = readiness(store, time.time())
                    from .research import report
                    result['research'] = report(store,time.time())
                    return self.respond(200, result)
                if path == '/api/history':
                    offset = int(parse_qs(urlsplit(self.path).query).get('offset', ['0'])[0])
                    if not 0 <= offset <= 1000000:
                        raise ValueError('Invalid history offset')
                    return self.respond(200, {'trades': store.rows('SELECT * FROM ql_trades ORDER BY id DESC LIMIT 100 OFFSET ?', (offset,))})
                return self.respond(404, {'error': 'Unknown route'})
            except ValueError as error:
                return self.respond(400, {'error': str(error)})
            except Exception:
                return self.respond(503, {'error': 'Quant Lab storage is unavailable; entries are blocked'})

        def do_POST(self):
            if not self.https():
                return self.respond(403, {'error': 'HTTPS is required'})
            if not self.host_allowed():
                return self.respond(403, {'error': 'Host is not authorized'})
            allowed = auth.origin or f'http://{self.headers.get("Host", "")}'
            request_origin = self.headers.get('Origin')
            if request_origin and request_origin != allowed:
                return self.respond(403, {'error': 'Origin is not authorized'})
            if self.headers.get_content_type() != 'application/json':
                return self.respond(415, {'error': 'JSON required'})
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 4096:
                    return self.respond(413, {'error': 'Invalid body size'})
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError('Expected a JSON object')
                if self.path == '/auth/login':
                    token = auth.login(body.get('password'), self.client_address[0])
                    if token is None:
                        return self.respond(401, {'error': 'Login failed. Check your password or try again later.'})
                    return self.respond(200, {'authenticated': True}, auth.cookie(token))
                if not auth.authorized(self.headers.get('Cookie')):
                    return self.respond(401, {'error': 'Login required'})
                if self.path == '/auth/logout':
                    auth.logout(self.headers.get('Cookie'))
                    return self.respond(200, {'authenticated': False}, auth.cookie(clear=True))
                if self.path not in ('/api/control','/api/research/control'):
                    return self.respond(404, {'error': 'Unknown route'})
                if set(body) != {'enabled'} or type(body['enabled']) is not bool:
                    raise ValueError('Expected enabled boolean')
                if body['enabled']:
                    status = readiness(store, time.time())
                    if not status['ready']:
                        return self.respond(409, {'error': 'Cannot enable entries: '+'; '.join(status['blockers'])})
                if self.path=='/api/research/control':
                    from .research import init
                    init(store)
                    store.set('research_enabled',body['enabled'])
                    store.event('research','Research entries enabled' if body['enabled'] else 'Research entries paused')
                    return self.respond(200,{'enabled':body['enabled'],'mode':'paper'})
                store.set('enabled', body['enabled'])
                store.event('control', 'Paper entries enabled' if body['enabled'] else 'Paper entries paused')
                return self.respond(200, {'enabled': body['enabled'], 'mode': 'paper'})
            except (ValueError, TypeError):
                return self.respond(400, {'error': 'Invalid JSON request'})
            except Exception:
                return self.respond(503, {'error': 'Quant Lab storage is unavailable; entries are blocked'})
    server = ThreadingHTTPServer((host, port), Handler)
    server.auth = auth
    return server
