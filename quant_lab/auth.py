"""Private standalone dashboard login. No exchange credentials are used."""
import hashlib
import hmac
from http.cookies import SimpleCookie, CookieError
import secrets
import threading
import time
from urllib.parse import urlsplit


class Auth:
    cookie_name = 'quant_lab_session'

    def __init__(self, password='', origin='', required=False):
        self.origin = origin.rstrip('/')
        if self.origin:
            u = urlsplit(self.origin)
            if u.scheme != 'https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment:
                raise ValueError('QUANT_LAB_PUBLIC_ORIGIN must be an HTTPS origin without a path')
        if required and (len(password) < 16 or not self.origin):
            raise ValueError('Public hosting requires QUANT_LAB_PASSWORD (16+ characters) and QUANT_LAB_PUBLIC_ORIGIN or RENDER_EXTERNAL_URL')
        if password and len(password) < 16:
            raise ValueError('QUANT_LAB_PASSWORD must have at least 16 characters')
        self.enabled = bool(password) or required
        self.required = required
        self.salt = secrets.token_bytes(16)
        self.digest = self.hash(password)
        self.sessions = {}
        self.failures = {}
        self.lock = threading.Lock()
        self.ttl = 8*3600

    def hash(self, password):
        return hashlib.pbkdf2_hmac('sha256', password.encode(), self.salt, 600000)

    def key(self, header):
        try:
            cookie = SimpleCookie()
            cookie.load(header or '')
            value = cookie[self.cookie_name].value
            return hashlib.sha256(value.encode()).digest()
        except (KeyError, ValueError, CookieError):
            return None

    def authorized(self, header):
        if not self.enabled:
            return True
        with self.lock:
            return self.sessions.get(self.key(header), 0) > time.monotonic()

    def login(self, password, peer):
        if not isinstance(password, str) or len(password) > 1024:
            return None
        now = time.monotonic()
        with self.lock:
            self.failures = {p: v for p, v in self.failures.items() if now-v[1] < 900}
            attempts, _ = self.failures.get(peer, (0, now))
            if attempts >= 5 or len(self.failures) >= 1024:
                return None
        valid = self.enabled and hmac.compare_digest(self.hash(password), self.digest)
        with self.lock:
            if not valid:
                self.failures[peer] = (attempts+1, now)
                return None
            self.failures.pop(peer, None)
            self.sessions = {k: v for k, v in self.sessions.items() if v > now}
            if len(self.sessions) >= 100:
                self.sessions.pop(next(iter(self.sessions)))
            token = secrets.token_urlsafe(40)
            self.sessions[hashlib.sha256(token.encode()).digest()] = now+self.ttl
            return token

    def cookie(self, token='', clear=False):
        return f'{self.cookie_name}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={0 if clear else self.ttl}' + ('; Secure' if self.origin else '')

    def logout(self, header):
        with self.lock:
            self.sessions.pop(self.key(header), None)
