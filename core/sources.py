"""Shared, per-run source collectors.

Every provider call goes through SourceSession.fetch(): identical requests in one run are fetched once,
calls are bounded per provider, outcomes are logged, and the raw response is captured losslessly in
v2_payloads. Offline mode makes zero provider calls.
"""
import io
import json
import threading
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import pandas as pd

from core import lake
from core.metrics import safe_float as _num      # '', 'null', NaN and junk are missing (None), never 0

PROVIDER_LIMITS = {"eia": 5, "tceq": 2, "cftc": 2, "yahoo": 2, "fred": 2, "forexfactory": 1, "goldapi": 1, "akshare": 1,
                   "ebay": 1, "cme": 1,
                   "cboe": 1, "finra": 1, "treasury": 1, "rss": 6,
                   "federalreserve": 1, "nyfed": 2,
                   "sec": 2, "alpaca": 3, "wikipedia": 1, "gdelt": 1,
                   "coinmetrics": 1, "bgeometrics": 1, "coinalyze": 1, "deribit": 2, "coinbase": 1, "kraken": 1, "defillama": 1}


class SourceUnavailable(Exception):
    def __init__(self, source, outcome, detail=""):
        super().__init__(f"{source}: {outcome} {detail}".strip())
        self.source, self.outcome, self.detail = source, outcome, detail


class SourceSession:
    def __init__(self, conn, run_id, *, offline=False):
        self.conn = conn
        self.run_id = run_id
        self.offline = offline
        self._memo = {}
        self._locks = {}
        self._sem = {p: threading.Semaphore(n) for p, n in PROVIDER_LIMITS.items()}
        self._guard = threading.Lock()
        self.calls = {}           # provider -> attempted network calls
        self.cache_hits = {}      # provider -> dedup hits
        self.errors = []
        self.payload_bytes = 0

    def _count(self, table, provider):
        with self._guard:
            table[provider] = table.get(provider, 0) + 1

    def _semaphore(self, provider):
        """The concurrency limit for a provider. One that is not in PROVIDER_LIMITS shares a single default
        Semaphore(1), created on first use, so its requests are bounded like the listed providers' are."""
        with self._guard:
            return self._sem.setdefault(provider, threading.Semaphore(1))

    def fetch(self, provider, request, fn, *, kind, fmt, capture, source_date=None):
        """fn() -> result. capture(result) -> (bytes, parsed_or_None, coverage_or_None).
        Returns (result, payload_id)."""
        key = lake.dumps({"p": provider, "r": request})
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            if key in self._memo:
                self._count(self.cache_hits, provider)
                ok, value = self._memo[key]
                if ok:
                    return value
                raise value
            if self.offline:
                err = SourceUnavailable(provider, "offline", "network disabled for this run")
                self._memo[key] = (False, err)
                raise err
            started = lake.utc_now_iso()
            t0 = time.monotonic()
            self._count(self.calls, provider)
            with self._semaphore(provider):
                try:
                    result = fn()
                except Exception as e:
                    elapsed = int((time.monotonic() - t0) * 1000)
                    detail = lake.redact(f"{type(e).__name__}: {e}")
                    lake.log_fetch(self.conn, run_id=self.run_id, source=provider, request=request,
                                   started_at=started, elapsed_ms=elapsed, outcome="error", detail=detail)
                    self.errors.append({"source": provider, "request": request, "error": detail[:500]})
                    err = e if isinstance(e, SourceUnavailable) else SourceUnavailable(provider, "error", detail[:300])
                    self._memo[key] = (False, err)
                    raise err
            elapsed = int((time.monotonic() - t0) * 1000)
            payload_id = None
            outcome = "ok"
            try:
                content, parsed, coverage = capture(result)
                if content is not None:
                    self.payload_bytes += len(content)
                    payload_id = lake.store_payload(
                        self.conn, source=provider, kind=kind, content=content, fmt=fmt, request=request,
                        fetched_at=started, source_date=source_date, parsed=parsed, coverage=coverage,
                        run_id=self.run_id)
                else:
                    outcome = "ok_not_captured" if kind == "auth" else "empty"
            except Exception as e:  # capture failure must be visible, not masked
                self.errors.append({"source": provider, "request": request, "error": lake.redact(f"capture failed: {e}")})
                outcome = "capture_failed"
            lake.log_fetch(self.conn, run_id=self.run_id, source=provider, request=request, started_at=started,
                           elapsed_ms=elapsed, outcome=outcome, payload_id=payload_id)
            value = (result, payload_id)
            self._memo[key] = (True, value)
            return value

    def stats(self):
        return {"calls": dict(self.calls), "dedup_hits": dict(self.cache_hits), "errors": list(self.errors),
                "payload_bytes": self.payload_bytes}


# ---------------------------------------------------------------- capture helpers
def _frame_capture(df):
    if df is None:
        return None, None, None
    buf = io.StringIO()
    df.to_csv(buf)
    return buf.getvalue().encode(), None, {"rows": int(len(df))}


# ---------------------------------------------------------------- Yahoo
def yf_history(s, symbol, period="7d", interval="1d", *, start=None, end=None, prepost=False):
    """start/end (YYYY-MM-DD) replace period; prepost adds extended-hours bars. Both stay out of the request when unused."""
    import yfinance as yf

    def call():
        kw = {"start": start, "end": end} if start else {"period": period}
        df = yf.Ticker(symbol).history(interval=interval, prepost=prepost, **kw)
        if df is None or df.empty:
            raise SourceUnavailable("yahoo", "empty", f"{symbol} {start or period}/{interval}")
        return df
    req = {"fn": "history", "symbol": symbol, "period": period, "interval": interval}
    if start:
        req.update(start=start, end=end)
    if prepost:
        req["prepost"] = True
    df, pid = s.fetch("yahoo", req, call, kind="ohlcv", fmt="csv", capture=_frame_capture)
    return df, pid


def yf_shares(s, symbol):
    """Shares outstanding history (a Series indexed by report time, since 2000) of one stock."""
    import yfinance as yf

    def call():
        sr = yf.Ticker(symbol).get_shares_full(start="2000-01-01")
        if sr is None or len(sr) == 0:
            raise SourceUnavailable("yahoo", "empty", f"{symbol} shares")
        return sr
    sr, pid = s.fetch("yahoo", {"fn": "shares", "symbol": symbol}, call, kind="shares", fmt="csv",
                      capture=lambda r: _frame_capture(r.to_frame("shares")))
    return sr, pid


def yf_splits(s, symbol):
    """Stock splits of one stock (a Series of ratios by date; empty when it never split)."""
    import yfinance as yf
    sr, _ = s.fetch("yahoo", {"fn": "splits", "symbol": symbol}, lambda: yf.Ticker(symbol).splits, kind="splits", fmt="csv",
                    capture=lambda r: _frame_capture(r.to_frame("ratio")))
    return sr


def alpaca_bars(s, key, secret, symbol, start, end):
    """1-minute bars (all-market SIP feed, split/dividend adjusted) for one US symbol, start..end (YYYY-MM-DD), every page.
    Market data only: the keys are never used to trade."""
    import requests
    if not key or not secret:
        raise SourceUnavailable("alpaca", "not_configured", "ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY missing")

    def call():
        rows, token = [], None
        while True:
            params = {"symbols": symbol, "timeframe": "1Min", "start": start, "end": end, "limit": 10000,
                      "adjustment": "all", "feed": "sip"}
            if token:
                params["page_token"] = token
            r = requests.get("https://data.alpaca.markets/v2/stocks/bars", timeout=30, params=params,
                             headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
            if r.status_code != 200:
                raise SourceUnavailable("alpaca", f"http_{r.status_code}", f"{symbol} {start}")
            body = r.json()
            rows += (body.get("bars") or {}).get(symbol) or []
            token = body.get("next_page_token")
            if not token:
                break
        if not rows:
            raise SourceUnavailable("alpaca", "empty", f"{symbol} {start}..{end}")
        df = pd.DataFrame(rows).rename(columns={"o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"})
        df.index = pd.to_datetime(df.pop("t"), utc=True)
        return df[["Open", "High", "Low", "Close", "Volume"]]
    return s.fetch("alpaca", {"fn": "bars", "symbol": symbol, "start": start, "end": end}, call, kind="ohlcv", fmt="csv",
                   capture=_frame_capture)


ALPACA_OFF_EXCHANGE = "D"      # SIP exchange code of FINRA ADF/TRF prints: trades reported off-exchange (dark pools, internalizers)
# Prints that are not a regular trade at the time shown: average price (W), derivatively priced (4), qualified
# contingent (7), contingent (V), prior reference price (P), official close/open reports (M, Q).
# ponytail: one code set for both tapes; split per tape (`z`) if a CTA/UTP code clash shows up in the stored blocks
ALPACA_NON_REGULAR = frozenset("W47VPMQ")


def last_sessions(now=None, n=1):
    """The `n` latest complete NYSE sessions before today (New York), newest first, as (date, start, end): the
    whole New York calendar day, extended hours included, in UTC. A session that ended under 15 minutes ago is
    skipped (Alpaca's free plan refuses SIP data that recent)."""
    from core.market_calendar import NEW_YORK, is_trading_day
    now = now or datetime.now(timezone.utc)
    d, out = now.astimezone(NEW_YORK).date(), []
    while len(out) < n:
        d -= timedelta(days=1)
        if is_trading_day(d):
            start = datetime(d.year, d.month, d.day, tzinfo=NEW_YORK)
            nxt = d + timedelta(days=1)
            end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=NEW_YORK).astimezone(timezone.utc)
            if end <= now - timedelta(minutes=15):
                out.append((d, start.astimezone(timezone.utc), end))
    return out


def alpaca_block_trades(key, secret, symbol, start, end, min_size):
    """Every SIP (all-market) trade of `symbol` in [start, end) from Alpaca, keeping only prints of `min_size` shares
    or more, so a whole session pages through without holding the tape. The free plan allows SIP history whose end
    is 15+ minutes old. Corrected or cancelled prints (`u` set) and non-regular ones (ALPACA_NON_REGULAR) are not
    blocks. Returns (frame, scanned): a UTC-indexed frame with price, size, side ("N": the tape has no aggressor),
    exchange, conditions; scanned = trades read. Market data only: the keys are never used to trade."""
    import requests
    if not key or not secret:
        raise SourceUnavailable("alpaca", "not_configured", "ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY missing")
    rows, token, scanned, waits = [], None, 0, 0
    while True:
        params = {"start": start.isoformat(), "end": end.isoformat(), "limit": 10000, "feed": "sip"}
        if token:
            params["page_token"] = token
        r = requests.get(f"https://data.alpaca.markets/v2/stocks/{symbol}/trades", timeout=30, params=params,
                         headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        if r.status_code == 429 and waits < 5:      # free plan: 200 requests a minute; 5 waits per page
            waits += 1
            time.sleep(min(_num(r.headers.get("Retry-After")) or 15, 60))
            continue
        waits = 0
        if r.status_code != 200:
            raise SourceUnavailable("alpaca", f"http_{r.status_code}", f"{symbol} trades {start:%Y-%m-%d}")
        body = r.json()
        trades = body.get("trades") or []
        scanned += len(trades)
        rows += [t for t in trades if (t.get("s") or 0) >= min_size and not t.get("u")
                 and not ALPACA_NON_REGULAR.intersection(t.get("c") or [])]
        token = body.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=["t", "p", "s", "x", "c"]).rename(
        columns={"p": "price", "s": "size", "x": "exchange", "c": "conditions"})
    df.index = pd.to_datetime(df.pop("t"), utc=True, format="ISO8601")
    df["side"] = "N"
    df["conditions"] = df["conditions"].map(lambda c: " ".join(c) if isinstance(c, list) else (c or ""))
    return df, scanned


def alpaca_trades(s, key, secret, symbol, start, end, min_size):
    """alpaca_block_trades() through the session (deduplicated, logged, the block prints captured).
    Returns (frame, scanned, payload_id)."""
    if not key or not secret:
        raise SourceUnavailable("alpaca", "not_configured", "ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY missing")
    req = {"fn": "trades", "feed": "sip", "symbol": symbol, "start": start.isoformat(), "end": end.isoformat(),
           "min_size": min_size}
    (df, scanned), pid = s.fetch("alpaca", req, lambda: alpaca_block_trades(key, secret, symbol, start, end, min_size),
                                 kind="trades", fmt="csv",
                                 capture=lambda r: (r[0].to_csv().encode(), None, {"rows": len(r[0]), "scanned": r[1]}))
    return df, scanned, pid


def yf_quote(s, symbol):
    """Last close + change vs previous close from a 7-day daily history (weekend-safe)."""
    try:
        df, pid = yf_history(s, symbol, "7d", "1d")
    except SourceUnavailable as e:
        return {"symbol": symbol, "value": None, "change": None, "status": "missing", "reason": str(e),
                "source": "yahoo"}
    closes = df["Close"].dropna()
    if closes.empty:
        return {"symbol": symbol, "value": None, "change": None, "status": "missing",
                "reason": "no closes", "source": "yahoo", "payload_id": pid}
    last_ts = closes.index[-1]
    return {"symbol": symbol, "value": float(closes.iloc[-1]),
            "change": float(closes.iloc[-1] - closes.iloc[-2]) if len(closes) > 1 else None,
            "prev_close": float(closes.iloc[-2]) if len(closes) > 1 else None,
            "observed_at": pd.Timestamp(last_ts).isoformat(), "status": "fresh", "reason": None,
            "source": "yahoo", "payload_id": pid}


def yf_option_chains(s, symbol):
    """Every current expiration, each fetched once; reused for GEX, max pain and selections."""
    import yfinance as yf
    t = yf.Ticker(symbol)

    def list_exps():
        exps = list(t.options or [])
        if not exps:
            raise SourceUnavailable("yahoo", "empty", f"no expirations for {symbol}")
        return exps
    exps, _ = s.fetch("yahoo", {"fn": "options", "symbol": symbol}, list_exps, kind="option_expirations",
                      fmt="json", capture=lambda r: (json.dumps(r).encode(), None, {"expirations": len(r)}))
    chains, payloads, failed = {}, {}, []
    for exp in exps:
        def call(exp=exp):
            ch = t.option_chain(exp)
            return {"calls": ch.calls, "puts": ch.puts}

        def cap(r, exp=exp):
            c = r["calls"].assign(side="call")
            p = r["puts"].assign(side="put")
            both = pd.concat([c, p], ignore_index=True)
            both["expiration"] = exp
            return both.to_csv(index=False).encode(), None, {"calls": len(c), "puts": len(p)}
        try:
            r, pid = s.fetch("yahoo", {"fn": "option_chain", "symbol": symbol, "expiration": exp}, call,
                             kind="option_chain", fmt="csv", capture=cap)
            chains[exp] = r
            payloads[exp] = pid
        except SourceUnavailable as e:
            failed.append({"expiration": exp, "error": str(e)})
    return {"expirations": exps, "chains": chains, "payloads": payloads, "failed": failed}


# ---------------------------------------------------------------- FRED
def fred_series(s, series_id, api_key, limit=300):
    import requests
    if not api_key:
        raise SourceUnavailable("fred", "not_configured", "FRED_API_KEY missing")

    def call():
        for attempt in range(2):                      # one bounded retry for transient 5xx
            r = requests.get("https://api.stlouisfed.org/fred/series/observations", timeout=15, params={
                "series_id": series_id, "api_key": api_key, "file_type": "json", "sort_order": "desc", "limit": limit})
            if r.status_code < 500 or attempt == 1:
                break
            time.sleep(2)
        if r.status_code != 200:
            raise SourceUnavailable("fred", f"http_{r.status_code}", series_id)
        return r.json()

    def cap(j):
        return json.dumps(j).encode(), None, {"observations": len(j.get("observations", []))}
    data, pid = s.fetch("fred", {"series_id": series_id, "limit": limit, "sort": "desc"}, call, kind="fred_series",
                        fmt="json", capture=cap)
    obs = [{"date": o["date"], "value": float(o["value"])} for o in data.get("observations", []) if o["value"] != "."]
    return obs, pid


def fred_long_series(s, series_id, api_key):
    """Full history of a FRED series as a date-indexed Series (the API's page limit is 100000 rows). Built on fred_series, so it goes
    through SourceSession.fetch(); a stored capture of the same request under 30 days old is reused (offline: any stored capture)."""
    if not api_key and not s.offline:
        raise SourceUnavailable("fred", "not_configured", "FRED_API_KEY missing")
    with lake._WRITE_LOCK:
        row = s.conn.execute("""SELECT payload_id, fetched_at FROM v2_payloads WHERE kind = 'fred_series' AND request_json LIKE ? AND request_json LIKE ?
                                ORDER BY fetched_at DESC LIMIT 1""", (f'%"series_id": "{series_id}"%', '%"limit": 100000%')).fetchone()
    obs = None
    if row and row["fetched_at"]:
        f = datetime.fromisoformat(row["fetched_at"])
        if s.offline or datetime.now(timezone.utc) - (f if f.tzinfo else f.replace(tzinfo=timezone.utc)) < timedelta(days=30):
            with lake._WRITE_LOCK:
                _, content = lake.load_payload(s.conn, row["payload_id"])
            if content:
                s._count(s.cache_hits, "fred")
                obs = [{"date": o["date"], "value": float(o["value"])} for o in json.loads(content).get("observations", []) if o["value"] != "."]
    if obs is None:
        obs, _ = fred_series(s, series_id, api_key, limit=100000)
    return pd.Series({pd.Timestamp(o["date"]): o["value"] for o in obs}, dtype=float).sort_index()


def fred_deltas(obs, divisor=1.0):
    """Legacy offsets in valid observations (1D=1, 1W=5, 1M=21, 1Y=252). Missing history -> None."""
    if not obs:
        return None
    vals = [o["value"] / divisor for o in obs]
    latest = vals[0]

    def back(n):
        return latest - vals[n] if len(vals) > n else None
    return {"latest": latest, "date": obs[0]["date"], "1D": back(1), "1W": back(5), "1M": back(21), "1Y": back(252)}


# ---------------------------------------------------------------- ForexFactory calendar
FF_URLS = {"thisweek": "https://nfs.faireconomy.media/ff_calendar_thisweek.xml",
           "nextweek": "https://nfs.faireconomy.media/ff_calendar_nextweek.xml"}


def ff_calendar(s, week):
    import requests

    def call():
        r = requests.get(FF_URLS[week], headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if r.status_code != 200:
            raise SourceUnavailable("forexfactory", f"http_{r.status_code}", week)
        root = ET.fromstring(r.content)   # validity is decided by parsing, not by Content-Type
        if root.tag != "weeklyevents" and not root.findall("event"):
            raise SourceUnavailable("forexfactory", "invalid", "not a calendar feed")
        return r.content

    def cap(content):
        return content, None, None
    content, pid = s.fetch("forexfactory", {"week": week}, call, kind="calendar_xml", fmt="xml", capture=cap)
    events = []
    for ev in ET.fromstring(content).findall("event"):
        events.append({k: (ev.findtext(k) or "").strip() for k in
                       ("title", "country", "date", "time", "impact", "forecast", "previous", "actual", "url")})
    return events, pid


# ---------------------------------------------------------------- GoldAPI / SGE
def goldapi_spot(s, api_key, metal="XAG"):
    import requests
    if not api_key:
        raise SourceUnavailable("goldapi", "not_configured", "GOLD_API_KEY missing")

    def call():
        r = requests.get(f"https://www.goldapi.io/api/{metal}/USD", timeout=10,
                         headers={"x-access-token": api_key, "Content-Type": "application/json"})
        if r.status_code != 200:
            raise SourceUnavailable("goldapi", f"http_{r.status_code}", r.text[:200])
        j = r.json()
        if j.get("price") is None:
            raise SourceUnavailable("goldapi", "invalid", "no price field")
        return j
    j, pid = s.fetch("goldapi", {"metal": metal}, call, kind="spot_quote", fmt="json",
                     capture=lambda r: (json.dumps(r).encode(), None, None))
    ts = j.get("timestamp")
    return {"value": float(j["price"]), "change": j.get("ch"),
            "observed_at": datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None,
            "status": "fresh", "reason": None, "source": "goldapi", "payload_id": pid}


def _with_timeout(fn, seconds, source, what):
    """Run a library call that has no timeout of its own on a daemon thread; give up after `seconds`."""
    box = {}

    def target():
        try:
            box["value"] = fn()
        except Exception as e:           # surfaced below
            box["error"] = e
    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join(seconds)
    if th.is_alive():
        raise SourceUnavailable(source, "timeout", f"{what} exceeded {seconds}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def sge_silver_benchmark(s):
    def call():
        import akshare as ak
        df = _with_timeout(ak.spot_silver_benchmark_sge, 45, "akshare", "SGE benchmark")
        if df is None or df.empty:
            raise SourceUnavailable("akshare", "empty", "SGE benchmark")
        return df
    df, pid = s.fetch("akshare", {"fn": "spot_silver_benchmark_sge"}, call, kind="sge_benchmark", fmt="csv",
                      capture=lambda d: (d.to_csv(index=False).encode(), None, {"rows": len(d)}))
    fixes = sge_fixes(df)
    latest = df.iloc[-1]
    price, session = _sge_row_price(latest)
    return {"value": price, "session": session, "date": str(latest[df.columns[0]]),
            "unit": "CNY/kg", "status": "fresh" if price else "missing", "source": "akshare:SGE",
            "payload_id": pid, "history": fixes}


def _sge_row_price(row):
    """(CNY/kg, session) of one benchmark row: the late-session price when above 0, else the early-session price."""
    evening, morning = row.get("晚盘价"), row.get("早盘价")
    if evening is not None and pd.notna(evening) and float(evening) > 0:
        return float(evening), "evening"
    return (float(morning) if morning is not None and pd.notna(morning) else None), "morning"


def sge_fixes(df):
    """Every row of the benchmark frame as {"date", "cny_per_kg", "session"} (a row with no price or no readable date is skipped)."""
    out = []
    for _, row in df.iterrows():
        try:
            price, session = _sge_row_price(row)
            date = str(pd.Timestamp(row[df.columns[0]]).date())
        except (ValueError, TypeError):     # one unreadable row is skipped; it must not cost the rest of the history
            continue
        if price is not None and date != "NaT":
            out.append({"date": date, "cny_per_kg": price, "session": session})
    return out


# ---------------------------------------------------------------- eBay
def ebay_listings(s, app_id, cert_id, item_ids):
    import base64
    import requests
    if not app_id or not cert_id:
        raise SourceUnavailable("ebay", "not_configured", "EBAY_APP_ID/EBAY_CERT_ID missing")

    def token_call():
        auth = base64.b64encode(f"{app_id}:{cert_id}".encode()).decode()
        r = requests.post("https://api.ebay.com/identity/v1/oauth2/token", timeout=15,
                          headers={"Content-Type": "application/x-www-form-urlencoded", "Authorization": f"Basic {auth}"},
                          data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"})
        r.raise_for_status()
        return r.json()["access_token"]
    # The token is a credential: never captured.
    token, _ = s.fetch("ebay", {"fn": "oauth_token"}, token_call, kind="auth", fmt="none",
                       capture=lambda r: (None, None, None))
    listings, errors = [], []
    for item_id in item_ids:
        def call(item_id=item_id):
            r = requests.get("https://api.ebay.com/buy/browse/v1/item/get_item_by_legacy_id", timeout=15,
                             params={"legacy_item_id": item_id},
                             headers={"Authorization": f"Bearer {token}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
            if r.status_code == 404:
                raise SourceUnavailable("ebay", "not_found", item_id)
            r.raise_for_status()
            return r.json()
        try:
            j, pid = s.fetch("ebay", {"fn": "get_item_by_legacy_id", "item_id": item_id}, call, kind="listing",
                             fmt="json", capture=lambda r: (json.dumps(r).encode(), None, None))
            listings.append({"item_id": item_id, "raw": j, "payload_id": pid})
        except SourceUnavailable as e:
            errors.append({"item_id": item_id, "error": str(e)})
        time.sleep(0.1)
    return listings, errors


# ---------------------------------------------------------------- Forecast Lab sources
def cftc_cot(s, dataset, contract_code, since):
    """CFTC Commitments of Traders via the public Socrata API (no key). dataset: 72hh-3qpy (disaggregated
    futures-only) or gpe5-46if (traders in financial futures, futures-only)."""
    import requests

    def call():
        r = requests.get(f"https://publicreporting.cftc.gov/resource/{dataset}.json", timeout=30, params={
            "$where": f"cftc_contract_market_code='{contract_code}' AND report_date_as_yyyy_mm_dd >= '{since}'",
            "$order": "report_date_as_yyyy_mm_dd ASC", "$limit": 5000})
        r.raise_for_status()
        rows = r.json()
        if not rows:
            raise SourceUnavailable("cftc", "empty", f"{dataset}/{contract_code}")
        return rows
    rows, pid = s.fetch("cftc", {"dataset": dataset, "code": contract_code, "since": since}, call, kind="cot",
                        fmt="json", capture=lambda r: (json.dumps(r).encode(), None, {"rows": len(r)}))
    return rows, pid


def ishares_slv(s):
    """Ounces in trust and premium/discount from the iShares SLV product page."""
    import html as _html
    import re
    import requests

    def call():
        r = requests.get("https://www.ishares.com/us/products/239855/ishares-silver-trust-fund",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        return r.text
    text, pid = s.fetch("ishares", {"page": "SLV"}, call, kind="etf_page", fmt="html",
                        capture=lambda t: (t.encode(), None, None))
    t = _html.unescape(text)

    def field(label):
        m = re.search(re.escape(label) + r'","formattedValue":"([-\d.,]+)"', t)
        if not m:
            return None, None
        d = re.search(r'"formattedAsOfDate":"([^"]+)"', t[m.end():m.end() + 600])
        return float(m.group(1).replace(",", "")), (d.group(1) if d else None)
    oz, oz_date = field("Ounces in Trust")
    prem, _ = field("Premium/Discount")
    if oz is None:
        raise SourceUnavailable("ishares", "parse", "ounces in trust not found")
    from datetime import datetime as _dt
    return {"ounces_in_trust": oz, "as_of": _dt.strptime(oz_date, "%b %d, %Y").date().isoformat() if oz_date else None,
            "premium_discount_pct": prem, "status": "fresh", "source": "ishares.com", "payload_id": pid}


# ---------------------------------------------------------------- Bitcoin tab sources (no key; core/bitcoin.py)
COINMETRICS_METRICS = "PriceUSD,CapMrktCurUSD,CapMVRVCur,SplyCur,HashRate"     # CapRealUSD needs a paid key (403): realized cap is derived


def coinmetrics_btc(s, start):
    """Coin Metrics community API v4: BTC daily rows from `start` (YYYY-MM-DD), every page -> ([{time, PriceUSD, ...}], payload_id).
    The free tier answers the metrics above; CapRealUSD is forbidden without a key."""
    import requests

    def call():
        rows, url, params = [], "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics", {
            "assets": "btc", "metrics": COINMETRICS_METRICS, "frequency": "1d", "start_time": start, "page_size": 10000}
        for _ in range(10):
            r = requests.get(url, params=params, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                raise SourceUnavailable("coinmetrics", f"http_{r.status_code}", r.text[:200])
            j = r.json()
            rows += j.get("data") or []
            url, params = j.get("next_page_url"), None
            if not url:
                break
        if not rows:
            raise SourceUnavailable("coinmetrics", "empty", start)
        return rows
    return s.fetch("coinmetrics", {"asset": "btc", "metrics": COINMETRICS_METRICS, "start": start}, call,
                   kind="coinmetrics_full" if start < "2010-01-01" else "coinmetrics_tail", fmt="json", capture=_rows_capture)


def deribit_ticker(s, instrument="BTC-PERPETUAL"):
    """Deribit public ticker of the perpetual: funding_8h, current_funding, open_interest (USD), mark and index price."""
    r, pid = s.fetch("deribit", {"ticker": instrument}, lambda: _get_json("deribit", instrument, "https://www.deribit.com/api/v2/public/ticker",
                     {"instrument_name": instrument})["result"], kind="deribit_ticker", fmt="json",
                     capture=lambda x: (json.dumps(x).encode(), None, None))
    return r, pid


def deribit_funding_history(s, start_ms, end_ms, instrument="BTC-PERPETUAL"):
    """Hourly funding rows (interest_8h = the 8-hour rate in force) of one window; the API returns at most 744 rows (31 days)."""
    return s.fetch("deribit", {"funding": instrument, "start": start_ms, "end": end_ms}, lambda: _get_json(
        "deribit", "funding history", "https://www.deribit.com/api/v2/public/get_funding_rate_history",
        {"instrument_name": instrument, "start_timestamp": start_ms, "end_timestamp": end_ms})["result"],
        kind="deribit_funding", fmt="json", capture=_rows_capture)


def deribit_dvol(s, start_ms, end_ms):
    """DVOL (Deribit's 30-day implied volatility index of BTC) daily candles [ts, open, high, low, close]."""
    return s.fetch("deribit", {"dvol": "BTC", "start": start_ms, "end": end_ms}, lambda: _get_json(
        "deribit", "dvol", "https://www.deribit.com/api/v2/public/get_volatility_index_data",
        {"currency": "BTC", "resolution": 86400, "start_timestamp": start_ms, "end_timestamp": end_ms})["result"]["data"],
        kind="deribit_dvol", fmt="json", capture=_rows_capture)


BGEOMETRICS_METRICS = {"sopr": "sopr", "sth_sopr": "sth-sopr", "sth_realized_price": "sth-realized-price", "liquidations": "btc-liquidations-1d",
                       "funding": "funding-rate", "open_interest": "open-interest-futures"}


def bgeometrics_series(s, metric, start, end):
    """One BGeometrics (bitcoin-data.com, free, no key) metric over [start, end] -> (rows as the API returns them, payload_id). The free plan
    allows 10 requests an hour and 15 a day per IP and serves data ~6 days old, so a capture under a day old is reused (offline: any age):
    a pipeline that runs three times a day makes the six calls once."""
    path = BGEOMETRICS_METRICS[metric]
    hit = _stored_payload(s, f"bgeometrics_{metric}", 1)
    if hit:
        return json.loads(hit[1]), hit[0]
    return s.fetch("bgeometrics", {"metric": path, "start": start, "end": end}, lambda: _get_json(
        "bgeometrics", path, f"https://bitcoin-data.com/v1/{path}", {"startday": start, "endday": end}),
        kind=f"bgeometrics_{metric}", fmt="json", capture=_rows_capture)


def coinalyze(s, endpoint, symbols, start, end, interval="daily"):
    """Coinalyze (free key, 40 calls a minute) liquidation / open-interest / funding-rate history of perpetual symbols -> [{symbol, history}]."""
    import config
    import requests
    if not config.COINALYZE_API_KEY:
        raise SourceUnavailable("coinalyze", "not_configured", "COINALYZE_API_KEY not set")

    def go():
        r = requests.get(f"https://api.coinalyze.net/v1/{endpoint}-history", timeout=60, headers={"api_key": config.COINALYZE_API_KEY, "User-Agent": "market-terminal"},
                         params={"symbols": symbols, "interval": interval, "from": start, "to": end, "convert_to_usd": "true"})
        if r.status_code != 200:
            raise SourceUnavailable("coinalyze", f"http_{r.status_code}", endpoint)
        return r.json()
    return s.fetch("coinalyze", {"endpoint": endpoint, "symbols": symbols, "start": start, "end": end}, go, kind=f"coinalyze_{endpoint}", fmt="json", capture=_rows_capture)


def ishares_ibit(s):
    """Shares outstanding and NAV of the iShares Bitcoin Trust (IBIT) from its product page. Only the two data blocks are kept in the capture."""
    import html as _html
    import re
    from datetime import datetime as _dt

    def call():
        import requests
        r = requests.get("https://www.ishares.com/us/products/333011/ishares-bitcoin-trust-etf", headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        t = _html.unescape(r.text)
        a = re.search(r'"sharesOutstanding":\{[^{}]*?"formattedValue":"([\d,]+)"[^{}]*?"formattedAsOfDate":"([^"]+)"', t)
        b = re.search(r'"navAmount":\{[^{}]*?"asOfDate":(\d{8})[^{}]*?"value":([\d.]+)', t)
        if not (a and b):
            raise SourceUnavailable("ishares", "parse", "IBIT shares outstanding or NAV not found")
        return {"shares_outstanding": float(a.group(1).replace(",", "")), "shares_as_of": _dt.strptime(a.group(2), "%b %d, %Y").date().isoformat(),
                "nav": float(b.group(2)), "nav_as_of": _dt.strptime(b.group(1), "%Y%m%d").date().isoformat()}
    return s.fetch("ishares", {"page": "IBIT"}, call, kind="etf_page_excerpt", fmt="json", capture=lambda x: (json.dumps(x).encode(), None, None))


def coinbase_btc_usd(s):
    """Coinbase Exchange BTC-USD last trade price."""
    r, pid = s.fetch("coinbase", {"ticker": "BTC-USD"}, lambda: _get_json("coinbase", "BTC-USD", "https://api.exchange.coinbase.com/products/BTC-USD/ticker"),
                     kind="exchange_ticker", fmt="json", capture=lambda x: (json.dumps(x).encode(), None, None))
    return {"price": _num(r.get("price")), "time": r.get("time")}, pid


def kraken_btc_usdt(s):
    """Kraken BTC-USDT last trade price (the Coinbase premium's other leg: dollars vs Tether)."""
    def call():
        j = _get_json("kraken", "XBTUSDT", "https://api.kraken.com/0/public/Ticker", {"pair": "XBTUSDT"})
        if j.get("error"):
            raise SourceUnavailable("kraken", "error", str(j["error"])[:200])
        return next(iter(j["result"].values()))
    r, pid = s.fetch("kraken", {"ticker": "XBTUSDT"}, call, kind="exchange_ticker", fmt="json", capture=lambda x: (json.dumps(x).encode(), None, None))
    return {"price": _num((r.get("c") or [None])[0])}, pid


def defillama_stablecoin(s, coin_id, keep=120):
    """Circulating supply (USD) of one DefiLlama stablecoin (1 = USDT, 2 = USDC) -> ([{date, usd}], payload_id); the capture keeps the last `keep` days."""
    def call():
        rows = _get_json("defillama", f"stablecoin {coin_id}", "https://stablecoins.llama.fi/stablecoincharts/all", {"stablecoin": coin_id})
        out = []
        for x in rows:
            v = _num(((x.get("totalCirculatingUSD") or {}).get("peggedUSD")))
            if v is not None and x.get("date"):
                out.append({"date": datetime.fromtimestamp(int(x["date"]), timezone.utc).date().isoformat(), "usd": v})
        if not out:
            raise SourceUnavailable("defillama", "empty", f"stablecoin {coin_id}")
        return out
    return s.fetch("defillama", {"stablecoin": coin_id}, call, kind="stablecoin_supply", fmt="json",
                   capture=lambda r: (json.dumps(r[-keep:]).encode(), None, {"rows": len(r), "kept": keep}))


def fomc_calendar(s):
    """FOMC decision dates (last day of each meeting) from federalreserve.gov."""
    import re
    import requests
    from datetime import date as _date

    def call():
        r = requests.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        return r.text
    text, pid = s.fetch("federalreserve", {"page": "fomccalendars"}, call, kind="fomc_calendar", fmt="html",
                        capture=lambda t: (t.encode(), None, None))
    months = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                          "September", "October", "November", "December"], 1)}
    dates = []
    parts = re.split(r"(\d{4}) FOMC Meetings", text)
    for i in range(1, len(parts) - 1, 2):
        year, block = int(parts[i]), parts[i + 1]
        for mon, days in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<',
                                    block, re.S):
            last_mon = mon.split("/")[-1].strip()
            nums = re.findall(r"\d+", days)
            if last_mon in months and nums:
                try:
                    dates.append(_date(year, months[last_mon], int(nums[-1])).isoformat())
                except ValueError:
                    pass
    if len(dates) < 8:
        raise SourceUnavailable("federalreserve", "parse", f"only {len(dates)} FOMC dates parsed")
    return sorted(set(dates)), pid


def fred_release_dates(s, release_id, api_key, start):
    """Scheduled + past release dates for a FRED release (e.g. 10 = CPI)."""
    import requests
    if not api_key:
        raise SourceUnavailable("fred", "not_configured", "FRED_API_KEY missing")

    def call():
        r = requests.get("https://api.stlouisfed.org/fred/release/dates", timeout=20, params={
            "release_id": release_id, "api_key": api_key, "file_type": "json", "realtime_start": start,
            "include_release_dates_with_no_data": "true", "limit": 1000, "sort_order": "asc"})
        r.raise_for_status()
        return r.json()
    j, pid = s.fetch("fred", {"release_dates": release_id, "start": start}, call, kind="fred_release_dates",
                     fmt="json", capture=lambda r: (json.dumps(r).encode(), None, None))
    return sorted({d["date"] for d in j.get("release_dates", [])}), pid


def yf_total_assets(s, symbol):
    import yfinance as yf

    def call():
        info = yf.Ticker(symbol).info or {}
        v = info.get("totalAssets")
        if not v:
            raise SourceUnavailable("yahoo", "empty", f"totalAssets for {symbol}")
        return {"symbol": symbol, "total_assets": float(v)}
    d, pid = s.fetch("yahoo", {"fn": "totalAssets", "symbol": symbol}, call, kind="fund_info", fmt="json",
                     capture=lambda r: (json.dumps(r).encode(), None, None))
    return d["total_assets"]


# ---------------------------------------------------------------- Diesel & Refining sources (public, no key)
def last_eia_release(now=None):
    """Most recent scheduled WPSR publication (Wednesday 10:30 ET; allow until 11:00 for file updates)."""
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    now = (now or datetime.now(timezone.utc)).astimezone(et)
    d = now - timedelta(days=(now.weekday() - 2) % 7)
    rel = d.replace(hour=11, minute=0, second=0, microsecond=0)
    if rel > now:
        rel -= timedelta(days=7)
    return rel.astimezone(timezone.utc)


def _cached_eia(s, series_id):
    """Reuse a previously captured EIA file when no newer weekly release can exist since it was fetched."""
    with lake._WRITE_LOCK:
        row = s.conn.execute("""SELECT payload_id, fetched_at FROM v2_payloads WHERE kind = 'eia_weekly'
                                AND request_json LIKE ? ORDER BY fetched_at DESC LIMIT 1""", (f'%"series": "{series_id}"%',)).fetchone()
    if not row or not row["fetched_at"]:
        return None
    fetched = datetime.fromisoformat(row["fetched_at"])
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    if fetched < last_eia_release():
        return None
    with lake._WRITE_LOCK:
        _, content = lake.load_payload(s.conn, row["payload_id"])
    if not content or not (content.startswith(b"\xd0\xcf\x11\xe0") or content[:1] == b"{"):
        return None
    s._count(s.cache_hits, "eia")
    return content, row["payload_id"]


EIA_API_LENGTH = 5000      # the API's row limit; weekly series start in 1982 (~2,300 rows), so this is the full history


def _eia_truncated(content):
    """True for an API capture that holds fewer rows than the series has (older runs asked for 700 weeks)."""
    if content[:1] != b"{":
        return False
    resp = json.loads(content).get("response", {})
    try:
        return int(resp.get("total") or 0) > len(resp.get("data") or [])
    except (TypeError, ValueError):
        return False


def _eia_parse(content):
    """EIA series content -> Series. Accepts the API v2 JSON or the public dnav .xls history file."""
    if content[:1] == b"{":
        rows = json.loads(content)["response"]["data"]
        ser = pd.Series({pd.Timestamp(r["period"]): float(r["value"]) for r in rows if r.get("value") is not None})
        return ser.sort_index()
    df = pd.read_excel(io.BytesIO(content), sheet_name="Data 1", skiprows=2, engine="xlrd")
    return pd.Series(pd.to_numeric(df.iloc[:, 1], errors="coerce").values, index=pd.to_datetime(df.iloc[:, 0])).dropna().sort_index()


def eia_weekly(s, series_id):
    """EIA weekly series, full history: API v2 when EIA_API_KEY is set, else the public dnav .xls history file.
    Data changes once a week, so a capture newer than the last scheduled release is reused (no request)."""
    import requests
    from config import EIA_API_KEY
    cached = _cached_eia(s, series_id)
    if cached and not _eia_truncated(cached[0]):
        content, pid = cached
        return _eia_parse(content), pid
    if EIA_API_KEY:
        def api_call():
            r = requests.get(f"https://api.eia.gov/v2/seriesid/PET.{series_id}.W", timeout=40,
                             params={"api_key": EIA_API_KEY, "length": EIA_API_LENGTH})
            if r.status_code != 200 or not r.content.startswith(b"{"):
                raise SourceUnavailable("eia", f"http_{r.status_code}", series_id)
            if not json.loads(r.content).get("response", {}).get("data"):
                raise SourceUnavailable("eia", "empty", series_id)
            return r.content
        try:
            content, pid = s.fetch("eia", {"series": series_id, "freq": "weekly", "via": "api_v2"}, api_call,
                                   kind="eia_weekly", fmt="json", capture=lambda c: (c, None, None))
            return _eia_parse(content), pid
        except SourceUnavailable:
            pass                                    # fall back to the public history file

    def call():
        r = requests.get(f"https://www.eia.gov/dnav/pet/hist_xls/{series_id}w.xls", timeout=40,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200 or not r.content.startswith(b"\xd0\xcf\x11\xe0"):
            raise SourceUnavailable("eia", f"http_{r.status_code}", series_id)
        return r.content
    content, pid = s.fetch("eia", {"series": series_id, "freq": "weekly"}, call, kind="eia_weekly", fmt="xls",
                           capture=lambda c: (c, None, None))
    return _eia_parse(content), pid


def eia_refinery_capacity(s):
    """Operable atmospheric crude capacity (barrels per calendar day) per refinery, EIA Refinery Capacity Report."""
    import requests
    from datetime import date as _d
    with lake._WRITE_LOCK:
        row = s.conn.execute("""SELECT payload_id, fetched_at, coverage_json FROM v2_payloads WHERE kind = 'refinery_capacity'
                                ORDER BY fetched_at DESC LIMIT 1""").fetchone()
    if row and row["fetched_at"]:
        f = datetime.fromisoformat(row["fetched_at"])
        f = f if f.tzinfo else f.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - f < timedelta(days=30):      # annual report: monthly refresh is plenty
            with lake._WRITE_LOCK:
                _, content = lake.load_payload(s.conn, row["payload_id"])
            if content and content.startswith(b"PK"):
                s._count(s.cache_hits, "eia")
                year = json.loads(row["coverage_json"] or "{}").get("year")
                d = pd.read_excel(io.BytesIO(content))
                c = d[(d["PRODUCT"] == "TOTAL OPERABLE CAPACITY") & d["SUPPLY"].str.contains("calendar day", case=False, na=False)]
                t = c.groupby(["COMPANY_NAME", "SITE", "STATE_NAME", "PADD"], as_index=False)["QUANTITY"].sum()
                return t.rename(columns={"QUANTITY": "capacity_bpd"}), year, row["payload_id"]

    def call():
        last = None
        for yy in (_d.today().year % 100, _d.today().year % 100 - 1):
            r = requests.get(f"https://www.eia.gov/petroleum/refinerycapacity/refcap{yy:02d}.xlsx", timeout=60,
                             headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and r.content.startswith(b"PK"):
                return {"year": 2000 + yy, "content": r.content}
            last = r.status_code
        raise SourceUnavailable("eia", f"http_{last}", "refinery capacity report")
    res, pid = s.fetch("eia", {"file": "refcap"}, call, kind="refinery_capacity", fmt="xlsx",
                       capture=lambda r: (r["content"], None, {"year": r["year"]}))
    d = pd.read_excel(io.BytesIO(res["content"]))
    c = d[(d["PRODUCT"] == "TOTAL OPERABLE CAPACITY") & d["SUPPLY"].str.contains("calendar day", case=False, na=False)]
    t = c.groupby(["COMPANY_NAME", "SITE", "STATE_NAME", "PADD"], as_index=False)["QUANTITY"].sum()
    return t.rename(columns={"QUANTITY": "capacity_bpd"}), res["year"], pid


def cboe_putcall(s, day):
    """CBOE daily market statistics for one trading day -> (equity put/call ratio, payload_id). The CDN answers 403 for a day with no file."""
    import requests
    day = str(day)

    def call():
        r = requests.get(f"https://cdn.cboe.com/data/us/options/market_statistics/daily/{day}_daily_options", timeout=30,
                         headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            raise SourceUnavailable("cboe", f"http_{r.status_code}", day)
        return r.content
    content, pid = s.fetch("cboe", {"day": day, "stat": "daily_options"}, call, kind="cboe_daily_stats", fmt="json",
                           capture=lambda c: (c, None, None), source_date=day)
    try:
        ratio = next(float(x["value"]) for x in json.loads(content)["ratios"] if x["name"] == "EQUITY PUT/CALL RATIO")
    except (StopIteration, KeyError, TypeError, ValueError) as e:
        raise SourceUnavailable("cboe", "parse", f"{day}: no equity put/call ratio ({type(e).__name__})")
    return ratio, pid


def finra_short_volume(s, day, symbol="SPY"):
    """FINRA consolidated daily short sale volume for one symbol -> (ShortVolume / TotalVolume, payload_id)."""
    import requests
    day = str(day).replace("-", "")

    def call():
        r = requests.get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day}.txt", timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            raise SourceUnavailable("finra", f"http_{r.status_code}", day)
        return r.text

    def cap(text):      # the file is ~535 KB a day: keep only the header and the requested symbol's line
        rows = text.splitlines()
        keep = [l for l in rows[1:] if l.split("|")[1:2] == [symbol]][:1]
        return "\n".join(rows[:1] + keep).encode(), None, {"rows_in_file": len(rows) - 1, "kept": [symbol]}
    text, pid = s.fetch("finra", {"day": day, "symbol": symbol}, call, kind="finra_short_volume", fmt="txt", capture=cap)
    for line in text.splitlines()[1:]:
        f = line.split("|")
        if len(f) >= 5 and f[1] == symbol:
            try:
                short, total = float(f[2]), float(f[4])
            except ValueError:
                break
            if total > 0:
                return short / total, pid
            break
    raise SourceUnavailable("finra", "parse", f"{day}: {symbol} absent or zero total volume")


def _get_json(provider, what, url, params=None):
    import requests
    r = requests.get(url, params=params, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    if r.status_code != 200:
        raise SourceUnavailable(provider, f"http_{r.status_code}", what)
    return r.json()


def _rows_capture(rows):
    return json.dumps(rows).encode(), None, {"rows": len(rows)}


def auction_row(x):
    """One TreasuryDirect security record -> a compact auction row. TreasuryDirect has no auctionDate field: the auction
    date is the competitive close date. `term` is a coupon's original term (a reopened 20-year bond stays a 20-year) but a
    bill's own term (a 4-week bill can reopen a 17-week bill). Bills quote a discount rate (high_rate) and an investment
    rate, coupons a high yield. The `auctionDate`, `securityType` and `offeringAmount` keys keep the provider's spelling for the Chaos supply levers."""
    day = (x.get("auctionDate") or x.get("competitiveAuctionCloseDate") or "")[:10] or None
    awarded = [_num(x.get(k)) for k in ("primaryDealersCompetitiveParAwarded", "directBiddersCompetitiveParAwarded",
                                         "indirectBiddersCompetitiveParAwarded")]
    comp = sum(awarded) if None not in awarded else None
    share = lambda v: round(v / comp * 100, 2) if v is not None and comp else None
    size = _num(x.get("offeringAmount"))
    return {"auctionDate": day, "securityType": x.get("securityType"), "offeringAmount": x.get("offeringAmount"),
            "date": day, "cusip": x.get("cusip"), "term": x.get("securityTerm") if x.get("type") in ("Bill", "CMB") else x.get("originalSecurityTerm") or x.get("securityTerm"),
            "type": x.get("type"),
            "reopening": x.get("reopening") == "Yes", "issue_date": (x.get("issueDate") or "")[:10] or None,
            "size_bn": size / 1e9 if size is not None else None, "bid_to_cover": _num(x.get("bidToCoverRatio")),
            "high_yield": _num(x.get("highYield")), "high_rate": _num(x.get("highRate")),
            "investment_rate": _num(x.get("investmentRate")), "median_yield": _num(x.get("medianYield") or x.get("medianRate")),
            "low_yield": _num(x.get("lowYield") or x.get("lowRate")),
            "dealer_pct": share(awarded[0]), "direct_pct": share(awarded[1]), "indirect_pct": share(awarded[2])}


def treasury_auctions(s, days=60):
    """Treasury auctions announced or held in the last `days` days (TreasuryDirect) as auction_row()s."""
    def call():
        rows = _get_json("treasury", "auctions", "https://www.treasurydirect.gov/TA_WS/securities/auctioned", {"format": "json", "days": days})
        if not rows:
            raise SourceUnavailable("treasury", "empty", "auctions")
        return rows
    rows, pid = s.fetch("treasury", {"fn": "auctions", "days": days}, call, kind="treasury_auctions", fmt="json", capture=_rows_capture)
    return [auction_row(x) for x in rows], pid


def treasury_auction_search(s, start, end):
    """Every Treasury auction whose security record falls between two dates (TreasuryDirect search, ~450 a year) as auction_row()s."""
    rows, pid = s.fetch("treasury", {"fn": "auction_search", "start": str(start), "end": str(end)},
                        lambda: _get_json("treasury", "auction_search", "https://www.treasurydirect.gov/TA_WS/securities/search",
                                          {"startDate": str(start), "endDate": str(end), "format": "json"}),
                        kind="treasury_auctions", fmt="json", capture=_rows_capture)
    return [auction_row(x) for x in rows], pid


def treasury_upcoming(s):
    """Announced auctions not yet held (TreasuryDirect) as auction_row()s; results fields are empty until the auction."""
    rows, pid = s.fetch("treasury", {"fn": "upcoming"}, lambda: _get_json("treasury", "upcoming",
                        "https://www.treasurydirect.gov/TA_WS/securities/upcoming", {"format": "json"}),
                        kind="treasury_upcoming", fmt="json", capture=_rows_capture)
    return [auction_row(x) for x in rows], pid


BUYBACK_KEYS = ("operation_date", "settlement_date", "operation_type", "security_type", "maturity_bucket", "max_par_amt_redeemed",
                "total_par_amt_offered", "total_par_amt_accepted", "nbr_issues_accepted", "nbr_issues_eligible")


def treasury_buybacks(s, since):
    """Treasury buyback operations since a date, newest first (Fiscal Data), including announced ones not yet held.
    Amounts are USD strings; 'null' until the operation's results are out."""
    since = str(since)

    def call():
        j = _get_json("treasury", "buybacks", "https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/od/buybacks_operations",
                      {"filter": f"operation_date:gte:{since}", "sort": "-operation_date", "page[size]": 1000})
        if (j.get("meta") or {}).get("total-pages", 1) > 1:     # ponytail: one page of 1000 covers ~8 years of operations
            raise SourceUnavailable("treasury", "truncated", "buybacks: more than one page")
        return j.get("data", [])
    rows, pid = s.fetch("treasury", {"fn": "buybacks", "since": since}, call, kind="treasury_buybacks", fmt="json", capture=_rows_capture)
    return [{k: x.get(k) for k in BUYBACK_KEYS} for x in rows], pid


NYFED = "https://markets.newyorkfed.org/api"


def nyfed_repo_ops(s, start, end):
    """Every NY Fed repo (Standing Repo Facility, term repo) and reverse repo operation with results between two dates, raw rows."""
    rows, pid = s.fetch("nyfed", {"fn": "rp", "start": str(start), "end": str(end)},
                        lambda: _get_json("nyfed", "rp", f"{NYFED}/rp/results/search.json",
                                          {"startDate": str(start), "endDate": str(end)})["repo"]["operations"],
                        kind="nyfed_repo_ops", fmt="json", capture=_rows_capture)
    return rows, pid


def nyfed_ref_rates(s, start, end):
    """NY Fed reference rates (SOFR, TGCR, BGCR, EFFR, OBFR) between two dates: rate, percentiles, volume, raw rows."""
    rows, pid = s.fetch("nyfed", {"fn": "rates", "start": str(start), "end": str(end)},
                        lambda: _get_json("nyfed", "rates", f"{NYFED}/rates/all/search.json",
                                          {"startDate": str(start), "endDate": str(end)})["refRates"],
                        kind="nyfed_ref_rates", fmt="json", capture=_rows_capture)
    return rows, pid


def yf_long_history(s, symbol):
    """Full daily Close history (period=max) as a date-indexed Series. It changes by one row a day and the event study does not need
    today's row, so a capture under 30 days old is reused (offline: any stored capture)."""
    with lake._WRITE_LOCK:
        row = s.conn.execute("""SELECT payload_id, fetched_at FROM v2_payloads WHERE kind = 'ohlcv' AND request_json LIKE ? AND request_json LIKE ?
                                ORDER BY fetched_at DESC LIMIT 1""", (f'%"symbol": "{symbol}"%', '%"period": "max"%')).fetchone()
    if row and row["fetched_at"]:
        f = datetime.fromisoformat(row["fetched_at"])
        if s.offline or datetime.now(timezone.utc) - (f if f.tzinfo else f.replace(tzinfo=timezone.utc)) < timedelta(days=30):
            with lake._WRITE_LOCK:
                _, content = lake.load_payload(s.conn, row["payload_id"])
            if content:
                s._count(s.cache_hits, "yahoo")
                df = pd.read_csv(io.BytesIO(content), index_col=0)
                return pd.Series(df["Close"].values, index=pd.to_datetime(df.index, utc=True).tz_localize(None).normalize()).dropna()
    df, _ = yf_history(s, symbol, "max", "1d")
    c = df["Close"].dropna()
    return pd.Series(c.values, index=pd.DatetimeIndex(c.index).tz_localize(None).normalize())


def _stored_payload(s, kind, max_days):
    """(payload_id, content) of the newest stored capture of `kind` that is under `max_days` old (offline: any age), else None."""
    with lake._WRITE_LOCK:
        row = s.conn.execute("SELECT payload_id, fetched_at FROM v2_payloads WHERE kind = ? ORDER BY fetched_at DESC LIMIT 1", (kind,)).fetchone()
    if not row or not row["fetched_at"]:
        return None
    f = datetime.fromisoformat(row["fetched_at"])
    if not s.offline and datetime.now(timezone.utc) - (f if f.tzinfo else f.replace(tzinfo=timezone.utc)) >= timedelta(days=max_days):
        return None
    with lake._WRITE_LOCK:
        _, content = lake.load_payload(s.conn, row["payload_id"])
    if not content:
        return None
    s._count(s.cache_hits, kind)
    return row["payload_id"], content


def fed_speeches(s):
    """Every Federal Reserve speech since 2006 from the one JSON file the Fed publishes -> ([{date, speaker, title}], payload_id).
    The list changes by a few entries a week, so a capture under 7 days old is reused (offline: any stored capture)."""
    import requests
    hit = _stored_payload(s, "fed_speeches", 7)
    if hit:
        pid, content = hit
    else:
        def call():
            r = requests.get("https://www.federalreserve.gov/json/ne-speeches.json", timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code != 200:
                raise SourceUnavailable("federalreserve", f"http_{r.status_code}", "speeches")
            return r.content
        content, pid = s.fetch("federalreserve", {"page": "ne-speeches"}, call, kind="fed_speeches", fmt="json",
                               capture=lambda c: (c, None, None))
    try:
        rows = json.loads(content.decode("utf-8-sig"))
        out = [{"date": datetime.strptime(x["d"].split()[0], "%m/%d/%Y").date().isoformat(), "speaker": x.get("s") or "",
                "title": x.get("t") or ""} for x in rows if (x.get("d") or "").strip()]      # "10/8/2026 4:30:00 AM"; older entries are date only
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        raise SourceUnavailable("federalreserve", "parse", f"speeches list ({type(e).__name__})")
    if not out:
        raise SourceUnavailable("federalreserve", "empty", "no dated speeches")
    return out, pid


# ---------------------------------------------------------------- SEC EDGAR (insider filings)
def _sec_headers():
    import config
    if not config.SEC_USER_AGENT.strip():
        raise SourceUnavailable("sec", "not_configured", "SEC_USER_AGENT missing")
    return {"User-Agent": config.SEC_USER_AGENT.strip(), "Accept-Encoding": "gzip, deflate"}


def _sec_get(url):
    import requests
    r = requests.get(url, timeout=30, headers=_sec_headers())
    if r.status_code != 200:
        raise SourceUnavailable("sec", f"http_{r.status_code}", url.rsplit("/", 1)[-1])
    return r.content


def sec_company_tickers(s):
    """ticker -> 10-digit CIK for every SEC registrant with a ticker. A capture under 30 days old is reused (offline: any stored capture)."""
    hit = _stored_payload(s, "sec_company_tickers", 30)
    if hit:
        pid, content = hit
    else:
        _sec_headers()
        content, pid = s.fetch("sec", {"fn": "company_tickers"}, lambda: _sec_get("https://www.sec.gov/files/company_tickers.json"),
                               kind="sec_company_tickers", fmt="json", capture=lambda c: (c, None, None))
    try:
        return {v["ticker"].upper(): f"{int(v['cik_str']):010d}" for v in json.loads(content).values()}, pid
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        raise SourceUnavailable("sec", "parse", f"company tickers ({type(e).__name__})")


def sec_submissions(s, cik, since="1900-01-01"):
    """Form 4 filings of one issuer filed on or after `since` -> ([{accession, filing_date, primary_document}], payload_id).
    `filings.recent` holds about the last 1,000 filings; the older ones sit in extra files, fetched only when `since` reaches back to them."""
    cik = f"{int(cik):010d}"

    def get(name):
        content, pid = s.fetch("sec", {"fn": "submissions", "file": name}, lambda: _sec_get(f"https://data.sec.gov/submissions/{name}"),
                               kind="sec_submissions", fmt="json", capture=lambda c: (c, None, None))
        try:
            return json.loads(content), pid
        except ValueError as e:
            raise SourceUnavailable("sec", "parse", f"{name} ({type(e).__name__})")
    _sec_headers()
    top, pid = get(f"CIK{cik}.json")
    try:
        parts = [top["filings"]["recent"]]
        for f in top["filings"].get("files", []):
            if f.get("filingTo", "9999") >= since:
                parts.append(get(f["name"])[0])
        rows = [{"accession": acc, "filing_date": d, "primary_document": doc}
                for p in parts for form, d, acc, doc in zip(p["form"], p["filingDate"], p["accessionNumber"], p["primaryDocument"])
                if form == "4" and d >= since]
    except (KeyError, TypeError) as e:
        raise SourceUnavailable("sec", "parse", f"submissions CIK{cik} ({type(e).__name__})")
    return sorted(rows, key=lambda r: r["filing_date"]), pid


def parse_form4(content):
    """Ownership XML -> {issuer_cik, owner, is_officer, is_director, officer_title, transactions[{date, code, acquired, shares, price}]}.
    Only non-derivative transaction rows are read. The first reporting owner describes the filing. A missing price stays None."""
    def text(node, path):
        n = node.find(path)
        return n.text.strip() if n is not None and n.text and n.text.strip() else None

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    try:
        root = ET.fromstring(content)
        own = root.find("reportingOwner")
        rel = own.find("reportingOwnerRelationship")
        tx = []
        for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
            tx.append({"date": text(t, "transactionDate/value"), "code": text(t, "transactionCoding/transactionCode"),
                       "acquired": text(t, "transactionAmounts/transactionAcquiredDisposedCode/value") == "A",
                       "shares": num(text(t, "transactionAmounts/transactionShares/value")),
                       "price": num(text(t, "transactionAmounts/transactionPricePerShare/value"))})
        return {"issuer_cik": text(root, "issuer/issuerCik"), "owner": text(own, "reportingOwnerId/rptOwnerName"),
                "is_officer": text(rel, "isOfficer") in ("1", "true"), "is_director": text(rel, "isDirector") in ("1", "true"),
                "officer_title": text(rel, "officerTitle"), "transactions": tx}
    except (ET.ParseError, AttributeError) as e:
        raise SourceUnavailable("sec", "parse", f"ownership XML ({type(e).__name__})")


def sec_form4(s, cik, accession, primary_document):
    """One Form 4 -> (parse_form4 dict, payload_id). `primaryDocument` may name the rendered view (xslF345X05/doc.xml): the raw XML is the file in the filing folder."""
    doc = str(primary_document).rsplit("/", 1)[-1]
    url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{str(accession).replace('-', '')}/{doc}"
    _sec_headers()
    content, pid = s.fetch("sec", {"fn": "form4", "accession": accession}, lambda: _sec_get(url), kind="sec_form4", fmt="xml",
                           capture=lambda c: (c, None, {"accession": accession}))
    return parse_form4(content), pid


def tceq_feed(s):
    """TCEQ Air Emission Event Reports RSS (hourly refreshed, ~5 days of events)."""
    import requests

    def call():
        r = requests.get("https://www2.tceq.texas.gov/oce/eer/RSSDataFeed.xml", timeout=30,
                         headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        ET.fromstring(r.content)
        return r.content
    content, pid = s.fetch("tceq", {"feed": "RSSDataFeed"}, call, kind="tceq_rss", fmt="xml",
                           capture=lambda c: (c, None, None))
    items = []
    for it in ET.fromstring(content).findall(".//item"):
        title = (it.findtext("title") or "").strip()
        m = __import__("re").match(r"(\d+)\s*-\s*(RN\d+)\s+(.*)", title)
        items.append({"event_id": m.group(1) if m else None, "rn": m.group(2) if m else None,
                      "name": (m.group(3) if m else title).strip(), "link": it.findtext("link"),
                      "published": it.findtext("pubDate")})
    return items, pid


def rss_feed(s, name, url):
    """One RSS/Atom feed -> ([{title, url, published_at}], payload_id). Titles, links and timestamps only; an entry
    without a parseable date has published_at None (never invented)."""
    import calendar
    import feedparser
    import requests

    def entries(content):
        d = feedparser.parse(content)
        if d.bozo and not d.entries:
            raise SourceUnavailable("rss", "invalid", name)
        out = []
        for e in d.entries:
            title, link = (e.get("title") or "").strip(), (e.get("link") or "").strip()
            t = e.get("published_parsed") or e.get("updated_parsed")
            if title and link:
                out.append({"title": title, "url": link, "published_at":
                            datetime.fromtimestamp(calendar.timegm(t), timezone.utc).isoformat() if t else None})
        return out

    def call():
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        if r.status_code != 200:
            raise SourceUnavailable("rss", f"http_{r.status_code}", name)
        return r.content, entries(r.content)
    (content, items), pid = s.fetch("rss", {"feed": name, "url": url}, call, kind="rss_xml", fmt="xml",
                                    capture=lambda r: (r[0], None, {"items": len(r[1])}))
    return items, pid


def tceq_event(s, event_id):
    """Parse one TCEQ event detail page into structured fields."""
    import html as _html
    import re
    import requests

    def call():
        r = requests.get("https://www2.tceq.texas.gov/oce/eer/index.cfm", timeout=30,
                         params={"fuseaction": "main.getDetails", "target": event_id}, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        return r.text
    text, pid = s.fetch("tceq", {"event": event_id}, call, kind="tceq_event", fmt="html",
                        capture=lambda t: (t.encode(), None, None))
    t = _html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "|", text)))
    t = re.sub(r"(\|\s*)+", "|", t)

    def between(a, b):
        i = t.find(a)
        if i < 0:
            return None
        j = t.find(b, i + len(a)) if b else -1
        v = t[i + len(a): j if j > 0 else i + len(a) + 600]
        return v.strip(" |") or None
    units = between("Process Unit or Area Common Names", "List of Air Contaminant")
    return {"event_id": str(event_id), "name": between("Regulated Entity Name:", "RN:"), "rn": between("RN:", "Physical Location"),
            "location": between("Physical Location:", "County:"), "county": between("County:", "Event/Activity Type"),
            "event_type": between("Event/Activity Type:", "Date and Time"),
            "start": between("Date and Time Event Discovered or Scheduled Activity Start:", "Date and Time Event or Scheduled"),
            "end": between("Date and Time Event or Scheduled Activity Ended:", "Event Duration"),
            "duration": between("Event Duration:", "Process Unit"), "units": units,
            "cause": between("Reason for Scheduled Activity:", "Actions Taken"),
            "notified": between("Initial Notification Date/Time:", "Method:"), "payload_id": pid,
            "url": f"https://www2.tceq.texas.gov/oce/eer/index.cfm?fuseaction=main.getDetails&target={event_id}"}
