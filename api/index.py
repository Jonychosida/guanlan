import io, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("VERCEL", "1")
import app as guanlan
guanlan.init_db()

class _Headers(dict):
    def get(self, k, d=None):
        return super().get(k.lower(), d)

def app(environ, start_response):
    h = object.__new__(guanlan.Handler)
    import urllib.parse
    qs = environ.get("QUERY_STRING", "")
    params = urllib.parse.parse_qs(qs)
    path = params.pop("__path", [environ.get("PATH_INFO", "/")])[0]
    qs = urllib.parse.urlencode({k: v[0] for k, v in params.items()})
    h.path = path + ("?" + qs if qs else "")
    length = int(environ.get("CONTENT_LENGTH") or 0)
    body = environ["wsgi.input"].read(length) if length else b""
    h.rfile = io.BytesIO(body)
    h.wfile = io.BytesIO()
    h.headers = _Headers({"content-length": str(len(body))})
    h._status = 200
    h._headers = []
    h.send_response = lambda code, message=None: setattr(h, "_status", code)
    h.send_header = lambda k, v: h._headers.append((k, v))
    h.end_headers = lambda: None
    method = environ.get("REQUEST_METHOD", "GET")
    getattr(h, "do_" + method, h.do_GET)()
    data = h.wfile.getvalue()
    headers = [(k, v) for k, v in h._headers if k.lower() != "content-length"]
    headers.append(("Content-Length", str(len(data))))
    start_response(f"{h._status} OK", headers)
    return [data]
