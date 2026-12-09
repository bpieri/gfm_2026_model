# refresh_aaa.py — run on YOUR computer (home/office internet passes AAA's bot check;
# Streamlit Cloud's servers do not):
#       python refresh_aaa.py
# Scrapes AAA retail gas/diesel for every location in config.py and writes
# data/snapshots/aaa.json. Upload that file to the GitHub repo (data/snapshots/) and
# the app uses it whenever the live scrape is blocked, labelled with its date.
import json
from datetime import datetime
from pathlib import Path

from config import LOCATIONS
from fetchers.prices import fetch_location_prices

data = fetch_location_prices(LOCATIONS)
ok = {k: v for k, v in data.items() if str(v.get("source", "")).startswith("AAA") and v.get("regular")}

print(f"{'Location':36} {'Regular':>8} {'Diesel':>8}  Source")
for k, v in data.items():
    print(f"{k[:36]:36} {str(v.get('regular')):>8} {str(v.get('diesel')):>8}  {v.get('source')}")

if not ok:
    raise SystemExit("\nNo AAA prices scraped — nothing written. Check your internet / try again later.")

out = Path("data/snapshots"); out.mkdir(parents=True, exist_ok=True)
(out / "aaa.json").write_text(json.dumps(
    {"saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"), "data": data}))
print(f"\nWrote {out/'aaa.json'} ({len(ok)}/{len(data)} locations from AAA). "
      f"Upload it to GitHub at data/snapshots/aaa.json")
