# retail_fallback.py — EIA weekly retail gasoline / diesel (official, API-key based).
# Used when AAA is blocked. Coarser than AAA: EIA publishes a STATE average where it has
# one, otherwise the PADD REGION average — NOT individual metros — and only weekly.
# Pure Python (no Streamlit). Raises RuntimeError with diagnostic detail on any problem.
import requests

EIA_GND = "https://api.eia.gov/v2/petroleum/pri/gnd/data/"

# State -> PADD region duoarea code (used when EIA has no state series)
STATE_PADD = {}
for _s in "CT ME MA NH RI VT DE DC MD NJ NY PA FL GA NC SC VA WV".split():
    STATE_PADD[_s] = "R10" if _s in "CT ME MA NH RI VT".split() else "R1Z" if _s in "FL GA NC SC VA WV".split() else "R1Y"
for _s in "IL IN IA KS KY MI MN MO NE ND SD OH OK TN WI".split():
    STATE_PADD[_s] = "R20"
for _s in "AL AR LA MS NM TX".split():
    STATE_PADD[_s] = "R30"
for _s in "CO ID MT UT WY".split():
    STATE_PADD[_s] = "R40"
for _s in "AK AZ CA HI NV OR WA".split():
    STATE_PADD[_s] = "R50"
# Oklahoma, Kansas etc. sit in PADD 2 (Midwest) — NOT Gulf Coast; the table above reflects that.
PADD_FALLBACK_NOTE = "PADD2 = Midwest (incl. OK), PADD3 = Gulf Coast (TX, LA, NM), PADD4 = Rockies (UT), PADD5 = West (AK)"


def _classify(row):
    """-> 'gas' | 'diesel' | None.  Prefers product ids, falls back to the product name."""
    pid = str(row.get("product", "")).upper()
    name = str(row.get("product-name", "")).lower()
    if pid == "EPMR" or ("regular" in name and "all formulations" in name):
        return "gas"
    if pid == "EPD2D" or ("no 2 diesel" in name and "all types" in name) \
            or (name.startswith("on-highway diesel")):
        return "diesel"
    return None


def fetch_eia_retail(locations, api_key, timeout=25):
    """-> {display: {regular, diesel, midgrade, premium, source}} for every US location
    EIA can price. Raises RuntimeError (with what it did find) if nothing usable."""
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

    # latest value per (area, product group)
    latest = {}
    for row in rows:
        kind = _classify(row)
        if not kind or row.get("value") in (None, ""):
            continue
        key = (row.get("duoarea"), kind)
        if key not in latest:                       # rows are sorted newest first
            try:
                latest[key] = (float(row["value"]), row.get("period"), row.get("area-name"))
            except (TypeError, ValueError):
                pass
    if not latest:
        names = sorted({f"{r_.get('product')}|{r_.get('product-name')}" for r_ in rows})[:12]
        raise RuntimeError(f"no regular-gasoline/diesel series recognised. Products seen: {names}")

    areas = {a for a, _ in latest}
    out = {}
    for loc in locations:
        st_ = (loc.get("aaa_state") or loc.get("state") or "").upper()
        if not st_ or loc.get("manual_gas"):
            continue                                 # non-US / manual locations are left alone
        for area in (f"S{st_}", STATE_PADD.get(st_)):
            if area in areas and (area, "gas") in latest and (area, "diesel") in latest:
                g, d = latest[(area, "gas")], latest[(area, "diesel")]
                out[loc["display"]] = {
                    "regular": g[0], "diesel": d[0], "midgrade": None, "premium": None,
                    "source": f"EIA weekly — {g[2] or area} avg ({g[1]})"}
                break
    if not out:
        raise RuntimeError(f"no location matched an EIA area. EIA areas with data: {sorted(areas)}")
    return out
