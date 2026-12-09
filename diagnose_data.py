# diagnose_data.py — run from the repo root:   python diagnose_data.py
# Tests CME file/URL, AAA retail scrape, Google Sheet and EIA, and prints PASS/WARN/FAIL
# for each (with the exact reason). Exit code 1 if anything FAILs.
import re
import sys
from pathlib import Path

from config import LOCATIONS, EIA_API_KEY
from fetchers.prices import _scrape_state_metros
import data_health

m = re.search(r"GSHEET_URL\s*=\s*\(([^)]*)\)", Path("app.py").read_text(), re.S)
GSHEET_URL = "".join(re.findall(r'"([^"]*)"', m.group(1))) if m else ""

import retail_fallback
results = data_health.run_all(LOCATIONS, _scrape_state_metros, GSHEET_URL, EIA_API_KEY, retail_fallback.fetch_eia_retail)
print(data_health.format_report(results))
sys.exit(1 if any(r["status"] == data_health.FAIL for r in results) else 0)

# # diagnose_data.py — run from the repo root:   python diagnose_data.py
# # Tests CME file/URL, AAA retail scrape, Google Sheet and EIA, and prints PASS/WARN/FAIL
# # for each (with the exact reason). Exit code 1 if anything FAILs.
# import re
# import sys
# from pathlib import Path

# from config import LOCATIONS, EIA_API_KEY
# from fetchers.prices import _scrape_state_metros
# import data_health

# m = re.search(r"GSHEET_URL\s*=\s*\(([^)]*)\)", Path("app.py").read_text(), re.S)
# GSHEET_URL = "".join(re.findall(r'"([^"]*)"', m.group(1))) if m else ""

# results = data_health.run_all(LOCATIONS, _scrape_state_metros, GSHEET_URL, EIA_API_KEY)
# print(data_health.format_report(results))
# sys.exit(1 if any(r["status"] == data_health.FAIL for r in results) else 0)
