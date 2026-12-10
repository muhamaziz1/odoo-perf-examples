# -*- coding: utf-8 -*-
"""Tiny JSON-RPC client for Odoo 18 (standard library only). Shared by the lab scripts."""
import json
import time
import urllib.request


class Odoo:
    def __init__(self, base, db, login, password):
        self.base = base.rstrip('/')
        self.cookie = None
        res = self._post('/web/session/authenticate', {'db': db, 'login': login, 'password': password})
        if not res.get('result'):
            raise SystemExit('login failed: %s' % str(res.get('error'))[:200])
        self.uid = res['result']['uid']

    def _post(self, path, params):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': params}).encode(),
            headers={'Content-Type': 'application/json'})
        if self.cookie:
            req.add_header('Cookie', self.cookie)
        with urllib.request.urlopen(req, timeout=600) as r:
            ck = r.headers.get('Set-Cookie')
            if ck and not self.cookie:
                self.cookie = ck.split(';')[0]
            return json.loads(r.read().decode())

    def call(self, model, method, *args, **kwargs):
        """Call a model method; returns (result, milliseconds). Raises on an Odoo error."""
        t = time.perf_counter()
        res = self._post('/web/dataset/call_kw/%s/%s' % (model, method),
                         {'model': model, 'method': method, 'args': list(args), 'kwargs': kwargs})
        ms = (time.perf_counter() - t) * 1000
        if res.get('error'):
            raise RuntimeError(str(res['error'].get('data', {}).get('message', res['error']))[:300])
        return res['result'], ms


def pct(values, p):
    """Nearest-rank percentile."""
    s = sorted(values)
    if not s:
        return float('nan')
    k = max(0, min(len(s) - 1, int(round(p / 100.0 * len(s) + 0.5)) - 1))
    return s[k]
