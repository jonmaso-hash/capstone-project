"""
REHEARSAL ONLY (runner side): a local proxy so headless Chrome can print the report pages of the production-mode web
container (DEBUG=False, SSL redirect on). Every request is forwarded to the web container with the headers the
production proxy sets (X-Forwarded-Proto: https, Host) and the test founder's session cookie, which is read from a
file and never printed. GET only.  argv: listen_port upstream_port session_file
"""
import http.client
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN, UPSTREAM, SESSION_FILE = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
SESSION = open(SESSION_FILE).read().strip()
HOP = {'connection', 'keep-alive', 'transfer-encoding', 'content-encoding', 'content-length'}


class Proxy(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        conn = http.client.HTTPConnection('127.0.0.1', UPSTREAM, timeout=60)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'cookie', 'accept-encoding')}
        headers.update({'Host': f'localhost:{UPSTREAM}', 'X-Forwarded-Proto': 'https', 'Cookie': f'sessionid={SESSION}'})
        conn.request('GET', self.path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() not in HOP and k.lower() != 'strict-transport-security':
                self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        conn.close()


if __name__ == '__main__':
    ThreadingHTTPServer(('127.0.0.1', LISTEN), Proxy).serve_forever()
