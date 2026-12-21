"""
REHEARSAL ONLY: a simulated Stripe API for the IC Memo release rehearsal. No Stripe account, key or network is used.

Answers only what the app's product checkout calls: GET /v1/products, GET /v1/prices, GET /v1/prices/<id>,
POST /v1/checkout/sessions and GET /v1/checkout/sessions/<id>. The catalog (FAKE_STRIPE_CATALOG, JSON list of
{"name", "amount"}) is the app's own product names and prices, so the app's catalog check runs unchanged. Every
request is appended to <state>/stripe_calls.jsonl (method, path, status; never headers). Anything else returns 404.

Payment is never taken here: the rehearsal driver sends a signed checkout.session.completed webhook (simulated).
"""
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

STATE = Path(sys.argv[2] if len(sys.argv) > 2 else '/state')
CATALOG = json.loads(os.environ.get('FAKE_STRIPE_CATALOG', '[]'))
PRODUCTS = [{'id': f'prod_rehearsal_{i}', 'object': 'product', 'name': c['name'], 'active': True}
            for i, c in enumerate(CATALOG)]
PRICES = {f'price_rehearsal_{i}': {'id': f'price_rehearsal_{i}', 'object': 'price', 'product': f'prod_rehearsal_{i}',
                                    'active': True, 'currency': 'usd', 'unit_amount': c['amount'], 'type': 'one_time'}
          for i, c in enumerate(CATALOG)}
SESSIONS = {}
LOCK = threading.Lock()


def nested(pairs):
    """Stripe form encoding (metadata[order_id]=..., line_items[0][price]=...) -> nested dict."""
    out = {}
    for key, value in pairs:
        parts = key.replace(']', '').split('[')
        node = out
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    return out


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        with LOCK, open(STATE / 'stripe_calls.jsonl', 'a', encoding='utf-8') as f:
            f.write(json.dumps({'method': self.command, 'path': urlparse(self.path).path, 'status': status}) + '\n')

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlparse(self.path)
        q = dict(parse_qsl(url.query))
        if url.path == '/v1/products':
            return self._send(200, {'object': 'list', 'url': '/v1/products', 'has_more': False, 'data': PRODUCTS})
        if url.path == '/v1/prices':
            data = [p for p in PRICES.values() if not q.get('product') or p['product'] == q['product']]
            return self._send(200, {'object': 'list', 'url': '/v1/prices', 'has_more': False, 'data': data})
        if url.path.startswith('/v1/prices/') and url.path.rsplit('/', 1)[1] in PRICES:
            return self._send(200, PRICES[url.path.rsplit('/', 1)[1]])
        if url.path.startswith('/v1/checkout/sessions/') and url.path.rsplit('/', 1)[1] in SESSIONS:
            return self._send(200, SESSIONS[url.path.rsplit('/', 1)[1]])
        if url.path == '/health':
            return self._send(200, {'ok': True, 'catalog': len(PRODUCTS)})
        return self._send(404, {'error': {'message': 'not simulated', 'type': 'invalid_request_error'}})

    def do_POST(self):
        url = urlparse(self.path)
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0)).decode()
        if url.path == '/v1/checkout/sessions':
            form = nested(parse_qsl(body, keep_blank_values=True))
            price = PRICES.get(((form.get('line_items') or {}).get('0') or {}).get('price'))
            if price is None:
                return self._send(400, {'error': {'message': 'unknown price', 'type': 'invalid_request_error'}})
            sid = 'cs_test_rehearsal_' + uuid.uuid4().hex[:24]
            SESSIONS[sid] = {'id': sid, 'object': 'checkout.session', 'mode': form.get('mode'), 'status': 'open',
                             'payment_status': 'unpaid', 'currency': 'usd', 'amount_total': price['unit_amount'],
                             'metadata': form.get('metadata') or {}, 'livemode': False,
                             'url': f'https://checkout.stripe.test/c/pay/{sid}'}
            return self._send(200, SESSIONS[sid])
        return self._send(404, {'error': {'message': 'not simulated', 'type': 'invalid_request_error'}})


if __name__ == '__main__':
    STATE.mkdir(parents=True, exist_ok=True)
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 12111
    print(f'simulated Stripe API on :{port}, {len(PRODUCTS)} catalog entries', flush=True)
    ThreadingHTTPServer(('0.0.0.0', port), Handler).serve_forever()
