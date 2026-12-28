#!/usr/bin/env python3
"""Stock Glass: live viewer for a Chartink screener. Standard library only.

  python3 server.py          open on this computer
  python3 server.py --lan    also reachable from a phone on the same Wi-Fi
  python3 server.py --demo   fake sample data (to preview the design)
"""
import base64
import hmac
import html
import json
import math
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCREENER_URL = "https://chartink.com/screener/copy-copy-stocks-above-40-wma-2"
# Used only if the exact filter cannot be read and scan_clause.txt is empty.
# It is guessed from the screener's title, so results can differ.
FALLBACK_CLAUSE = ("( {cash} ( weekly close > weekly wma( weekly close , 40 ) "
                   "and market cap > 1500 ) )")
HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HOSTED = "PORT" in os.environ  # web hosts such as Render set this
PORT = int(os.environ.get("PORT", 8765))
PASSWORD = os.environ.get("APP_PASSWORD", "")
DEMO = "--demo" in sys.argv


def ssl_context():
    ctx = ssl.create_default_context()
    # python.org builds on macOS often ship without root certificates
    if not ctx.cert_store_stats().get("x509_ca") and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return ctx


def make_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl_context()),
        urllib.request.HTTPCookieProcessor(CookieJar()))


def fetch(opener, url, data=None, headers=None):
    h = {"User-Agent": UA, "Accept": "*/*"}
    h.update(headers or {})
    with opener.open(urllib.request.Request(url, data=data, headers=h), timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def find_clause(page):
    """Look for the scan filter inside the screener page."""
    text = html.unescape(page)
    for key in ("atlas_query", "scan_clause"):
        for m in re.finditer(r'"%s"\s*:\s*("(?:\\.|[^"\\])*")' % key, text):
            try:
                value = json.loads(m.group(1)).strip()
            except ValueError:
                continue
            if value.startswith("("):
                return value
    m = re.search(r'<textarea[^>]*scan_clause[^>]*>\s*(\(.*?)</textarea>', text, re.S)
    return m.group(1).strip() if m else None


def saved_clause():
    try:
        with open(os.path.join(HERE, "scan_clause.txt"), encoding="utf-8") as f:
            raw = f.read().strip()
    except OSError:
        return None
    if raw.startswith("scan_clause="):  # pasted as form data
        raw = urllib.parse.parse_qs(raw).get("scan_clause", [""])[0]
    return raw if raw.startswith("(") else None


def scan():
    if DEMO:
        return demo_scan()
    opener = make_opener()
    page = fetch(opener, SCREENER_URL)
    token = re.search(r'name="csrf-token"\s+content="([^"]+)"', page)
    if not token:
        raise RuntimeError("Chartink page had no security token (site changed or blocked).")
    title = re.search(r"<title>(.*?)</title>", page, re.S)

    clause, source = saved_clause(), "file"
    if not clause:
        clause, source = find_clause(page), "page"
    if not clause:
        clause, source = FALLBACK_CLAUSE, "guess"

    body = urllib.parse.urlencode({"scan_clause": clause}).encode()
    reply = json.loads(fetch(opener, "https://chartink.com/screener/process", body, {
        "x-csrf-token": token.group(1),
        "x-requested-with": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Referer": SCREENER_URL,
    }))
    if "data" not in reply or reply.get("scan_error"):
        raise RuntimeError("Chartink rejected the filter: %s" % reply.get("scan_error", "unknown"))

    stocks = []
    for row in reply["data"]:
        symbol = str(row.get("nsecode") or row.get("bsecode") or "").strip()
        if symbol:
            stocks.append({
                "symbol": symbol,
                "name": str(row.get("name") or symbol),
                "close": row.get("close"),
                "change": row.get("per_chg"),
                "volume": row.get("volume"),
            })
    name = html.unescape(title.group(1)).split(", Technical")[0].strip() if title else "My Screener"
    return {"title": name, "stocks": stocks, "clause_source": source,
            "time": int(time.time()), "demo": False}


cache = {}
cache_lock = threading.Lock()


def yahoo_get(url):
    """Yahoo often refuses scripts, so try a few ways before giving up."""
    errors = []
    # a short User-Agent is refused less often than a full browser one
    for host in ("query1", "query2"):
        target = url.replace("query1", host)
        try:
            return json.loads(fetch(make_opener(), target, headers={"User-Agent": "Mozilla/5.0"}))
        except Exception as e:
            errors.append(str(e))
        try:  # curl ships with macOS and Windows and is sometimes let through
            out = subprocess.run(["curl", "-sSf", "--max-time", "20", "-A", "Mozilla/5.0", target],
                                 capture_output=True, check=True, timeout=25)
            return json.loads(out.stdout)
        except subprocess.CalledProcessError as e:
            errors.append(e.stderr.decode("utf-8", "replace").strip())
        except Exception as e:
            errors.append(str(e))
    raise RuntimeError("Yahoo: " + errors[-1][:120])


yahoo_slots = threading.Semaphore(2)  # go gently, there are hundreds of stocks


def load_history(symbol, interval):
    if DEMO:
        return demo_history(symbol, interval)
    suffix = ".BO" if symbol.isdigit() else ".NS"
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
           % (urllib.parse.quote(symbol + suffix),
              "10y" if interval == "1mo" else "5y", interval))  # monthly WMA needs more years
    with yahoo_slots:
        res = yahoo_get(url)["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    return [[t, o, h, l, c] for t, o, h, l, c in
            zip(res.get("timestamp", []), q["open"], q["high"], q["low"], q["close"])
            if None not in (o, h, l, c)]


def history(symbol, interval="1wk"):
    """Weekly or daily candles for 5 years. Successes and failures are both remembered
    for a while, so the live refresh does not flood Yahoo."""
    with cache_lock:
        hit = cache.get((symbol, interval))
    if hit and time.time() < hit[0]:
        if isinstance(hit[1], str):
            raise RuntimeError(hit[1])
        return hit[1]
    try:
        rows = load_history(symbol, interval)
    except Exception as e:
        with cache_lock:
            cache[symbol, interval] = (time.time() + 60, str(e))
        raise
    with cache_lock:
        cache[symbol, interval] = (time.time() + 600, rows)
    return rows


DEMO_NAMES = ["Reliance Industries", "Tata Consultancy", "HDFC Bank", "Infosys", "ICICI Bank",
              "Bharti Airtel", "State Bank of India", "Larsen & Toubro", "ITC", "Titan Company",
              "Sun Pharma", "Maruti Suzuki"]
DEMO_SYMS = ["RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK", "BHARTIARTL", "SBIN", "LT",
             "ITC", "TITAN", "SUNPHARMA", "MARUTI"]


def demo_history(symbol, interval="1wk"):
    count, gap = {"1d": (1250, 86400), "1mo": (120, 2629800)}.get(interval, (260, 604800))
    rnd = random.Random(symbol + interval)
    price, rows, now = rnd.uniform(200, 3000), [], int(time.time())
    for i in range(count):
        o = price
        price *= math.exp(rnd.gauss(0.003, 0.028))
        rows.append([now - (count - 1 - i) * gap, o, max(o, price) * 1.015,
                     min(o, price) * 0.985, price])
    return rows


def demo_scan():
    stocks = []
    for name, sym in zip(DEMO_NAMES, DEMO_SYMS):
        rows = demo_history(sym)
        stocks.append({"symbol": sym, "name": name, "close": round(rows[-1][4], 2),
                       "change": round(random.uniform(-3, 5), 2),
                       "volume": random.randint(100000, 9000000)})
    return {"title": "Stocks above 40 wma + mkt cap above 1500", "stocks": stocks,
            "clause_source": "demo", "time": int(time.time()), "demo": True}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200):
        self.send(code, json.dumps(obj).encode(), "application/json")

    def allowed(self):
        """With APP_PASSWORD set, ask for it (any username)."""
        if not PASSWORD:
            return True
        try:
            kind, value = self.headers.get("Authorization", "").split(" ", 1)
            given = base64.b64decode(value).split(b":", 1)[1]
            return kind == "Basic" and hmac.compare_digest(given, PASSWORD.encode())
        except (ValueError, IndexError):
            return False

    def do_GET(self):
        if not self.allowed():
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Stock Glass"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        url = urllib.parse.urlparse(self.path)
        try:
            if url.path == "/":
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    self.send(200, f.read(), "text/html; charset=utf-8")
            elif url.path == "/api/scan":
                self.send_json(scan())
            elif url.path == "/api/history":
                query = urllib.parse.parse_qs(url.query)
                symbol = query.get("symbol", [""])[0]
                interval = query.get("interval", [""])[0]
                if interval not in ("1d", "1mo"):
                    interval = "1wk"
                if not re.fullmatch(r"[A-Za-z0-9&_\-]{1,30}", symbol):
                    return self.send_json({"error": "bad symbol"}, 400)
                self.send_json({"rows": history(symbol, interval)})
            else:
                self.send_json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("Error:", e)
            self.send_json({"error": str(e)}, 502)


def main():
    lan = "--lan" in sys.argv
    try:
        server = ThreadingHTTPServer(("0.0.0.0" if lan or HOSTED else "127.0.0.1", PORT), Handler)
    except OSError:
        print("Port %d is busy. Is the app already running? Open http://localhost:%d" % (PORT, PORT))
        return
    url = "http://localhost:%d" % PORT
    print("Stock Glass is running:", url)
    if lan:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            print("On your phone (same Wi-Fi): http://%s:%d" % (s.getsockname()[0], PORT))
        except OSError:
            print("Could not detect your Wi-Fi address.")
        finally:
            s.close()
    print("Keep this window open. Press Ctrl+C to stop.")
    if "--no-open" not in sys.argv and not HOSTED:
        threading.Timer(0.6, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
