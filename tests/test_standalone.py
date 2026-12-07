from http.cookiejar import CookieJar
import json
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,build_opener,HTTPCookieProcessor
from quant_lab.api import create_server,readiness
from quant_lab.auth import Auth
from quant_lab.market import iso
import test_quant_lab as fixtures


class StandaloneTests(unittest.TestCase):
    setUp=fixtures.PaperTests.setUp
    tearDown=fixtures.PaperTests.tearDown
    password='paper-test-password-2026'

    def start(self):
        self.server=create_server(self.store,port=0,password=self.password,origin='')
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
        self.client=build_opener(HTTPCookieProcessor(CookieJar()))
        self.addCleanup(self.thread.join,2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self,path,body=None,headers=None):
        headers=headers or {}
        if body is not None:headers={'Content-Type':'application/json',**headers}
        req=Request(self.base+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with self.client.open(req,timeout=4) as response:
                raw=response.read()
                return response.status,json.loads(raw) if response.headers.get_content_type()=='application/json' else raw.decode(),response.headers
        except HTTPError as error:
            return error.code,json.load(error),error.headers

    def healthy(self):
        now=time.time()
        self.store.set('service',{'state':'running','heartbeat':now})
        self.store.set('assets',{asset:{'state':'collecting','quote_at':now,'close_time':iso(now+300)} for asset in ('BTC','ETH')})

    def test_own_login_cookie_controls_and_logout(self):
        self.start()
        self.assertEqual(self.request('/health')[0],200)
        self.assertEqual(self.request('/api/snapshot')[0],401)
        self.assertEqual(self.request('/api/control',{'enabled':False})[0],401)
        status,result,headers=self.request('/auth/login',{'password':self.password})
        self.assertEqual(status,200)
        self.assertIn('quant_lab_session=',headers['Set-Cookie'])
        self.assertIn('HttpOnly',headers['Set-Cookie'])
        self.assertIn('SameSite=Strict',headers['Set-Cookie'])
        status,data,_=self.request('/api/snapshot')
        self.assertEqual(status,200)
        self.assertEqual(data['metrics']['cash'],100)
        self.assertEqual(data['mode'],'PAPER ONLY')
        self.assertIn('readiness',data)
        self.assertEqual(self.request('/api/control',{'enabled':'yes'})[0],400)
        self.assertEqual(self.request('/api/control',{'enabled':True})[0],409)
        self.healthy()
        self.assertEqual(self.request('/api/ready')[0],200)
        self.assertEqual(self.request('/api/control',{'enabled':True})[0],200)
        self.assertEqual(self.request('/api/control',{'enabled':False})[0],200)
        self.assertEqual(self.request('/auth/logout',{})[0],200)
        self.assertEqual(self.request('/api/snapshot')[0],401)

    def test_no_city_token_or_gateway_is_needed(self):
        with patch.dict('os.environ',{'QUANT_LAB_PASSWORD':'','QUANT_LAB_URL':'','QUANT_LAB_SERVICE_TOKEN':'','RENDER_EXTERNAL_URL':''}):
            server=create_server(self.store,port=0)
            try:self.assertFalse(server.auth.enabled)
            finally:server.server_close()

    def test_public_binding_refuses_missing_password_or_origin(self):
        for password,origin in [('', ''),('short','https://quant.example'),(self.password,''),(self.password,'http://quant.example'),(self.password,'https://quant.example/path')]:
            with self.subTest(password_length=len(password),origin=origin),self.assertRaises(ValueError):
                create_server(self.store,host='0.0.0.0',port=0,password=password,origin=origin)

    def test_public_cookie_is_secure_and_sessions_do_not_survive_restart(self):
        auth=Auth(self.password,'https://quant.example',required=True)
        token=auth.login(self.password,'test-peer')
        self.assertIsNotNone(token)
        cookie=auth.cookie(token)
        self.assertIn('; Secure',cookie)
        self.assertTrue(auth.authorized(cookie))
        self.assertFalse(Auth(self.password,'https://quant.example',required=True).authorized(cookie))
        auth.logout(cookie)
        self.assertFalse(auth.authorized(cookie))

    def test_login_rate_limit_and_password_redaction(self):
        auth=Auth(self.password)
        for _ in range(5):self.assertIsNone(auth.login('wrong','peer'))
        self.assertIsNone(auth.login(self.password,'peer'))
        self.assertNotIn(self.password,str(auth.sessions))
        self.assertNotIn(self.password,str(auth.failures))

    def test_cross_origin_and_dns_rebinding_are_blocked(self):
        self.start()
        self.request('/auth/login',{'password':self.password})
        self.assertEqual(self.request('/api/control',{'enabled':False},{'Origin':'https://evil.example'})[0],403)
        self.assertEqual(self.request('/api/snapshot',headers={'Host':'evil.example'})[0],403)
        self.assertEqual(self.request('/api/control',{'enabled':False},{'Host':'evil.example','Origin':'http://evil.example'})[0],403)
        self.assertEqual(self.request('/auth/login',{'password':self.password},{'Origin':'null'})[0],403)

    def test_dashboard_and_assets_are_self_contained(self):
        self.start()
        self.request('/auth/login',{'password':self.password})
        html=self.request('/')[1]
        self.assertIn('Research before risk.',html)
        self.assertNotIn('walmart_source',html)
        self.assertNotIn('QUANT_LAB_SERVICE_TOKEN',html)
        self.assertEqual(self.request('/dashboard.js')[0],200)
        self.assertEqual(self.request('/styles.css')[0],200)
        self.assertEqual(self.request('/../../README.md')[0],404)
        self.assertEqual(self.request('/portfolio/orders',{})[0],404)
        self.assertEqual(self.request('/api/history?offset=-1')[0],400)

    def test_readiness_requires_both_fresh_assets(self):
        self.store.set('service',{'state':'running','heartbeat':self.now})
        self.assertFalse(readiness(self.store,self.now)['ready'])
        self.healthy()
        self.assertTrue(readiness(self.store,time.time())['ready'])
        self.assertFalse(readiness(self.store,time.time()+4)['ready'])
        self.store.set('service',{'state':'unavailable','heartbeat':time.time(),'error':'Connection failed'})
        self.assertIn('Connection failed',readiness(self.store,time.time())['blockers'])

    def test_malformed_json_cannot_change_state(self):
        self.start()
        self.request('/auth/login',{'password':self.password})
        before=self.store.get('enabled')
        for body in ([],None,{'enabled':True,'mode':'live'},{'enabled':1}):
            if body is None:continue
            self.assertEqual(self.request('/api/control',body)[0],400)
        self.assertEqual(self.store.get('enabled'),before)

    def test_research_controls_require_login_health_and_are_independent(self):
        self.start()
        self.assertEqual(self.request('/api/research/control',{'enabled':True})[0],401)
        self.request('/auth/login',{'password':self.password})
        self.assertEqual(self.request('/api/research/control',{'enabled':True})[0],409)
        self.healthy()
        self.store.set('enabled',False)
        self.assertEqual(self.request('/api/research/control',{'enabled':True})[0],200)
        self.assertTrue(self.store.get('research_enabled'))
        self.assertFalse(self.store.get('enabled'))
        data=self.request('/api/snapshot')[1]['research']
        self.assertEqual(data['cash'],100)
        self.assertEqual(len(data['strategies']),4)
        self.assertEqual(self.request('/api/research/control',{'enabled':False})[0],200)
        self.assertFalse(self.store.get('research_enabled'))
