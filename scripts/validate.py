"""
Run with: python scripts/validate.py

Checks for:
  - duplicate `id` values
  - missing required fields
  - prices that are negative or look like a units mistake (e.g. per-1K instead of per-1M)
  - output price cheaper than input price 
  - stale `last_verified` dates (>60 days old)
"""

import sys
import datetime
from pathlib import Path

try:
    import yaml
except ImportError:
    sys.exit("Missing dependency. Run: pip install pyyaml --break-system-packages")

REQUIRED_FIELDS = ["id", "provider"]
PRICE_FIELDS = ["input_price_per_million", "output_price_per_million"]
STALE_DAYS = 60

def main():
    data_path = Path(__file__).parent.parent / "data" / "models.yaml"
    with open(data_path) as f:
        models = yaml.safe_load(f)

    errors = []
    warnings = []
    seen_ids = set()

    for i, m in enumerate(models):
        label = m.get("id", f"<row {i}, no id>")

        for field in REQUIRED_FIELDS:
            if m.get(field) in (None, ""):
                errors.append(f"[{label}] missing required field: {field}")

        for field in PRICE_FIELDS:
            if m.get(field) in (None, ""):
                warnings.append(f"[{label}] no {field} yet (fine for open-weight models with no single official price)")

        mid = m.get("id")
        if mid:
            if mid in seen_ids:
                errors.append(f"[{label}] duplicate id")
            seen_ids.add(mid)

        in_price = m.get("input_price_per_million")
        out_price = m.get("output_price_per_million")

        if isinstance(in_price, (int, float)) and in_price < 0:
            errors.append(f"[{label}] negative input price")
        if isinstance(out_price, (int, float)) and out_price < 0:
            errors.append(f"[{label}] negative output price")

        if isinstance(in_price, (int, float)) and isinstance(out_price, (int, float)):
            if out_price < in_price:
                warnings.append(
                    f"[{label}] output price (${out_price}) is cheaper than input (${in_price}) — "
                    f"unusual, double check this isn't a typo"
                )
            if in_price > 200 or out_price > 200:
                warnings.append(
                    f"[{label}] price looks very high (${in_price}/${out_price} per 1M) — "
                    f"check you didn't enter a per-1K rate by mistake"
                )

        lv = m.get("last_verified")
        if lv:
            try:
                lv_date = datetime.date.fromisoformat(str(lv))
                age = (datetime.date.today() - lv_date).days
                if age > STALE_DAYS:
                    warnings.append(f"[{label}] last_verified is {age} days old — worth rechecking")
            except ValueError:
                errors.append(f"[{label}] last_verified is not a valid YYYY-MM-DD date: {lv}")
        else:
            warnings.append(f"[{label}] no last_verified date set")

    print(f"Checked {len(models)} models.\n")

    if warnings:
        print(f"{len(warnings)} warning(s):")
        for w in warnings:
            print(f"  - {w}")
        print()

    if errors:
        print(f"{len(errors)} error(s):")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)

    print("No errors.")

if __name__ == "__main__":
    main()