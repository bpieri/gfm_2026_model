# retail_fallback.py — EIA weekly retail gasoline / diesel (official, API-key based).
# Used when AAA is blocked. EIA publishes a STATE average where it has one, otherwise the
# PADD REGION average — NOT individual metros — and only weekly.
# Per-location calibration: add to a location in config.py
#       "eia_spread_gas": 0.12, "eia_spread_diesel": 0.18,
# (AAA metro minus EIA reference, $/gal). It is added to the EIA price. Default 0.
# Pure Python (no Streamlit). Raises RuntimeError with diagnostic detail on any problem.
import requests

EIA_GND = "https://api.eia.gov/v2/petroleum/pri/gnd/data/"

# State -> PADD region duoarea code (used when EIA has no state series)
STATE_PADD = {}
for _s in "CT ME MA NH RI VT".split():
    STATE_PADD[_s] = "R10"
for _s in "DE DC MD NJ NY PA".split():
    STATE_PADD[_s] = "R1Y"
for _s in "FL GA NC SC VA WV".split():
    STATE_PADD[_s] = "R1Z"
for _s in "IL IN IA KS KY MI MN MO NE ND SD OH OK TN WI".split():
    STATE_PADD[_s] = "R20"
for _s in "AL AR LA MS NM TX".split():
    STATE_PADD[_s] = "R30"
for _s in "CO ID MT UT WY".split():
    STATE_PADD[_s] = "R40"
for _s in "AK AZ CA HI NV OR WA".split():
    STATE_PADD[_s] = "R50"


def _classify(row):
    """-> 'gas' | 'diesel' | None.  Prefers product ids, falls back to the product name."""
    pid = str(row.get("product", "")).upper()
    name = str(row.get("product-name", "")).lower()
    if pid == "EPMR" or ("regular" in name and "all formulations" in name):
        return "gas"
    if pid == "EPD2D" or ("no 2 diesel" in name and "all types" in name) \
            or name.startswith("on-highway diesel"):
        return "diesel"
    return None


def _get_rows(api_key, timeout=25):
    if not api_key:
        raise RuntimeError("EIA_API_KEY is empty")
    params = [("api_key", api_key), ("frequency", "weekly"), ("data[0]", "value"),
              ("facets[process][]", "PTE"),
              ("sort[0][column]", "period"), ("sort[0][direction]", "desc"),
              ("offset", "0"), ("length", "5000")]
    r = requests.get(EIA_GND, params=params, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"EIA HTTP {r.status_code}: {r.text[:150]}")
    rows = r.json().get("response", {}).get("data", [])
    if not rows:
        raise RuntimeError("EIA returned no rows for petroleum/pri/gnd (process PTE)")
    return rows


def _series(rows):
    """-> {(area, 'gas'|'diesel'): {period: (value, area_name)}}"""
    ser = {}
    for row in rows:
        kind = _classify(row)
        if not kind or row.get("value") in (None, ""):
            continue
        try:
            v = float(row["value"])
        except (TypeError, ValueError):
            continue
        ser.setdefault((row.get("duoarea"), kind), {})[row.get("period")] = (v, row.get("area-name"))
    if not ser:
        names = sorted({f"{r_.get('product')}|{r_.get('product-name')}" for r_ in rows})[:12]
        raise RuntimeError(f"no regular-gasoline/diesel series recognised. Products seen: {names}")
    return ser


def _areas_for(loc, ser):
    """-> (gas_area, diesel_area). Resolved INDEPENDENTLY: EIA publishes state-level
    gasoline for only a few states and state-level diesel almost nowhere, so e.g. Texas
    can be STX for gasoline but PADD 3 (R30) for diesel."""
    st_ = (loc.get("aaa_state") or loc.get("state") or "").upper()
    if not st_ or loc.get("manual_gas"):
        return None, None                 # non-US / manual locations are left alone
    found = []
    for kind in ("gas", "diesel"):
        found.append(next((a for a in (f"S{st_}", STATE_PADD.get(st_))
                           if a and (a, kind) in ser), None))
    return tuple(found)


def _name(ser, area, kind):
    return ser[(area, kind)][max(ser[(area, kind)])][1] or area


def fetch_eia_retail(locations, api_key, timeout=25):
    """-> {display: {regular, diesel, midgrade, premium, source}} (latest week, plus any
    per-location eia_spread_gas / eia_spread_diesel from config)."""
    ser = _series(_get_rows(api_key, timeout))
    out = {}
    for loc in locations:
        ga, da = _areas_for(loc, ser)
        if not (ga and da):
            continue
        pg, pd_ = max(ser[(ga, "gas")]), max(ser[(da, "diesel")])
        g, d = ser[(ga, "gas")][pg][0], ser[(da, "diesel")][pd_][0]
        gname, dname = _name(ser, ga, "gas"), _name(ser, da, "diesel")
        sg = float(loc.get("eia_spread_gas") or 0)
        sd = float(loc.get("eia_spread_diesel") or 0)
        label = (f"{gname} avg ({pg})" if (ga, pg) == (da, pd_)
                 else f"{gname} gas ({pg}) / {dname} diesel ({pd_})")
        out[loc["display"]] = {
            "regular": round(g + sg, 3), "diesel": round(d + sd, 3),
            "midgrade": None, "premium": None,
            "eia_regular": g, "eia_diesel": d, "eia_period": pg,
            "eia_area": gname if gname == dname else f"{gname} / {dname}",
            "source": f"EIA weekly — {label}"
                      + (f" {sg:+.2f}/{sd:+.2f} site spread" if (sg or sd) else "")}
    if not out:
        areas = sorted({a for a, _ in ser})
        raise RuntimeError(f"no location matched an EIA area. EIA areas with data: {areas}")
    return out


def fetch_eia_history(locations, api_key, weeks=8, timeout=25):
    """-> [{display, area, area_name, period, regular, diesel}] newest first, for calibration."""
    ser = _series(_get_rows(api_key, timeout))
    out = []
    for loc in locations:
        ga, da = _areas_for(loc, ser)
        if not (ga and da):
            continue
        common = sorted(set(ser[(ga, "gas")]) & set(ser[(da, "diesel")]), reverse=True)[:weeks]
        gname, dname = _name(ser, ga, "gas"), _name(ser, da, "diesel")
        for p in common:
            out.append({"display": loc["display"], "area": ga if ga == da else f"{ga}/{da}",
                        "area_name": gname if gname == dname else f"{gname} gas / {dname} diesel",
                        "period": p, "regular": ser[(ga, "gas")][p][0],
                        "diesel": ser[(da, "diesel")][p][0]})
    if not out:
        raise RuntimeError("no EIA history for any location")
    return out



# # retail_fallback.py — EIA weekly retail gasoline / diesel (official, API-key based).
# # Used when AAA is blocked. Coarser than AAA: EIA publishes a STATE average where it has
# # one, otherwise the PADD REGION average — NOT individual metros — and only weekly.
# # Pure Python (no Streamlit). Raises RuntimeError with diagnostic detail on any problem.
# import requests

# EIA_GND = "https://api.eia.gov/v2/petroleum/pri/gnd/data/"

# # State -> PADD region duoarea code (used when EIA has no state series)
# STATE_PADD = {}
# for _s in "CT ME MA NH RI VT DE DC MD NJ NY PA FL GA NC SC VA WV".split():
#     STATE_PADD[_s] = "R10" if _s in "CT ME MA NH RI VT".split() else "R1Z" if _s in "FL GA NC SC VA WV".split() else "R1Y"
# for _s in "IL IN IA KS KY MI MN MO NE ND SD OH OK TN WI".split():
#     STATE_PADD[_s] = "R20"
# for _s in "AL AR LA MS NM TX".split():
#     STATE_PADD[_s] = "R30"
# for _s in "CO ID MT UT WY".split():
#     STATE_PADD[_s] = "R40"
# for _s in "AK AZ CA HI NV OR WA".split():
#     STATE_PADD[_s] = "R50"
# # Oklahoma, Kansas etc. sit in PADD 2 (Midwest) — NOT Gulf Coast; the table above reflects that.
# PADD_FALLBACK_NOTE = "PADD2 = Midwest (incl. OK), PADD3 = Gulf Coast (TX, LA, NM), PADD4 = Rockies (UT), PADD5 = West (AK)"


# def _classify(row):
#     """-> 'gas' | 'diesel' | None.  Prefers product ids, falls back to the product name."""
#     pid = str(row.get("product", "")).upper()
#     name = str(row.get("product-name", "")).lower()
#     if pid == "EPMR" or ("regular" in name and "all formulations" in name):
#         return "gas"
#     if pid == "EPD2D" or ("no 2 diesel" in name and "all types" in name) \
#             or (name.startswith("on-highway diesel")):
#         return "diesel"
#     return None


# def fetch_eia_retail(locations, api_key, timeout=25):
#     """-> {display: {regular, diesel, midgrade, premium, source}} for every US location
#     EIA can price. Raises RuntimeError (with what it did find) if nothing usable."""
#     if not api_key:
#         raise RuntimeError("EIA_API_KEY is empty")
#     params = [("api_key", api_key), ("frequency", "weekly"), ("data[0]", "value"),
#               ("facets[process][]", "PTE"),
#               ("sort[0][column]", "period"), ("sort[0][direction]", "desc"),
#               ("offset", "0"), ("length", "5000")]
#     r = requests.get(EIA_GND, params=params, timeout=timeout)
#     if r.status_code != 200:
#         raise RuntimeError(f"EIA HTTP {r.status_code}: {r.text[:150]}")
#     rows = r.json().get("response", {}).get("data", [])
#     if not rows:
#         raise RuntimeError("EIA returned no rows for petroleum/pri/gnd (process PTE)")

#     # latest value per (area, product group)
#     latest = {}
#     for row in rows:
#         kind = _classify(row)
#         if not kind or row.get("value") in (None, ""):
#             continue
#         key = (row.get("duoarea"), kind)
#         if key not in latest:                       # rows are sorted newest first
#             try:
#                 latest[key] = (float(row["value"]), row.get("period"), row.get("area-name"))
#             except (TypeError, ValueError):
#                 pass
#     if not latest:
#         names = sorted({f"{r_.get('product')}|{r_.get('product-name')}" for r_ in rows})[:12]
#         raise RuntimeError(f"no regular-gasoline/diesel series recognised. Products seen: {names}")

#     areas = {a for a, _ in latest}
#     out = {}
#     for loc in locations:
#         st_ = (loc.get("aaa_state") or loc.get("state") or "").upper()
#         if not st_ or loc.get("manual_gas"):
#             continue                                 # non-US / manual locations are left alone
#         for area in (f"S{st_}", STATE_PADD.get(st_)):
#             if area in areas and (area, "gas") in latest and (area, "diesel") in latest:
#                 g, d = latest[(area, "gas")], latest[(area, "diesel")]
#                 out[loc["display"]] = {
#                     "regular": g[0], "diesel": d[0], "midgrade": None, "premium": None,
#                     "source": f"EIA weekly — {g[2] or area} avg ({g[1]})"}
#                 break
#     if not out:
#         raise RuntimeError(f"no location matched an EIA area. EIA areas with data: {sorted(areas)}")
#     return out
