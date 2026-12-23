"""Polite, resumable scraper for Apotek K24 (k24klik.com) public product catalog.

Reads public /p/... product URLs from https://www.k24klik.com/sitemap.xml
(respecting robots.txt, which only disallows login/register/checkout),
extracts Schema.org JSON-LD + structured product specification fields
(composition, indication, dosage, packaging, price, unit, BPOM, KFA),
and writes checkpointed JSONL + CSV files under Dataset/Raw/.

Usage:
    .\.venv\Scripts\python.exe scripts\scrape_k24klik.py --limit 50
    .\.venv\Scripts\python.exe scripts\scrape_k24klik.py --workers 6 --delay 0.08
"""

from __future__ import annotations

import argparse
import csv
import html as html_lib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import relate

ROOT_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT_DIR / "Dataset" / "Raw"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_SITEMAP_CACHE = RAW_DIR / "k24klik_sitemap_urls.txt"
DEFAULT_JSONL_PATH = RAW_DIR / "k24klik_products.jsonl"
DEFAULT_CSV_PATH = RAW_DIR / "k24klik_products.csv"

SITEMAP_URL = "https://www.k24klik.com/sitemap.xml"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

_NON_DRUG_SLUG_RE = re.compile(
    r"(masker|micropore|popok|diaper|susu-|thermometer|kursi-roda|plester|"
    r"kasa-|spuit|jarum|kondom|pembalut|sabun|shampoo|pasta-gigi|sikat-gigi|"
    r"handsanitizer|hand-sanitizer|tisu-|tissue|alkohol-swab|kapas-|perban)",
    re.IGNORECASE,
)
_LD_JSON_RE = re.compile(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)
_PRICE_UNIT_RE = re.compile(r"Rp\s*([\d\.]+)\s*/\s*([A-Za-z0-9\s\-]+?)\s*<", re.IGNORECASE)
_H2_ROW_RE = re.compile(r'<h2[^>]*>(.*?)</h2>\s*(.*?)(?=</td>|<tr>|<h2)', re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

CSV_FIELDS = [
    "sku",
    "product_name",
    "price_idr",
    "unit",
    "availability",
    "brand",
    "composition",
    "indication",
    "dosage",
    "packaging",
    "administration",
    "precautions",
    "side_effects",
    "description",
    "bpom_reg_no",
    "kfa_name",
    "kfa_code",
    "url",
]


def _clean_html_text(raw: str) -> str:
    txt = _TAG_RE.sub(" ", raw)
    txt = html_lib.unescape(txt)
    return _WS_RE.sub(" ", txt).strip()


def _http_get(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            if err.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except Exception:
            if attempt < 2:
                time.sleep(1.0)
                continue
            raise
    raise RuntimeError(f"Failed GET {url}")


def load_known_drug_tokens(db_path: Path = DEFAULT_DB_PATH) -> set[str]:
    """Load lowercase drug & Indonesian brand tokens to prioritize pharmaceutical slugs first."""
    tokens: set[str] = {
        "aspilet", "miniaspi", "ascadia", "cardio-aspirin", "cordarone", "glucophage",
        "lipitor", "norvasc", "lasix", "plavix", "concor", "nexium", "pariet", "losec",
        "asam-mefenamat", "asam-folat", "asam-traneksamat", "asamnex", "kalnex",
        "rifampisin", "siprofloksasin", "klaritromisin", "flukonazol", "ketokonazol",
        "spironolakton", "furosemid", "karvedilol", "kaptopril", "diklofenak",
        "meloksikam", "parasetamol", "klozapin", "risperidon", "olanzapin",
        "fenitoin", "karbamazepin", "glimepirid", "glibenklamid", "alopurinol",
    }
    if not db_path.exists():
        return tokens
    with relate.connect(str(db_path), read_only=True) as conn:
        for r in conn.execute("MATCH (d:Drug) RETURN d.norm_name AS n").fetchall():
            name = str(r["n"])
            tokens.add(name.replace(" ", "-"))
            first_word = name.split()[0]
            if len(first_word) >= 5:
                tokens.add(first_word)
        for r in conn.execute("MATCH (a:DrugAlias) RETURN a.norm_name AS n").fetchall():
            tokens.add(str(r["n"]).replace(" ", "-"))
    return tokens


def fetch_sitemap_product_urls(
    cache_path: Path = DEFAULT_SITEMAP_CACHE,
    refresh: bool = False,
    include_non_drugs: bool = False,
    prioritized_only: bool = False,
) -> list[str]:
    """Load and prioritize /p/... product URLs from K24Klik sitemap.xml."""
    if cache_path.exists() and not refresh:
        urls = [line.strip() for line in cache_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    else:
        xml = _http_get(SITEMAP_URL, timeout=30)
        locs = re.findall(r"<loc>(.*?)</loc>", xml)
        urls = [u.strip() for u in locs if "/p/" in u]
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text("\n".join(urls) + "\n", encoding="utf-8")

    if not include_non_drugs:
        urls = [u for u in urls if not _NON_DRUG_SLUG_RE.search(u)]

    drug_tokens = load_known_drug_tokens()
    if drug_tokens:
        prioritized = []
        rest = []
        for u in urls:
            slug = u.rsplit("/p/", 1)[-1].lower()
            if any(tok in slug for tok in drug_tokens):
                prioritized.append(u)
            else:
                rest.append(u)
        return prioritized if prioritized_only else (prioritized + rest)
    return urls


def parse_k24_product_html(html_text: str, url: str) -> dict[str, Any]:
    """Parse Schema.org JSON-LD + specification sections from a K24Klik product page."""
    ld_data: dict[str, Any] = {}
    for block in _LD_JSON_RE.findall(html_text):
        try:
            parsed = json.loads(block.strip())
            if isinstance(parsed, dict) and parsed.get("@type") == "Product":
                ld_data = parsed
                break
        except json.JSONDecodeError:
            continue

    offers = ld_data.get("offers") if isinstance(ld_data.get("offers"), dict) else {}
    brand_obj = ld_data.get("brand") if isinstance(ld_data.get("brand"), dict) else {}

    sku = str(ld_data.get("sku") or url.rsplit("-", 1)[-1]).strip()
    product_name = html_lib.unescape(str(ld_data.get("name") or "")).strip()
    price_raw = offers.get("price")
    price_idr: int | None = None
    if price_raw is not None:
        try:
            price_idr = int(float(str(price_raw).replace(",", "").strip()))
        except ValueError:
            price_idr = None

    unit = ""
    m_pu = _PRICE_UNIT_RE.search(html_text)
    if m_pu:
        if price_idr is None:
            try:
                price_idr = int(m_pu.group(1).replace(".", ""))
            except ValueError:
                pass
        unit = html_lib.unescape(m_pu.group(2)).strip()
    elif "(per " in product_name:
        unit = product_name.split("(per ", 1)[-1].rstrip(")").strip()

    avail_raw = str(offers.get("availability") or "")
    availability = "InStock" if "InStock" in avail_raw else ("OutOfStock" if "OutOfStock" in avail_raw else avail_raw)

    # Extract specification sections (<h2 class="k24-text-product-price ...">)
    sections: dict[str, str] = {}
    start_idx = html_text.find("Komposisi:")
    spec_slice = html_text[max(0, start_idx - 2000) : max(0, start_idx + 12000)] if start_idx != -1 else html_text
    for raw_h, raw_body in _H2_ROW_RE.findall(spec_slice):
        key = _clean_html_text(raw_h).rstrip(":").lower()
        val = _clean_html_text(raw_body)
        if key and val:
            sections[key] = val

    def _pick(*prefixes: str) -> str:
        for k, v in sections.items():
            if any(k.startswith(p) for p in prefixes):
                return v
        return ""

    desc = _pick("deskripsi") or html_lib.unescape(str(ld_data.get("description") or "")).strip()
    # Strip boilerplate "Beli ... di K24klik.com dan dapatkan manfaatnya"
    desc = re.sub(r"\s*Beli\s+.+?K24klik\.com.*$", "", desc, flags=re.IGNORECASE).strip()

    return {
        "sku": sku,
        "product_name": product_name,
        "price_idr": price_idr,
        "unit": unit,
        "availability": availability,
        "brand": html_lib.unescape(str(_pick("pabrik") or brand_obj.get("name") or "")).strip(),
        "composition": _pick("komposisi"),
        "indication": _pick("indikasi"),
        "dosage": _pick("dosis"),
        "packaging": _pick("kemasan"),
        "administration": _pick("penyajian"),
        "precautions": _pick("perhatian"),
        "side_effects": _pick("efek samping"),
        "description": desc,
        "bpom_reg_no": _pick("nomor izin edar"),
        "kfa_name": _pick("nama kfa"),
        "kfa_code": _pick("kode kfa"),
        "url": str(offers.get("url") or url),
    }


def export_jsonl_to_csv(jsonl_path: Path, csv_path: Path) -> int:
    rows: list[dict[str, Any]] = []
    if not jsonl_path.exists():
        return 0
    with jsonl_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def scrape_catalog(
    limit: int | None = None,
    workers: int = 6,
    delay: float = 0.08,
    jsonl_path: Path = DEFAULT_JSONL_PATH,
    csv_path: Path = DEFAULT_CSV_PATH,
    refresh_sitemap: bool = False,
    prioritized_only: bool = False,
) -> dict[str, Any]:
    """Run polite resumable crawl over K24Klik product URLs."""
    urls = fetch_sitemap_product_urls(refresh=refresh_sitemap, prioritized_only=prioritized_only)

    seen_urls: set[str] = set()
    if jsonl_path.exists():
        with jsonl_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("url"):
                        seen_urls.add(str(rec["url"]).lower())
                    if rec.get("source_url"):
                        seen_urls.add(str(rec["source_url"]).lower())
                except json.JSONDecodeError:
                    continue

    pending = [u for u in urls if u.lower() not in seen_urls]
    if limit is not None and limit > 0:
        pending = pending[:limit]

    print(
        f"Sitemap candidates={len(urls):,} | already_scraped={len(seen_urls):,} | "
        f"queued={len(pending):,} | workers={workers}",
        flush=True,
    )

    if not pending:
        total = export_jsonl_to_csv(jsonl_path, csv_path)
        return {"scraped_now": 0, "errors": 0, "total_saved": total, "csv_path": str(csv_path)}

    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    write_lock = threading.Lock()
    scraped_now = 0
    errors = 0
    t0 = time.perf_counter()

    def _fetch_one(url: str) -> dict[str, Any]:
        if delay > 0:
            time.sleep(delay)
        html_text = _http_get(url)
        rec = parse_k24_product_html(html_text, url)
        rec["source_url"] = url
        return rec

    with jsonl_path.open("a", encoding="utf-8") as out_fh:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(_fetch_one, u): u for u in pending}
            for idx, fut in enumerate(as_completed(futures), start=1):
                url = futures[fut]
                try:
                    rec = fut.result()
                    if rec.get("product_name"):
                        with write_lock:
                            out_fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                            out_fh.flush()
                        scraped_now += 1
                except Exception as exc:
                    errors += 1
                    if errors <= 10:
                        print(f"  [WARN] {url}: {exc}", flush=True)
                if idx % 100 == 0 or idx == len(pending):
                    elapsed = time.perf_counter() - t0
                    rate = idx / max(0.1, elapsed)
                    print(
                        f"  Progress {idx}/{len(pending)} | saved={scraped_now} | err={errors} | {rate:.1f} pages/s",
                        flush=True,
                    )

    total = export_jsonl_to_csv(jsonl_path, csv_path)
    return {"scraped_now": scraped_now, "errors": errors, "total_saved": total, "csv_path": str(csv_path)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape public Apotek K24 (k24klik.com) drug catalog.")
    parser.add_argument("--limit", type=int, default=None, help="Max new product pages to fetch in this run")
    parser.add_argument("--workers", type=int, default=6, help="Concurrent HTTP workers (default 6)")
    parser.add_argument("--delay", type=float, default=0.08, help="Per-request polite delay in seconds")
    parser.add_argument("--refresh-sitemap", action="store_true", help="Re-download sitemap.xml")
    parser.add_argument(
        "--prioritized-only",
        action="store_true",
        help="Only scrape URLs whose slug matches a drug in polypharmacy.rl (935 products)",
    )
    args = parser.parse_args()

    res = scrape_catalog(
        limit=args.limit,
        workers=args.workers,
        delay=args.delay,
        refresh_sitemap=args.refresh_sitemap,
        prioritized_only=args.prioritized_only,
    )
    print("Done:", res, flush=True)


if __name__ == "__main__":
    main()

