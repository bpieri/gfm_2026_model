# data_health.py — connectivity + parse checks for every feed the app depends on.
# Pure Python (no Streamlit). Used by the in-app "Data Health" page AND by
# diagnose_data.py (command line). Each check returns:
#   {"name", "status": PASS|WARN|FAIL, "detail": str, "items": [dict, ...]}
import csv
import difflib
import io
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
UA = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")}
MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
          "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def _res(name, status, detail, items=None):
    return {"name": name, "status": status, "detail": detail, "items": items or []}


def _worst(statuses):
    return FAIL if FAIL in statuses else WARN if WARN in statuses else PASS


def _get(url, **kw):
    """GET -> (response|None, error|None). Never raises."""
    try:
        return requests.get(url, headers=UA, timeout=kw.pop("timeout", 20), **kw), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _month(label):
    try:
        mo, yr = str(label).strip().upper().split()
        yr = int(yr)
        return datetime(yr + 2000 if yr < 100 else yr, MONTHS[mo], 1)
    except Exception:
        return None


# ── CME forward curve (local xlsx first, URL second) ──────────────────────────
def check_cme(local_path="data/cme_forward.xlsx",
              url="https://robotamp.pythonanywhere.com/data/new_pricing/output.xlsx"):
    items, statuses = [], []
    p = Path(local_path)
    this_month = datetime.today().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def parse(raw, label):
        try:
            xls = pd.read_excel(io.BytesIO(raw), sheet_name=None)
        except Exception as e:
            items.append({"check": f"{label}: parse xlsx", "result": FAIL, "info": str(e)[:150]})
            statuses.append(FAIL)
            return
        for key in ("wti", "ulsd", "rbob"):
            df = xls.get(key)
            if df is None:
                items.append({"check": f"{label}: sheet '{key}'", "result": FAIL,
                              "info": f"missing. Sheets found: {list(xls)}"})
                statuses.append(FAIL)
                continue
            df.columns = [str(c).strip().lower() for c in df.columns]
            if "month" not in df.columns or "settle" not in df.columns:
                items.append({"check": f"{label}: sheet '{key}' columns", "result": FAIL,
                              "info": f"need month+settle, found {list(df.columns)}"})
                statuses.append(FAIL)
                continue
            rows = []
            for _, r in df.iterrows():
                dt = _month(r["month"])
                try:
                    px = float(r["settle"])
                except Exception:
                    px = None
                if dt and px and px > 0:
                    rows.append((dt, px))
            future = [x for x in rows if x[0] >= this_month]
            expired = len(rows) - len(future)
            if not future:
                st_, info = FAIL, "no current/future months with a settle price"
            else:
                first = min(future)
                st_ = WARN if expired > 0 else PASS
                info = (f"{len(future)} future months; front month {first[0]:%b %Y} "
                        f"settle {first[1]:.4f}"
                        + (f"; {expired} EXPIRED months still in file → file is stale, "
                           f"re-export it" if expired else ""))
            items.append({"check": f"{label}: '{key}'", "result": st_, "info": info})
            statuses.append(st_)

    # local file
    if p.exists():
        mt = datetime.fromtimestamp(p.stat().st_mtime)
        items.append({"check": "Local file", "result": PASS,
                      "info": f"{p} · {p.stat().st_size:,} bytes · modified {mt:%Y-%m-%d %H:%M} "
                              f"(on Streamlit Cloud this is the deploy time, not the data date)"})
        parse(p.read_bytes(), "local")
    else:
        items.append({"check": "Local file", "result": WARN,
                      "info": f"{p} not found — app will depend on the URL"})
        statuses.append(WARN)

    # URL
    resp, err = _get(url)
    if err:
        items.append({"check": "URL fetch", "result": WARN, "info": err[:150]})
        url_ok = False
    elif resp.status_code != 200:
        items.append({"check": "URL fetch", "result": WARN,
                      "info": f"HTTP {resp.status_code} (blocked? Streamlit Cloud gets 403 here)"})
        url_ok = False
    elif not resp.content.startswith(b"PK"):
        items.append({"check": "URL fetch", "result": WARN,
                      "info": f"HTTP 200 but not an xlsx. Starts: {resp.text[:80]!r}"})
        url_ok = False
    else:
        items.append({"check": "URL fetch", "result": PASS,
                      "info": f"HTTP 200 · {len(resp.content):,} bytes"})
        parse(resp.content, "url")
        url_ok = True
    statuses.append(PASS if url_ok else (WARN if p.exists() else FAIL))

    detail = ("Local file is the data source" if p.exists() else "No local file") + \
             ("; URL reachable" if url_ok else "; URL not reachable")
    return _res("CME forward curve / spot (xlsx)", _worst(statuses), detail, items)


# ── AAA retail prices ─────────────────────────────────────────────────────────
def check_aaa(locations, scrape_fn):
    """scrape_fn(state_abbr) -> {metro: {regular, diesel, ...}}  (fetchers.prices._scrape_state_metros)"""
    items, statuses = [], []
    states, scraped = {}, {}

    for loc in locations:
        st_code = loc.get("aaa_state")
        if loc.get("aaa_metro") and not st_code:
            items.append({"check": f"Config: {loc['display']}", "result": FAIL,
                          "info": "has aaa_metro but NO 'aaa_state' key — fetch_location_prices "
                                  "only scrapes states listed in aaa_state, so this site gets no "
                                  "AAA data"})
            statuses.append(FAIL)
        if st_code:
            states.setdefault(st_code, []).append(loc)

    for state in sorted(states):
        metros = scrape_fn(state)
        if metros:
            scraped[state] = metros
            items.append({"check": f"AAA {state}", "result": PASS,
                          "info": f"{len(metros)} metros parsed: {', '.join(sorted(metros))[:140]}"})
            statuses.append(PASS)
        else:
            resp, err = _get(f"https://gasprices.aaa.com/?state={state}", timeout=15)
            if err:
                info = f"no metros; request failed: {err[:120]}"
            else:
                body = resp.text
                hint = ""
                low = body.lower()
                if resp.status_code in (403, 429) or "access denied" in low or "captcha" in low \
                        or "robot" in low:
                    hint = " → AAA is blocking this server (bot protection)"
                elif "<table" not in low:
                    hint = " → page has no <table>: layout changed or JS-rendered"
                info = (f"no metros parsed; HTTP {resp.status_code}, {len(body):,} bytes{hint}. "
                        f"Starts: {body[:80]!r}")
            items.append({"check": f"AAA {state}", "result": FAIL, "info": info})
            statuses.append(FAIL)

    for loc in locations:
        metro, state = loc.get("aaa_metro"), loc.get("aaa_state")
        if not metro:
            res = PASS if loc.get("manual_gas") else WARN
            items.append({"check": f"{loc['display']}", "result": res,
                          "info": "manual prices" if loc.get("manual_gas") else "no aaa_metro / manual_gas"})
            statuses.append(res)
            continue
        m = scraped.get(state, {})
        if metro in m:
            d = m[metro]
            ok = d.get("regular") and d.get("diesel")
            items.append({"check": f"{loc['display']} ← {metro}",
                          "result": PASS if ok else WARN,
                          "info": f"regular {d.get('regular')} · diesel {d.get('diesel')}"})
            statuses.append(PASS if ok else WARN)
        elif m:
            close = difflib.get_close_matches(metro, list(m), n=3, cutoff=0.4)
            items.append({"check": f"{loc['display']} ← {metro}", "result": FAIL,
                          "info": f"metro name not found on AAA {state}. Closest: {close or 'none'}. "
                                  f"Available: {sorted(m)}"})
            statuses.append(FAIL)
        elif state in states:
            fb = "manual fallback present" if loc.get("manual_gas") else "no fallback"
            items.append({"check": f"{loc['display']} ← {metro}", "result": FAIL,
                          "info": f"AAA {state} returned nothing ({fb})"})
            statuses.append(FAIL)

    bad = sum(1 for i in items if i["result"] == FAIL)
    return _res("AAA retail prices", _worst(statuses),
                f"{len(states)} states checked, {bad} failing item(s)", items)


# ── Google Sheet (specialty prices) ───────────────────────────────────────────
def check_gsheet(url, locations):
    items, statuses = [], []
    resp, err = _get(url, timeout=15)
    if err:
        return _res("Google Sheet (specialty prices)", FAIL, f"request failed: {err[:150]}")
    ctype = resp.headers.get("content-type", "")
    items.append({"check": "HTTP", "result": PASS if resp.status_code == 200 else FAIL,
                  "info": f"{resp.status_code} · {len(resp.content):,} bytes · {ctype}"})
    if resp.status_code != 200:
        return _res("Google Sheet (specialty prices)", FAIL, f"HTTP {resp.status_code}", items)
    body = resp.text.lstrip()
    if body[:1] == "<":
        items.append({"check": "Format", "result": FAIL,
                      "info": "got HTML, not CSV → sheet is not 'Published to web' as CSV, or the "
                              "link points at a sign-in page"})
        return _res("Google Sheet (specialty prices)", FAIL, "not a CSV", items)

    rows = list(csv.DictReader(io.StringIO(resp.text)))
    cols = list(rows[0].keys()) if rows else []
    need = ["location", "jet_gal", "bunker_gal", "asphalt_gal", "lpg_gal"]
    missing = [c for c in need if c not in cols]
    items.append({"check": "Columns", "result": FAIL if missing else PASS,
                  "info": f"found {cols}" + (f" · MISSING {missing}" if missing else "")})
    statuses.append(FAIL if missing else PASS)
    items.append({"check": "Rows", "result": PASS if rows else FAIL, "info": f"{len(rows)} rows"})
    statuses.append(PASS if rows else FAIL)

    by_loc = {(r.get("location") or "").strip(): r for r in rows}
    cfg = [l["display"] for l in locations]
    for n in cfg:
        r = by_loc.get(n)
        if r is None:
            close = difflib.get_close_matches(n, list(by_loc), n=2, cutoff=0.5)
            items.append({"check": f"{n}", "result": WARN,
                          "info": f"not in sheet → uses config DEFAULTS silently. Closest sheet "
                                  f"names: {close or 'none'}"})
            statuses.append(WARN)
            continue
        bad = []
        for c in need[1:]:
            try:
                v = float(str(r.get(c, "")).replace("$", "").replace(",", "").strip())
                if v != v or v <= 0:
                    bad.append(f"{c}={r.get(c)!r}")
            except ValueError:
                bad.append(f"{c}={r.get(c)!r}")
        items.append({"check": f"{n}", "result": WARN if bad else PASS,
                      "info": ("bad/blank cells → default used: " + ", ".join(bad)) if bad else
                              f"jet {r['jet_gal']} · bunker {r['bunker_gal']} · "
                              f"asphalt {r['asphalt_gal']} · lpg {r['lpg_gal']} · "
                              f"updated {r.get('last_updated', '—')}"})
        statuses.append(WARN if bad else PASS)
    extra = [k for k in by_loc if k and k not in cfg]
    if extra:
        items.append({"check": "Unmatched sheet rows", "result": WARN,
                      "info": f"in sheet but not in config (ignored): {extra}"})
        statuses.append(WARN)
    return _res("Google Sheet (specialty prices)", _worst(statuses),
                f"{len(rows)} rows, {len(cfg)} locations in config", items)


# ── EIA API ───────────────────────────────────────────────────────────────────
def check_eia(api_key):
    if not api_key:
        return _res("EIA API", WARN, "EIA_API_KEY is empty — jet/bunker/asphalt EIA fallback disabled")
    params = [("api_key", api_key), ("frequency", "weekly"), ("data[0]", "value"),
              ("facets[product][]", "EPJK"), ("facets[process][]", "PF4"),
              ("facets[duoarea][]", "RGC"), ("sort[0][column]", "period"),
              ("sort[0][direction]", "desc"), ("length", "1")]
    resp, err = _get("https://api.eia.gov/v2/petroleum/pri/spt/data/", params=params, timeout=15)
    if err:
        return _res("EIA API", FAIL, err[:150])
    if resp.status_code != 200:
        return _res("EIA API", FAIL, f"HTTP {resp.status_code}: {resp.text[:120]!r}")
    try:
        row = resp.json()["response"]["data"][0]
        return _res("EIA API", PASS, f"Gulf Coast jet {row['value']} as of {row['period']}")
    except Exception as e:
        return _res("EIA API", FAIL, f"unexpected response ({e}): {resp.text[:120]!r}")


def check_eia_retail(locations, api_key, fetch_fn):
    try:
        got = fetch_fn(locations, api_key)
    except Exception as e:
        return _res("EIA weekly retail (AAA fallback)", FAIL, str(e)[:300])
    items = []
    for loc in locations:
        d = got.get(loc["display"])
        items.append({"check": loc["display"], "result": PASS if d else WARN,
                      "info": (f"regular {d['regular']} · diesel {d['diesel']} · {d['source']}"
                               if d else "no EIA price (non-US / manual / unmatched area)")})
    return _res("EIA weekly retail (AAA fallback)", PASS,
                f"{len(got)} of {len(locations)} locations priced from EIA regional/state averages", items)


# ── Run all / report ──────────────────────────────────────────────────────────
def run_all(locations, scrape_fn, gsheet_url, eia_key, eia_retail_fn=None):
    out = [check_cme(), check_aaa(locations, scrape_fn),
           check_gsheet(gsheet_url, locations), check_eia(eia_key)]
    if eia_retail_fn:
        out.append(check_eia_retail(locations, eia_key, eia_retail_fn))
    return out


def format_report(results):
    icon = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL"}
    out = [f"Rogue data health — {datetime.now():%Y-%m-%d %H:%M}"]
    for r in results:
        out.append(f"\n[{icon[r['status']]}] {r['name']} — {r['detail']}")
        for i in r["items"]:
            out.append(f"   [{icon[i['result']]}] {i['check']}: {i['info']}")
    return "\n".join(out)


# # data_health.py — connectivity + parse checks for every feed the app depends on.
# # Pure Python (no Streamlit). Used by the in-app "Data Health" page AND by
# # diagnose_data.py (command line). Each check returns:
# #   {"name", "status": PASS|WARN|FAIL, "detail": str, "items": [dict, ...]}
# import csv
# import difflib
# import io
# from datetime import datetime
# from pathlib import Path

# import pandas as pd
# import requests

# PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
# UA = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
#                      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")}
# MONTHS = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
#           "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


# def _res(name, status, detail, items=None):
#     return {"name": name, "status": status, "detail": detail, "items": items or []}


# def _worst(statuses):
#     return FAIL if FAIL in statuses else WARN if WARN in statuses else PASS


# def _get(url, **kw):
#     """GET -> (response|None, error|None). Never raises."""
#     try:
#         return requests.get(url, headers=UA, timeout=kw.pop("timeout", 20), **kw), None
#     except Exception as e:
#         return None, f"{type(e).__name__}: {e}"


# def _month(label):
#     try:
#         mo, yr = str(label).strip().upper().split()
#         yr = int(yr)
#         return datetime(yr + 2000 if yr < 100 else yr, MONTHS[mo], 1)
#     except Exception:
#         return None


# # ── CME forward curve (local xlsx first, URL second) ──────────────────────────
# def check_cme(local_path="data/cme_forward.xlsx",
#               url="https://robotamp.pythonanywhere.com/data/new_pricing/output.xlsx"):
#     items, statuses = [], []
#     p = Path(local_path)
#     this_month = datetime.today().replace(day=1, hour=0, minute=0, second=0, microsecond=0)

#     def parse(raw, label):
#         try:
#             xls = pd.read_excel(io.BytesIO(raw), sheet_name=None)
#         except Exception as e:
#             items.append({"check": f"{label}: parse xlsx", "result": FAIL, "info": str(e)[:150]})
#             statuses.append(FAIL)
#             return
#         for key in ("wti", "ulsd", "rbob"):
#             df = xls.get(key)
#             if df is None:
#                 items.append({"check": f"{label}: sheet '{key}'", "result": FAIL,
#                               "info": f"missing. Sheets found: {list(xls)}"})
#                 statuses.append(FAIL)
#                 continue
#             df.columns = [str(c).strip().lower() for c in df.columns]
#             if "month" not in df.columns or "settle" not in df.columns:
#                 items.append({"check": f"{label}: sheet '{key}' columns", "result": FAIL,
#                               "info": f"need month+settle, found {list(df.columns)}"})
#                 statuses.append(FAIL)
#                 continue
#             rows = []
#             for _, r in df.iterrows():
#                 dt = _month(r["month"])
#                 try:
#                     px = float(r["settle"])
#                 except Exception:
#                     px = None
#                 if dt and px and px > 0:
#                     rows.append((dt, px))
#             future = [x for x in rows if x[0] >= this_month]
#             expired = len(rows) - len(future)
#             if not future:
#                 st_, info = FAIL, "no current/future months with a settle price"
#             else:
#                 first = min(future)
#                 st_ = WARN if expired > 0 else PASS
#                 info = (f"{len(future)} future months; front month {first[0]:%b %Y} "
#                         f"settle {first[1]:.4f}"
#                         + (f"; {expired} EXPIRED months still in file → file is stale, "
#                            f"re-export it" if expired else ""))
#             items.append({"check": f"{label}: '{key}'", "result": st_, "info": info})
#             statuses.append(st_)

#     # local file
#     if p.exists():
#         mt = datetime.fromtimestamp(p.stat().st_mtime)
#         items.append({"check": "Local file", "result": PASS,
#                       "info": f"{p} · {p.stat().st_size:,} bytes · modified {mt:%Y-%m-%d %H:%M} "
#                               f"(on Streamlit Cloud this is the deploy time, not the data date)"})
#         parse(p.read_bytes(), "local")
#     else:
#         items.append({"check": "Local file", "result": WARN,
#                       "info": f"{p} not found — app will depend on the URL"})
#         statuses.append(WARN)

#     # URL
#     resp, err = _get(url)
#     if err:
#         items.append({"check": "URL fetch", "result": WARN, "info": err[:150]})
#         url_ok = False
#     elif resp.status_code != 200:
#         items.append({"check": "URL fetch", "result": WARN,
#                       "info": f"HTTP {resp.status_code} (blocked? Streamlit Cloud gets 403 here)"})
#         url_ok = False
#     elif not resp.content.startswith(b"PK"):
#         items.append({"check": "URL fetch", "result": WARN,
#                       "info": f"HTTP 200 but not an xlsx. Starts: {resp.text[:80]!r}"})
#         url_ok = False
#     else:
#         items.append({"check": "URL fetch", "result": PASS,
#                       "info": f"HTTP 200 · {len(resp.content):,} bytes"})
#         parse(resp.content, "url")
#         url_ok = True
#     statuses.append(PASS if url_ok else (WARN if p.exists() else FAIL))

#     detail = ("Local file is the data source" if p.exists() else "No local file") + \
#              ("; URL reachable" if url_ok else "; URL not reachable")
#     return _res("CME forward curve / spot (xlsx)", _worst(statuses), detail, items)


# # ── AAA retail prices ─────────────────────────────────────────────────────────
# def check_aaa(locations, scrape_fn):
#     """scrape_fn(state_abbr) -> {metro: {regular, diesel, ...}}  (fetchers.prices._scrape_state_metros)"""
#     items, statuses = [], []
#     states, scraped = {}, {}

#     for loc in locations:
#         st_code = loc.get("aaa_state")
#         if loc.get("aaa_metro") and not st_code:
#             items.append({"check": f"Config: {loc['display']}", "result": FAIL,
#                           "info": "has aaa_metro but NO 'aaa_state' key — fetch_location_prices "
#                                   "only scrapes states listed in aaa_state, so this site gets no "
#                                   "AAA data"})
#             statuses.append(FAIL)
#         if st_code:
#             states.setdefault(st_code, []).append(loc)

#     for state in sorted(states):
#         metros = scrape_fn(state)
#         if metros:
#             scraped[state] = metros
#             items.append({"check": f"AAA {state}", "result": PASS,
#                           "info": f"{len(metros)} metros parsed: {', '.join(sorted(metros))[:140]}"})
#             statuses.append(PASS)
#         else:
#             resp, err = _get(f"https://gasprices.aaa.com/?state={state}", timeout=15)
#             if err:
#                 info = f"no metros; request failed: {err[:120]}"
#             else:
#                 body = resp.text
#                 hint = ""
#                 low = body.lower()
#                 if resp.status_code in (403, 429) or "access denied" in low or "captcha" in low \
#                         or "robot" in low:
#                     hint = " → AAA is blocking this server (bot protection)"
#                 elif "<table" not in low:
#                     hint = " → page has no <table>: layout changed or JS-rendered"
#                 info = (f"no metros parsed; HTTP {resp.status_code}, {len(body):,} bytes{hint}. "
#                         f"Starts: {body[:80]!r}")
#             items.append({"check": f"AAA {state}", "result": FAIL, "info": info})
#             statuses.append(FAIL)

#     for loc in locations:
#         metro, state = loc.get("aaa_metro"), loc.get("aaa_state")
#         if not metro:
#             res = PASS if loc.get("manual_gas") else WARN
#             items.append({"check": f"{loc['display']}", "result": res,
#                           "info": "manual prices" if loc.get("manual_gas") else "no aaa_metro / manual_gas"})
#             statuses.append(res)
#             continue
#         m = scraped.get(state, {})
#         if metro in m:
#             d = m[metro]
#             ok = d.get("regular") and d.get("diesel")
#             items.append({"check": f"{loc['display']} ← {metro}",
#                           "result": PASS if ok else WARN,
#                           "info": f"regular {d.get('regular')} · diesel {d.get('diesel')}"})
#             statuses.append(PASS if ok else WARN)
#         elif m:
#             close = difflib.get_close_matches(metro, list(m), n=3, cutoff=0.4)
#             items.append({"check": f"{loc['display']} ← {metro}", "result": FAIL,
#                           "info": f"metro name not found on AAA {state}. Closest: {close or 'none'}. "
#                                   f"Available: {sorted(m)}"})
#             statuses.append(FAIL)
#         elif state in states:
#             fb = "manual fallback present" if loc.get("manual_gas") else "no fallback"
#             items.append({"check": f"{loc['display']} ← {metro}", "result": FAIL,
#                           "info": f"AAA {state} returned nothing ({fb})"})
#             statuses.append(FAIL)

#     bad = sum(1 for i in items if i["result"] == FAIL)
#     return _res("AAA retail prices", _worst(statuses),
#                 f"{len(states)} states checked, {bad} failing item(s)", items)


# # ── Google Sheet (specialty prices) ───────────────────────────────────────────
# def check_gsheet(url, locations):
#     items, statuses = [], []
#     resp, err = _get(url, timeout=15)
#     if err:
#         return _res("Google Sheet (specialty prices)", FAIL, f"request failed: {err[:150]}")
#     ctype = resp.headers.get("content-type", "")
#     items.append({"check": "HTTP", "result": PASS if resp.status_code == 200 else FAIL,
#                   "info": f"{resp.status_code} · {len(resp.content):,} bytes · {ctype}"})
#     if resp.status_code != 200:
#         return _res("Google Sheet (specialty prices)", FAIL, f"HTTP {resp.status_code}", items)
#     body = resp.text.lstrip()
#     if body[:1] == "<":
#         items.append({"check": "Format", "result": FAIL,
#                       "info": "got HTML, not CSV → sheet is not 'Published to web' as CSV, or the "
#                               "link points at a sign-in page"})
#         return _res("Google Sheet (specialty prices)", FAIL, "not a CSV", items)

#     rows = list(csv.DictReader(io.StringIO(resp.text)))
#     cols = list(rows[0].keys()) if rows else []
#     need = ["location", "jet_gal", "bunker_gal", "asphalt_gal", "lpg_gal"]
#     missing = [c for c in need if c not in cols]
#     items.append({"check": "Columns", "result": FAIL if missing else PASS,
#                   "info": f"found {cols}" + (f" · MISSING {missing}" if missing else "")})
#     statuses.append(FAIL if missing else PASS)
#     items.append({"check": "Rows", "result": PASS if rows else FAIL, "info": f"{len(rows)} rows"})
#     statuses.append(PASS if rows else FAIL)

#     by_loc = {(r.get("location") or "").strip(): r for r in rows}
#     cfg = [l["display"] for l in locations]
#     for n in cfg:
#         r = by_loc.get(n)
#         if r is None:
#             close = difflib.get_close_matches(n, list(by_loc), n=2, cutoff=0.5)
#             items.append({"check": f"{n}", "result": WARN,
#                           "info": f"not in sheet → uses config DEFAULTS silently. Closest sheet "
#                                   f"names: {close or 'none'}"})
#             statuses.append(WARN)
#             continue
#         bad = []
#         for c in need[1:]:
#             try:
#                 v = float(str(r.get(c, "")).replace("$", "").replace(",", "").strip())
#                 if v != v or v <= 0:
#                     bad.append(f"{c}={r.get(c)!r}")
#             except ValueError:
#                 bad.append(f"{c}={r.get(c)!r}")
#         items.append({"check": f"{n}", "result": WARN if bad else PASS,
#                       "info": ("bad/blank cells → default used: " + ", ".join(bad)) if bad else
#                               f"jet {r['jet_gal']} · bunker {r['bunker_gal']} · "
#                               f"asphalt {r['asphalt_gal']} · lpg {r['lpg_gal']} · "
#                               f"updated {r.get('last_updated', '—')}"})
#         statuses.append(WARN if bad else PASS)
#     extra = [k for k in by_loc if k and k not in cfg]
#     if extra:
#         items.append({"check": "Unmatched sheet rows", "result": WARN,
#                       "info": f"in sheet but not in config (ignored): {extra}"})
#         statuses.append(WARN)
#     return _res("Google Sheet (specialty prices)", _worst(statuses),
#                 f"{len(rows)} rows, {len(cfg)} locations in config", items)


# # ── EIA API ───────────────────────────────────────────────────────────────────
# def check_eia(api_key):
#     if not api_key:
#         return _res("EIA API", WARN, "EIA_API_KEY is empty — jet/bunker/asphalt EIA fallback disabled")
#     params = [("api_key", api_key), ("frequency", "weekly"), ("data[0]", "value"),
#               ("facets[product][]", "EPJK"), ("facets[process][]", "PF4"),
#               ("facets[duoarea][]", "RGC"), ("sort[0][column]", "period"),
#               ("sort[0][direction]", "desc"), ("length", "1")]
#     resp, err = _get("https://api.eia.gov/v2/petroleum/pri/spt/data/", params=params, timeout=15)
#     if err:
#         return _res("EIA API", FAIL, err[:150])
#     if resp.status_code != 200:
#         return _res("EIA API", FAIL, f"HTTP {resp.status_code}: {resp.text[:120]!r}")
#     try:
#         row = resp.json()["response"]["data"][0]
#         return _res("EIA API", PASS, f"Gulf Coast jet {row['value']} as of {row['period']}")
#     except Exception as e:
#         return _res("EIA API", FAIL, f"unexpected response ({e}): {resp.text[:120]!r}")


# # ── Run all / report ──────────────────────────────────────────────────────────
# def run_all(locations, scrape_fn, gsheet_url, eia_key):
#     return [check_cme(), check_aaa(locations, scrape_fn),
#             check_gsheet(gsheet_url, locations), check_eia(eia_key)]


# def format_report(results):
#     icon = {PASS: "PASS", WARN: "WARN", FAIL: "FAIL"}
#     out = [f"Rogue data health — {datetime.now():%Y-%m-%d %H:%M}"]
#     for r in results:
#         out.append(f"\n[{icon[r['status']]}] {r['name']} — {r['detail']}")
#         for i in r["items"]:
#             out.append(f"   [{icon[i['result']]}] {i['check']}: {i['info']}")
#     return "\n".join(out)
